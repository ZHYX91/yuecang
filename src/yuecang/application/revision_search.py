"""Bounded search pages over immutable manuscript blocks."""
from __future__ import annotations

import re
from array import array
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from itertools import islice
from threading import BoundedSemaphore, Lock
from time import monotonic

import regex

from yuecang.storage.project import DomainError

from .revision_pages import document_identity

MAX_QUERY_LENGTH = 2048
MAX_SELECTED_BLOCKS = 2000
MAX_PAGE_SIZE = 40
MAX_MATCHES = 2_000_000
MAX_SNAPSHOT_BYTES = 256 * 1024**2
MAX_BLOCK_BYTES = 4 * 1024**2
MAX_REGEX_BLOCK_LENGTH = 256_000
MAX_REGEX_GROUPS = 128
MAX_MATCH_LENGTH = 16_384
PAGE_TEXT_BUDGET = 128 * 1024
PAGE_CAPTURE_BUDGET = 64 * 1024
CONTEXT_LENGTH = 24
REGEX_TIMEOUT = 0.35

WORD_BOUNDARY = regex.compile(r"\b", regex.WORD | regex.VERSION0)
NAMED_REFERENCE = re.compile(r"\\(?:\\|k<([^<>]+)>)")
LINE_BREAK = re.compile(r"[\r\n]")


def _search_limit(message):
    return DomainError("search_limit", message)


def _index_block(index, file, number):
    if index.lengths[number] > MAX_BLOCK_BYTES:
        raise _search_limit("查找范围包含过大的正文块，请缩小范围或先拆分该块")
    return index.block(file, number)


def _compile(query, use_regex, case_sensitive):
    if not use_regex and case_sensitive:
        return None
    if use_regex:
        pattern = NAMED_REFERENCE.sub(
            lambda match: rf"\g<{match[1]}>" if match[1] else match[0], query,
        )
    else:
        pattern = regex.escape(query)
    try:
        flags = regex.VERSION0 if case_sensitive else regex.VERSION0 | regex.IGNORECASE
        compiled = regex.compile(pattern, flags, cache_pattern=False)
    except (regex.error, OverflowError, RecursionError) as exc:
        raise DomainError("search_regex", "正则表达式无效，请检查语法") from exc
    if compiled.flags & regex.REVERSE:
        raise DomainError("search_regex", "查找不支持反向匹配表达式")
    if compiled.groups > MAX_REGEX_GROUPS:
        raise _search_limit("正则表达式包含过多捕获组，请简化表达式")
    return compiled


def _spans(text, query, pattern, use_regex, whole_word, check):
    if use_regex and len(text) > MAX_REGEX_BLOCK_LENGTH:
        raise _search_limit("正则查找范围包含过长的正文块，请缩小范围或先拆分该块")

    def literal_matches():
        end = 0
        while (start := text.find(query, end)) >= 0:
            end = start + len(query)
            yield start, end, None

    def boundary(position):
        return position in (0, len(text)) or WORD_BOUNDARY.match(text, position, timeout=REGEX_TIMEOUT)

    spans = literal_matches() if pattern is None else (
        (*match.span(), match) for match in pattern.finditer(text, timeout=min(REGEX_TIMEOUT, check()))
    )
    try:
        for number, (start, end, match) in enumerate(spans):
            if number % 128 == 0:
                check()
            if start >= end:
                raise DomainError("search_empty_match", "表达式命中了空字符串，请改为匹配实际文字后再查找")
            if not whole_word or (boundary(start) and boundary(end)):
                yield start, end, match
    except TimeoutError as exc:
        raise DomainError("search_timeout", "查找超时，请缩小范围或简化表达式") from exc


class _SearchPage:
    def __init__(self):
        self.matches = []
        self.remaining = PAGE_TEXT_BUDGET
        self.capture_budget = PAGE_CAPTURE_BUDGET

    def append(self, block, number, start, end, match, use_regex):
        text = block["text"]
        if end - start > MAX_MATCH_LENGTH:
            raise _search_limit("单条命中文字过长，请缩小表达式的匹配范围")
        hit = {
            "block_id": block["id"], "number": number + 1, "start": start, "end": end,
            "old_text": text[start:end], "before": text[max(0, start - CONTEXT_LENGTH):start],
            "after": text[end:end + CONTEXT_LENGTH],
        }
        self.remaining -= sum(len(hit[field]) for field in ("old_text", "before", "after"))
        if self.remaining < 0:
            raise _search_limit("本页命中文字过多，请缩小表达式的匹配范围")
        if use_regex and match.re.groups:
            groups = match.regs
            names = match.re.groupindex
            # Named captures appear twice in the JSON.
            capture_length = sum(end - start for start, end in groups[1:])
            capture_length += sum(groups[i][1] - groups[i][0] + len(name) for name, i in names.items())
            if capture_length <= self.capture_budget:
                self.capture_budget -= capture_length
                hit["captures"] = match.groups()
                if names:
                    hit["named"] = match.groupdict()
            else:
                hit["capturesOmitted"] = True
        self.matches.append(hit)


