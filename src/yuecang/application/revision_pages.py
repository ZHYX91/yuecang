"""Seekable views of immutable revision snapshots. The index never stores manuscript text."""
from __future__ import annotations

import codecs
import hashlib
import json
import os
import re
from array import array
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from concurrent.futures import Future
from dataclasses import dataclass
from threading import Lock

from .service import unpack
from .structure import is_plain_paragraph
from yuecang.storage.project import DomainError


@dataclass
class DocumentIndex:
    starts: array
    lengths: array
    positions: dict[str, int]
    headings: list[int]
    hashes: bytearray

    @classmethod
    def build(cls, file, sha):
        index = cls(array("Q"), array("Q"), {}, [], bytearray())
        checksum = hashlib.sha256()
        utf8 = codecs.getincrementaldecoder("utf-8")()
        parser = json.JSONDecoder()
        whitespace = re.compile(r"[ \t\r\n]*")
        chunk_size = 128 * 1024
        buffer = ""
        cursor = byte_offset = 0

        def refill(size):
            nonlocal buffer, cursor
            raw = file.read(size)
            checksum.update(raw)
            buffer = buffer[cursor:] + utf8.decode(raw, final=not raw)
            cursor = 0
            return bool(raw)

        def peek():
            nonlocal cursor, byte_offset
            while True:
                end = whitespace.match(buffer, cursor).end()
                byte_offset += end - cursor  # JSON whitespace is ASCII.
                cursor = end
                if cursor < len(buffer):
                    return buffer[cursor]
                if not refill(chunk_size):
                    raise ValueError("unexpected end of manuscript")

        try:
            if peek() != "[":
                raise ValueError("expected an array")
            cursor += 1
            byte_offset += 1
            while peek() != "]":
                if index.starts:
                    if buffer[cursor] != ",":
                        raise ValueError("expected a separator")
                    cursor += 1
                    byte_offset += 1
                    peek()
                size = chunk_size
                while True:
                    try:
                        block, end = parser.raw_decode(buffer, cursor)
                        break
                    except json.JSONDecodeError:
                        # Ordinary blocks fit in a chunk. For a large block, double the
                        # read so partial parses never grow quadratically with its size.
                        if not refill(size):
                            raise
                        size *= 2
                encoded = buffer[cursor:end].encode()
                number = len(index.starts)
                index.positions[block["id"]] = number
                if not number or block["type"] == "heading":
                    index.headings.append(number)
                index.starts.append(byte_offset)
                index.lengths.append(len(encoded))
                index.hashes.extend(hashlib.sha256(encoded).digest())
                cursor, byte_offset = end, byte_offset + len(encoded)
                del block, encoded
            if buffer[cursor + 1:].strip(" \t\r\n") or utf8.getstate()[0]:
                raise ValueError("unexpected data after manuscript")
        except (ValueError, KeyError, TypeError) as exc:
            raise DomainError("corrupt_object", "内容对象中的块数据损坏") from exc
        for raw in iter(lambda: file.read(chunk_size), b""):
            if raw.strip(b" \t\r\n"):
                raise DomainError("corrupt_object", "内容对象尾部数据损坏")
            checksum.update(raw)
        if checksum.hexdigest() != sha:
            raise DomainError("corrupt_object", "内容对象哈希不匹配")
        return index

    def block(self, file, i):
        file.seek(self.starts[i])
        raw = file.read(self.lengths[i])
        if hashlib.sha256(raw).digest() != self.hashes[32 * i:32 * (i + 1)]:
            raise DomainError("corrupt_object", "内容块哈希不匹配")
        return json.loads(raw)


