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


_VERSION = 1
_MAX_CACHED_BLOCKS = 100_000
_MAX_CACHED_SOURCES = 16


def _identity(file):
    stat = os.fstat(file.fileno())
    return canonical([stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns])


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

    def __len__(self):
        return len(self.block_ids)

    @property
    def positions(self):
        return self.document.positions

    def block(self, file, ordinal):
        return self.document.block(file, ordinal)

    def text_hash(self, ordinal):
        return self.text_hashes[32 * ordinal:32 * (ordinal + 1)]

    def package(self):
        payload = canonical([self.document.starts.tolist(), self.document.lengths.tolist(), self.document.hashes.hex(),
                             self.block_ids, self.text_offsets, self.text_lengths, self.text_hashes.hex(),
                             self.text_length, self.text_sha, self.pages, self.resources]).encode()
        return payload, hashlib.sha256(payload).digest()

    @classmethod
    def unpack(cls, payload):
        starts, lengths, hashes, ids, text_offsets, text_lengths, text_hashes, text_length, text_sha, pages, resources = json.loads(payload)
        document = DocumentIndex(array("Q", starts), array("Q", lengths),
                                 {identifier: i for i, identifier in enumerate(ids)}, [], bytearray.fromhex(hashes))
        return cls(document, ids, text_offsets, text_lengths, bytes.fromhex(text_hashes), text_length, text_sha, pages, resources)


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

    def add(self, block):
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
        self.pages.append((block.get("locator") or {}).get("page"))
        for resource in block.get("resources", []):
            if sha := resource.get("sha256"):
                self.resources.setdefault(sha, {"name": resource.get("name"), "mime": resource.get("mime")})

    def finish(self, document):
        if len(self.ids) != len(document.positions):
            raise DomainError("corrupt_object", "内容对象中的块标识重复")
        return SourceBlockIndex(document, self.ids, self.text_offsets, self.text_lengths, bytes(self.text_hashes),
                                self.text_length, self.text_checksum.hexdigest(), self.pages, self.resources)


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
        metadata.add(block)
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