class RevisionSearch:
    def __init__(self, wb):
        self.wb = wb
        self.pages = wb.document_pages
        self.counts = OrderedDict()
        self.cached_blocks = 0
        self.lock = Lock()
        self.slots = BoundedSemaphore(4)

    def _open(self, revision_id):
        revision = self.wb.project.row("revisions", revision_id)
        sha = revision["document_sha"]
        return self.wb.project.object_path(sha).open("rb"), sha

    def _index(self, file, sha, identity):
        if identity[3] > MAX_SNAPSHOT_BYTES:
            raise _search_limit("此修订的正文超过查找大小上限")
        return self.pages.index(file, sha)

    def chapters(self, revision_id, offset=0, limit=40):
        if offset < 0 or not 1 <= limit <= 100:
            raise DomainError("search_page", "查找章节的分页范围无效")
        file, sha = self._open(revision_id)
        with file:
            index = self._index(file, sha, document_identity(file, sha))
            total = len(index.headings)
            stop = min(total, offset + limit)
            items = []
            for number in index.headings[offset:stop]:
                block = _index_block(index, file, number)
                title = LINE_BREAK.split(block["text"].strip(), maxsplit=1)[0][:120] if block["type"] == "heading" else ""
                items.append({"id": block["id"], "index": number, "title": title or "正文"})
        return {"items": items, "total": total, "next_offset": stop if stop < total else None}

    @staticmethod
    def _scope(index, chapter_id, block_ids):
        if chapter_id is not None:
            start = index.positions.get(chapter_id, -1)
            position = bisect_left(index.headings, start)
            if position == len(index.headings) or index.headings[position] != start:
                raise DomainError("search_scope", "此修订中没有指定的章节", 404)
            stop = index.headings[position + 1] if position + 1 < len(index.headings) else len(index.starts)
            return range(start, stop)
        if block_ids is not None:
            try:
                return tuple(sorted({index.positions[block_id] for block_id in block_ids}))
            except KeyError as exc:
                raise DomainError("search_scope", "此修订中没有指定的内容块", 404) from exc
        return range(len(index.starts))

    def _remember(self, key, result):
        size = len(result[0])
        if size > 200_000:
            return
        with self.lock:
            if key in self.counts:
                return
            while self.counts and (len(self.counts) >= 24 or self.cached_blocks + size > 200_000):
                _, (blocks, _) = self.counts.popitem(last=False)
                self.cached_blocks -= len(blocks)
            self.counts[key] = result
            self.cached_blocks += size

    def search(self, revision_id, cancelled, *, query, regex=False, case_sensitive=True, whole_word=False,
               chapter_id=None, block_ids=None, offset=0, limit=MAX_PAGE_SIZE):
        if not isinstance(query, str) or not 1 <= len(query) <= MAX_QUERY_LENGTH:
            raise DomainError("search_query", "请输入 1 至 2048 个字符的查找内容")
        if any(type(flag) is not bool for flag in (regex, case_sensitive, whole_word)):
            raise DomainError("search_query", "查找选项无效")
        if type(offset) is not int or not 0 <= offset <= MAX_MATCHES or type(limit) is not int or not 1 <= limit <= MAX_PAGE_SIZE:
            raise DomainError("search_page", "查找的分页范围无效")
        if ((chapter_id is not None and (not isinstance(chapter_id, str) or not 1 <= len(chapter_id) <= 128))
                or (block_ids is not None and (chapter_id is not None or not isinstance(block_ids, list)
                    or len(block_ids) > MAX_SELECTED_BLOCKS
                    or any(not isinstance(block_id, str) or not 1 <= len(block_id) <= 128 for block_id in block_ids)))):
            raise DomainError("search_scope", "查找范围无效，最多可选择 2000 个内容块")
        if not self.slots.acquire(blocking=False):
            raise DomainError("search_busy", "正在处理其他查找，请稍后重试", 429)

        deadline = monotonic() + (8 if regex else 20)

        def check():
            if cancelled.is_set():
                raise DomainError("search_cancelled", "查找已取消")
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise DomainError("search_timeout", "查找超时，请缩小范围或简化表达式")
            return remaining

        try:
            check()
            pattern = _compile(query, regex, case_sensitive)
            file, sha = self._open(revision_id)
            with file:
                identity = document_identity(file, sha)
                index = self._index(file, sha, identity)
                scope = self._scope(index, chapter_id, block_ids)
                key = (identity, query, regex, case_sensitive, whole_word, scope)
                with self.lock:
                    cached = self.counts.get(key)
                    if cached is not None:
                        self.counts.move_to_end(key)
                check()
                result, counts = self._read(file, index, scope, cached, offset, limit, query,
                                            pattern, regex, whole_word, check)
                if document_identity(file, sha) != identity:
                    raise DomainError("corrupt_object", "查找期间正文内容对象发生变更")
                if cached is None:
                    self._remember(key, counts)
                return result
        finally:
            self.slots.release()

    @staticmethod
    def _read(file, index, scope, cached, offset, limit, query, pattern, use_regex, whole_word, check):
        page = _SearchPage()
        if cached is None:
            blocks, ends = array("I"), array("I")
            count = 0
            for number in scope:
                check()
                block = _index_block(index, file, number)
                prior = count
                for start, end, match in _spans(block["text"], query, pattern, use_regex, whole_word, check):
                    if offset <= count < offset + limit:
                        page.append(block, number, start, end, match, use_regex)
                    count += 1
                    if count > MAX_MATCHES:
                        raise _search_limit("命中数量过多，请缩小查找范围")
                if count > prior:
                    blocks.append(number)
                    ends.append(count)
        else:
            blocks, ends = cached
            count = ends[-1] if ends else 0
            for position in range(bisect_right(ends, offset), len(ends)):
                check()
                number = blocks[position]
                prior = ends[position - 1] if position else 0
                block = _index_block(index, file, number)
                spans = _spans(block["text"], query, pattern, use_regex, whole_word, check)
                for start, end, match in islice(spans, max(0, offset - prior), offset + limit - prior):
                    page.append(block, number, start, end, match, use_regex)
                if ends[position] >= offset + limit:
                    break
        return {"count": count, "matches": page.matches}, (blocks, ends)
