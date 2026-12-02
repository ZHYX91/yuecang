"""Seekable metadata for immutable extractions. The cache contains no source text."""
from __future__ import annotations

import hashlib
import io
import json
import os
from array import array
from collections import OrderedDict
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Lock

from yuecang.storage.project import DomainError, canonical

from .revision_pages import DocumentIndex


_VERSION = 2
_MAX_CACHED_BLOCKS = 100_000
_MAX_CACHED_SOURCES = 16
_LARGE_BLOCK_BYTES = 128 * 1024
_WINDOW_LENGTH = 8192
PREVIEW_FIELDS = ("id", "type", "level", "locator", "issues", "resources", "resource")


def _identity(file):
    stat = os.fstat(file.fileno())
    return canonical([stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns])


@dataclass
class _TextWindows:
    fields: dict
    offsets: list[int]
    hashes: bytes

    @classmethod
    def from_block(cls, block, encoded):
        # Immutable extractions use canonical JSON. Locate the text value using
        # its preceding top-level fields, then verify each escaped window in place.
        prefix = 1 + sum(len(canonical(key).encode()) + len(canonical(block[key]).encode()) + 2
                         for key in block if key < "text")
        offset = prefix + len(b'"text":"')
        if encoded[prefix:offset] != b'"text":"':
            return None
        text = block["text"]
        offsets, hashes = [offset], bytearray()
        for start in range(0, len(text), _WINDOW_LENGTH):
            raw = canonical(text[start:start + _WINDOW_LENGTH]).encode()[1:-1]
            if not encoded.startswith(raw, offset):
                return None
            offset += len(raw)
            offsets.append(offset)
            hashes.extend(hashlib.sha256(raw).digest())
        if encoded[offset:offset + 1] != b'"':
            return None
        return cls({key: block[key] for key in PREVIEW_FIELDS if key in block}, offsets, bytes(hashes))

    def read(self, file, block_start, start, end):
        if start >= end:
            return ""
        parts = []
        for window in range(start // _WINDOW_LENGTH, (end - 1) // _WINDOW_LENGTH + 1):
            first, last = self.offsets[window:window + 2]
            file.seek(block_start + first)
            raw = file.read(last - first)
            if hashlib.sha256(raw).digest() != self.hashes[32 * window:32 * (window + 1)]:
                raise DomainError("corrupt_object", "来源文字区间哈希不匹配")
            origin = window * _WINDOW_LENGTH
            parts.append(json.loads(b'"' + raw + b'"')[max(0, start - origin):end - origin])
        return "".join(parts)


@dataclass
class SourceBlockIndex:
    document: DocumentIndex
    block_ids: list[str]
    text_offsets: list[int]
    text_lengths: list[int]
    text_hashes: bytes
    text_length: int
    text_sha: str
    pages: list[int | None]
    resources: dict
    windows: dict[int, _TextWindows]

    def __len__(self):
        return len(self.block_ids)

    @property
    def positions(self):
        return self.document.positions

    def block(self, file, ordinal):
        return self.document.block(file, ordinal)

    def excerpts(self, file, ordinal, *ranges):
        windows = self.windows.get(ordinal)
        if windows is not None:
            parts = [windows.read(file, self.document.starts[ordinal], start, min(end, self.text_lengths[ordinal]))
                     for start, end in ranges]
            return windows.fields, parts
        block = self.block(file, ordinal)
        return block, [block["text"][start:end] for start, end in ranges]

    def text_hash(self, ordinal):
        return self.text_hashes[32 * ordinal:32 * (ordinal + 1)]

    def package(self):
        windows = {i: [value.fields, value.offsets, value.hashes.hex()] for i, value in self.windows.items()}
        payload = canonical([self.document.starts.tolist(), self.document.lengths.tolist(), self.document.hashes.hex(),
                             self.block_ids, self.text_offsets, self.text_lengths, self.text_hashes.hex(),
                             self.text_length, self.text_sha, self.pages, self.resources, windows]).encode()
        return payload, hashlib.sha256(payload).digest()

    @classmethod
    def unpack(cls, payload):
        (starts, lengths, hashes, ids, text_offsets, text_lengths, text_hashes, text_length,
         text_sha, pages, resources, entries) = json.loads(payload)
        document = DocumentIndex(array("Q", starts), array("Q", lengths),
                                 {identifier: i for i, identifier in enumerate(ids)}, [], bytearray.fromhex(hashes))
        windows = {int(i): _TextWindows(fields, offsets, bytes.fromhex(hashes))
                   for i, (fields, offsets, hashes) in entries.items()}
        return cls(document, ids, text_offsets, text_lengths, bytes.fromhex(text_hashes), text_length, text_sha, pages,
                   resources, windows)


class _SourceMetadata:
    def __init__(self):
        self.ids = []
        self.text_offsets = []
        self.text_lengths = []
        self.text_hashes = bytearray()
        self.text_length = 0
        self.text_checksum = hashlib.sha256()
        self.pages = []
        self.resources = {}
        self.windows = {}

    def add(self, block, encoded):
        value = block["text"]
        raw = value.encode()
        if self.ids:
            self.text_checksum.update(b"\n")
            self.text_length += 1
        self.ids.append(block["id"])
        self.text_offsets.append(self.text_length)
        self.text_lengths.append(len(value))
        self.text_hashes.extend(hashlib.sha256(raw).digest())
        self.text_checksum.update(raw)
        self.text_length += len(value)
        if len(encoded) > _LARGE_BLOCK_BYTES and (windows := _TextWindows.from_block(block, encoded)) is not None:
            self.windows[len(self.ids) - 1] = windows
        self.pages.append((block.get("locator") or {}).get("page"))
        for resource in block.get("resources", []):
            if sha := resource.get("sha256"):
                self.resources.setdefault(sha, {"name": resource.get("name"), "mime": resource.get("mime")})

    def finish(self, document):
        if len(self.ids) != len(document.positions):
            raise DomainError("corrupt_object", "内容对象中的块标识重复")
        return SourceBlockIndex(document, self.ids, self.text_offsets, self.text_lengths, bytes(self.text_hashes),
                                self.text_length, self.text_checksum.hexdigest(), self.pages, self.resources, self.windows)


def freeze_source_blocks(blocks):
    """Serialize the existing canonical array and return its prepared seek index."""
    file = io.BytesIO()
    file.write(b"[")
    document = DocumentIndex(array("Q"), array("Q"), {}, [], bytearray())
    metadata = _SourceMetadata()
    for ordinal, block in enumerate(blocks):
        if ordinal:
            file.write(b",")
        raw = canonical(block).encode()
        document.positions[block["id"]] = ordinal
        document.starts.append(file.tell())
        document.lengths.append(len(raw))
        document.hashes.extend(hashlib.sha256(raw).digest())
        file.write(raw)
        metadata.add(block, raw)
    file.write(b"]")
    return file.getvalue(), metadata.finish(document).package()


class SourceBlockIndexes:
    def __init__(self, project):
        self.project = project
        self.cache = OrderedDict()
        self.cached_blocks = 0
        self.builds = {}
        self.lock = Lock()

    def publish(self, db, sha, prepared):
        with self.project.object_path(sha).open("rb") as file:
            self._store(db, sha, _identity(file), prepared)

    @staticmethod
    def _store(db, sha, identity, prepared):
        db.execute("""INSERT INTO source_block_indexes VALUES(?,?,?,?,?)
            ON CONFLICT(blocks_sha) DO UPDATE SET version=excluded.version,
            file_identity=excluded.file_identity,payload=excluded.payload,checksum=excluded.checksum""",
                   (sha, _VERSION, identity, *prepared))

    @contextmanager
    def open(self, sha):
        with self.project.object_path(sha).open("rb") as file:
            yield file, self._index(file, sha)

    def _load(self, file, sha, identity):
        with self.project.connect() as db:
            row = db.execute("""SELECT payload,checksum FROM source_block_indexes
                WHERE blocks_sha=? AND version=? AND file_identity=?""", (sha, _VERSION, identity)).fetchone()
        if row and hashlib.sha256(row["payload"]).digest() == row["checksum"]:
            try:
                return SourceBlockIndex.unpack(row["payload"])
            except (ValueError, TypeError, OverflowError):
                pass
        metadata = _SourceMetadata()
        index = metadata.finish(DocumentIndex.build(file, sha, on_block=metadata.add))
        if identity != _identity(file):
            raise DomainError("corrupt_object", "建立索引时内容对象发生变化")
        packed = index.package()
        with self.project.transaction() as db:
            self._store(db, sha, identity, packed)
        return index

    def _index(self, file, sha):
        identity = _identity(file)
        key = sha, identity
        with self.lock:
            if key in self.cache:
                self.cache.move_to_end(key)
                return self.cache[key]
            pending = self.builds.get(key)
            if pending is None:
                self.builds[key] = future = Future()
        if pending is not None:
            return pending.result()
        try:
            index = self._load(file, sha, identity)
            with self.lock:
                if len(index) <= _MAX_CACHED_BLOCKS:
                    while self.cache and (len(self.cache) >= _MAX_CACHED_SOURCES
                                          or self.cached_blocks + len(index) > _MAX_CACHED_BLOCKS):
                        _, evicted = self.cache.popitem(last=False)
                        self.cached_blocks -= len(evicted)
                    self.cache[key] = index
                    self.cached_blocks += len(index)
                future.set_result(index)
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with self.lock:
                self.builds.pop(key)
        return index
