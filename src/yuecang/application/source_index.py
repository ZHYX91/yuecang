"""Bounded reverse provenance index for frozen manuscript blocks."""
from __future__ import annotations

import hashlib
import json
import os
from collections import OrderedDict, defaultdict
from threading import Lock


WINDOW = 32
MAX_WINDOWS = 128
MAX_WINDOW_SPANS = 1024
MAX_SPANS = 16_384


class WindowTooLarge(Exception):
    """Use the ordinary streaming trace for this window."""


def _operation_hash(row):
    return row["input_revision"], hashlib.sha256(row["payload"].encode()).digest()


def _file_identity(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


class AnchorWindow:
    def __init__(self):
        self.origins = defaultdict(list)
        self.revisions = {}
        self.objects = {}
        self.operations = {}
        self.weight = 0

    def _reserve(self, *keys):
        # Product identifiers are ordinarily UUIDs or hashes. Unusually long
        # imported identifiers and dense provenance remain fully readable uncached.
        if self.weight >= MAX_WINDOW_SPANS or any(len(k) > 128 for k in keys):
            raise WindowTooLarge
        self.weight += 1

    def revision(self, row):
        self._reserve(row["id"])
        self.revisions[row["id"]] = row["document_sha"]

    def checked_file(self, sha, file):
        self.objects[sha] = _file_identity(os.fstat(file.fileno()))

    def operation(self, row):
        self._reserve(row["id"], row["input_revision"] or "")
        self.operations[row["id"]] = _operation_hash(row)

    def add(self, number, origin):
        sid, bid, a, z, role, output_start, output_end = origin
        self._reserve(sid, bid)
        self.origins[sid, bid].append((number, a, z, role, output_start, output_end))

    def valid(self, wb, db, book_id, verified):
        if self.operations:
            rows = db.execute("SELECT id,input_revision,payload FROM operations WHERE id IN (SELECT value FROM json_each(?))",
                              (json.dumps(list(self.operations)),))
            if {r["id"]: _operation_hash(r) for r in rows} != self.operations:
                return False
        if self.revisions:
            rows = db.execute("SELECT id,document_sha FROM revisions WHERE book_id=? AND id IN (SELECT value FROM json_each(?))",
                              (book_id, json.dumps(list(self.revisions))))
            if {r["id"]: r["document_sha"] for r in rows} != self.revisions:
                return False
            for sha, original in self.objects.items():
                if sha not in verified:
                    # Match checked_file's handle-based identity: path stat can
                    # report different metadata on Windows for the same file.
                    with wb.project.object_path(sha).open("rb") as file:
                        verified[sha] = _file_identity(os.fstat(file.fileno()))
                if verified[sha] != original:
                    return False
        return True


class SourceLocationIndex:
    def __init__(self):
        self.windows = OrderedDict()
        self.weight = 0
        self.lock = Lock()
        self.pdf_pages = OrderedDict()

    def window(self, key, wb, db, book_id, verified, build):
        with self.lock:
            found = self.windows.get(key)
            if found is not None:
                self.windows.move_to_end(key)
        if found is not None and found.valid(wb, db, book_id, verified):
            return found
        result = AnchorWindow()
        build(result)
        with self.lock:
            old = self.windows.pop(key, None)
            if old is not None:
                self.weight -= old.weight
            while self.windows and (len(self.windows) >= MAX_WINDOWS or self.weight + result.weight > MAX_SPANS):
                _, evicted = self.windows.popitem(last=False)
                self.weight -= evicted.weight
            self.windows[key] = result
            self.weight += result.weight
        return result

    def pdf_targets(self, sha, page, index, file):
        key = sha, page
        with self.lock:
            if key in self.pdf_pages:
                self.pdf_pages.move_to_end(key)
                return self.pdf_pages[key]
        targets = {}
        for i in range(len(index.starts)):
            block = index.block(file, i)
            if (block.get("locator") or {}).get("page") == page:
                targets[block["id"]] = (0, len(block["text"]))
        if len(targets) <= 256 and all(len(k) <= 128 for k in targets):
            with self.lock:
                self.pdf_pages[key] = targets
                if len(self.pdf_pages) > 32:
                    self.pdf_pages.popitem(last=False)
        return targets