class RevisionPages:
    def __init__(self, wb):
        self.wb = wb
        self.cache = OrderedDict()
        self.cached_blocks = 0
        self.builds = {}
        self.lock = Lock()

    def index(self, file, sha):
        stat = os.fstat(file.fileno())
        key = (sha, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        with self.lock:
            found = self.cache.get(key)
            if found is not None:
                self.cache.move_to_end(key)
                return found
            building = self.builds.get(key)
            if building is None:
                self.builds[key] = future = Future()
        if building is not None:
            return building.result()
        try:
            result = DocumentIndex.build(file, sha)
            count = len(result.starts)
            with self.lock:
                if count <= 100_000:
                    while self.cache and (len(self.cache) >= 16 or self.cached_blocks + count > 100_000):
                        _, evicted = self.cache.popitem(last=False)
                        self.cached_blocks -= len(evicted.starts)
                    self.cache[key] = result
                    self.cached_blocks += count
                future.set_result(result)
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with self.lock:
                self.builds.pop(key)
        return result

    def page(self, revision_id, offset=0, limit=12, block_id=None):
        if offset < 0 or not 1 <= limit <= 100:
            raise DomainError("page", "整理稿分页范围无效")
        revision = self.wb.revision(revision_id, summary=True)
        sha = revision["document_sha"]
        with self.wb.project.object_path(sha).open("rb") as file:
            index = self.index(file, sha)
            total = len(index.starts)
            if block_id is not None:
                if block_id not in index.positions:
                    raise DomainError("block_missing", "此修订中没有指定的内容块", 404)
                offset = index.positions[block_id] // limit * limit
            stop = min(offset + limit, total)
            blocks = []
            for i in range(offset, stop):
                block = index.block(file, i)
                previous = bisect_left(index.headings, i) - 1
                following = bisect_right(index.headings, i)
                blocks.append({**block, "can_structure_edit": is_plain_paragraph(block),
                               "previous_chapter": index.headings[previous] if previous >= 0 else -1,
                               "next_chapter": index.headings[following] if following < len(index.headings) else -1})
            neighbors = {}
            for i in (offset - 1, stop, stop + 1):
                if blocks and 0 <= i < total:
                    block = index.block(file, i)
                    neighbors[i] = {"id": block["id"], "type": block["type"], "text": block["text"][:90],
                                    "can_structure_edit": is_plain_paragraph(block)}
        ids = json.dumps([b["id"] for b in blocks])
        with self.wb.project.connect() as db:
            changes = [unpack(r) for r in db.execute("""
                WITH visible AS (SELECT value AS id FROM json_each(?))
                SELECT o.* FROM operations o WHERE output_revision=? AND (
                    json_extract(payload,'$.output_block') IN visible OR
                    (json_extract(payload,'$.type')='move_block' AND json_extract(payload,'$.block_id') IN visible) OR
                    EXISTS (SELECT 1 FROM json_each(payload,'$.output_blocks') WHERE value IN visible))
                ORDER BY o.rowid""", (ids, revision_id))]
        return {"revision": revision, "total": total, "offset": offset, "blocks": blocks,
                "neighbors": neighbors, "changes": changes}

    def targets(self, revision_id, number, query, exclude):
        revision = self.wb.revision(revision_id, summary=True)
        sha = revision["document_sha"]
        with self.wb.project.object_path(sha).open("rb") as file:
            index = self.index(file, sha)
            total = len(index.starts)

            def target(i, block):
                return {"id": block["id"], "number": i + 1, "type": block["type"],
                        "text": block["text"][:120],
                        "next_id": index.block(file, i + 1)["id"] if i + 1 < total else None}

            selected = target(number - 1, index.block(file, number - 1)) if 1 <= number <= total else None
            matches = []
            query = query.strip().casefold()
            if query:
                for i in range(total):
                    block = index.block(file, i)
                    if block["id"] != exclude and query in block["text"].casefold():
                        matches.append(target(i, block))
                        if len(matches) == 12:
                            break
        return {"selected": selected, "matches": matches}

    def search_text(self, revision_id):
        revision = self.wb.revision(revision_id, summary=True)
        blocks = self.wb.project.read_json(revision["document_sha"])
        return [{"id": b["id"], "type": b["type"], "text": b["text"]} for b in blocks]


def revision_pages_router(wb):
    from fastapi import APIRouter
    pages = wb.document_pages
    router = APIRouter(prefix="/api/revisions/{revision_id}")

    @router.get("/blocks")
    def blocks(revision_id: str, offset: int = 0, limit: int = 12, block_id: str | None = None):
        return pages.page(revision_id, offset, limit, block_id)

    @router.get("/block-targets")
    def targets(revision_id: str, number: int = 0, query: str = "", exclude: str = ""):
        return pages.targets(revision_id, number, query, exclude)

    @router.get("/search-text")
    def search_text(revision_id: str):
        return pages.search_text(revision_id)

    return router
