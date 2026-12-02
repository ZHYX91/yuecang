"""Bounded views backed by immutable extraction block indexes."""
from __future__ import annotations

import json
from array import array
from collections import OrderedDict
from contextlib import ExitStack, contextmanager
from threading import Lock

from yuecang.storage.project import DomainError

from .rows import unpack
from .source_block_index import PREVIEW_FIELDS
from .source_spans import selection_ids


class SourcePreview:
    def __init__(self, project, indexes):
        self.project = project
        self.indexes = indexes
        self.searches = OrderedDict()
        self.search_lock = Lock()

    def summary(self, source_id):
        with self.project.connect() as db:
            row = db.execute("""SELECT id,asset_sha,name,status,blocks_sha,block_count,issues,parser,created,
                json_set(metadata, '$.suggested_segments', json((
                    SELECT json_group_array(json_set(json_remove(value, '$.block_ids'), '$.block_count',
                                                          COALESCE(json_array_length(value, '$.block_ids'), 0)))
                    FROM json_each(sources.metadata, '$.suggested_segments')
                ))) AS metadata FROM sources WHERE id=?""", (source_id,)).fetchone()
        if row is None:
            raise DomainError("not_found", "对象不存在", 404)
        return unpack(row)

    def header(self, source_id, *, metadata=False):
        if not isinstance(source_id, str) or not source_id:
            raise DomainError("identifier", "对象标识必须为非空文字")
        try:
            source_id.encode("utf-8")
        except UnicodeError as exc:
            raise DomainError("identifier", "对象标识包含无效字符") from exc
        fields = "id,asset_sha,name,blocks_sha,block_count"
        if metadata:
            fields += """,json_extract(metadata,'$.source_format') AS source_format,
                       json_extract(metadata,'$.derived_from') AS derived_from,
                       json_extract(metadata,'$.recovery_options') AS recovery_options"""
        with self.project.connect() as db:
            row = db.execute(f"SELECT {fields} FROM sources WHERE id=?", (source_id,)).fetchone()
        if row is None:
            raise DomainError("not_found", "对象不存在", 404)
        return row

    @contextmanager
    def open(self, source):
        if source["blocks_sha"] is None:
            yield None, None
            return
        with self.indexes.open(source["blocks_sha"]) as (file, index):
            if len(index) != source["block_count"]:
                raise DomainError("corrupt_object", "来源内容块数量与提取记录不符")
            yield file, index

    def page(self, source_id, *, offset=0, limit=15, search="", block_id=None, segment=None, preview_limit=8000):
        if offset < 0 or not 1 <= limit <= 100 or not 1 <= preview_limit <= 8000:
            raise DomainError("source_page", "来源分页范围无效")
        search = search.strip().lower()
        if len(search) > 256:
            raise DomainError("source_page", "来源筛选文字须在 256 字内")
        source = self.header(source_id)
        with self.open(source) as (file, index):
            if index is None:
                if block_id is not None or segment is not None:
                    raise DomainError("source_block", "来源中没有这个块或题名范围", 404)
                return {"offset": 0, "total": 0, "blocks": [], "dispositions": []}
            if segment is None:
                numbers = range(len(index))
            else:
                numbers = self._segment(source_id, segment, index)
            focus = index.positions.get(block_id) if block_id is not None else None
            if block_id is not None and focus is None:
                raise DomainError("source_block", "来源中没有这个块", 404)
            if search:
                matches, starts = self._search(file, index, numbers, (source["blocks_sha"], segment, search))
                total = len(matches)
                if focus is not None:
                    offset = _focus_offset(matches, focus, limit)
                offset = _page_offset(offset, total, limit)
                visible = zip(matches[offset:offset + limit], starts[offset:offset + limit])
            else:
                total = len(numbers)
                if focus is not None:
                    offset = _focus_offset(numbers, focus, limit)
                offset = _page_offset(offset, total, limit)
                visible = [(i, 0) for i in numbers[offset:offset + limit]]
            cap = min(preview_limit, 120_000 // limit)
            blocks = [_preview_block(index, file, source_id, i, start, cap) for i, start in visible]
        ids = json.dumps([block["id"] for block in blocks])
        with self.project.connect() as db:
            dispositions = [dict(row) for row in db.execute("""SELECT block_id,kind FROM dispositions
                WHERE source_id=? AND block_id IN (SELECT value FROM json_each(?))
                GROUP BY block_id,kind ORDER BY block_id,min(start),kind""", (source_id, ids))]
        return {"offset": offset, "total": total, "blocks": blocks, "dispositions": dispositions}

    def _search(self, file, index, numbers, key):
        with self.search_lock:
            if key in self.searches:
                self.searches.move_to_end(key)
                return self.searches[key]
        matches, starts = array("Q"), array("Q")
        for i in numbers:
            start = _match_start(index.block(file, i)["text"], key[-1])
            if start is not None:
                matches.append(i)
                starts.append(start)
        if len(matches) <= 100_000:
            with self.search_lock:
                self.searches[key] = matches, starts
                self.searches.move_to_end(key)
                if len(self.searches) > 4:
                    self.searches.popitem(last=False)
        return matches, starts

    def _segment(self, source_id, segment, index):
        if segment < 0:
            raise DomainError("source_segment", "来源中没有这个题名范围", 404)
        with self.project.connect() as db:
            row = db.execute("SELECT json_extract(metadata,?) FROM sources WHERE id=?",
                             (f"$.suggested_segments[{segment}].block_ids", source_id)).fetchone()
        if row[0] is None:
            raise DomainError("source_segment", "来源中没有这个题名范围", 404)
        try:
            return sorted(index.positions[block_id] for block_id in json.loads(row[0]))
        except KeyError as exc:
            raise DomainError("corrupt_object", "题名范围与来源内容块不符") from exc

    def spans(self, spans, *, preview_limit=None):
        if not isinstance(spans, list) or not 1 <= len(spans) <= 100:
            raise DomainError("source_spans", "请求须包含 1 至 100 个来源片段")
        if preview_limit is not None and (type(preview_limit) is not int or not 1 <= preview_limit <= 4096):
            raise DomainError("source_spans", "来源摘录预览上限无效")
        items, readers = [], {}
        length = 0
        with ExitStack() as stack:
            for span in spans:
                sid, bid = selection_ids(span)
                if not span.keys() <= {"source_id", "block_id", "start", "end", "preview_start"}:
                    raise DomainError("source_spans", "来源片段包含未知字段")
                if sid not in readers:
                    source = self.header(sid, metadata=True)
                    file, index = stack.enter_context(self.open(source))
                    readers[sid] = source, file, index
                source, file, index = readers[sid]
                number = index.positions.get(bid) if index is not None else None
                if number is None:
                    raise DomainError("source_block", "来源内容块不存在", 404)
                # Range display can examine individual text positions within a structured
                # block. Selection/assembly still enforces whole structured blocks.
                size = index.text_lengths[number]
                start, end = _span_bounds(span, size)
                a = span.get("preview_start", start)
                if type(a) is not int or not start <= a <= end or (preview_limit is None and a != start):
                    raise DomainError("source_spans", "来源摘录预览起点无效")
                z = end if preview_limit is None else min(end, a + preview_limit)
                length += z - a
                if length > 256 * 1024:
                    raise DomainError("source_spans", "来源摘录超过单次读取上限")
                block, (text,) = index.excerpts(file, number, (a, z))
                items.append({"source_id": sid, "block_id": bid, "source_name": source["name"],
                              "start": start, "end": end, "preview_start": a, "preview_end": z,
                              "number": number + 1, "type": block["type"], "text": text, "text_length": size,
                              **{key: block[key] for key in ("resource", "resources") if key in block}})
                if source["derived_from"]:
                    items[-1]["source_metadata"] = {"derived_from": source["derived_from"],
                                                   "recovery_options": json.loads(source["recovery_options"] or "{}")}
        return {"spans": items}

    def resource(self, source_id, sha):
        source = self.header(source_id)
        if sha == source["asset_sha"]:
            return {"name": source["name"]}
        with self.project.connect() as db:
            bound = db.execute("""SELECT 1 FROM object_refs WHERE owner='source' AND owner_id=?
                                  AND sha=? AND role='resource'""", (source_id, sha)).fetchone()
        if bound:
            with self.open(source) as (_, index):
                if index is not None and (resource := index.resources.get(sha)) is not None:
                    return resource
        raise DomainError("resource_scope", "资源不属于当前来源", 404)


def _page_offset(offset, total, limit):
    return offset if offset < total else max(0, (total - 1) // limit * limit)


def _focus_offset(numbers, target, limit):
    try:
        return numbers.index(target) // limit * limit
    except ValueError as exc:
        raise DomainError("source_block", "当前筛选范围中没有这个块", 404) from exc


def _match_start(text, search):
    lowered = text.lower()
    pos = lowered.find(search)
    if pos < 0:
        return None
    if len(text) != len(lowered):
        length = 0
        for index, char in enumerate(text):
            length += len(char.lower())
            if length > pos:
                return index
    return pos


def _preview_block(index, file, source_id, number, match, limit):
    size = index.text_lengths[number]
    start = max(0, min(match - limit // 4, size - limit))
    block, (text,) = index.excerpts(file, number, (start, start + limit))
    return {**{key: block[key] for key in PREVIEW_FIELDS if key in block}, "source_id": source_id,
            "number": number + 1, "text_start": start, "text_length": size, "text": text}


def _span_bounds(span, size):
    start, end = span.get("start"), span.get("end")
    if start is None:
        start = 0
    if end is None:
        end = size
    if type(start) is not int or type(end) is not int or not 0 <= start <= end <= size:
        raise DomainError("span", "来源范围越界")
    return start, end
