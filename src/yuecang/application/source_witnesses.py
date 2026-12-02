"""Read the immutable source anchors behind a manuscript selection."""
from __future__ import annotations

from collections import defaultdict
from contextlib import ExitStack
from functools import lru_cache

from .source_index import WINDOW, WindowTooLarge

from yuecang.application.service import unpack
from yuecang.storage.project import DomainError


def _trace_reader(wb, db, revision, current_block, dependencies=None):
    """Reuse revision indices and operation records while tracing one frozen manuscript."""
    @lru_cache(maxsize=32)
    def historical_document(document):
        record = wb.project.row("revisions", document, db)
        if record["book_id"] != revision["book_id"]:
            raise DomainError("source_anchor", "引用的修订属于其他图书")
        if dependencies is not None:
            dependencies.revision(record)
        return record["document_sha"]

    @lru_cache(maxsize=32)
    def historical_block(document, block_id):
        sha = historical_document(document)
        with wb.project.object_path(sha).open("rb") as file:
            index = wb.document_pages.index(file, sha)
            i = index.positions.get(block_id)
            block = index.block(file, i) if i is not None else None
            if dependencies is not None:
                dependencies.checked_file(sha, file)
            return block

    @lru_cache(maxsize=1024)
    def operation(operation_id):
        row = db.execute("SELECT * FROM operations WHERE id=?", (operation_id,)).fetchone()
        if row is None:
            raise DomainError("source_anchor", "找不到对应的修订操作")
        if dependencies is not None:
            dependencies.operation(row)
        return unpack(row)

    def trace(block_id, start=None, end=None):
        block = current_block(block_id)
        if block is None:
            raise DomainError("source_anchor", "当前修订没有这个块", 404)
        if start is None and end is None:
            start, end = 0, len(block["text"])
        if type(start) is not int or type(end) is not int or not 0 <= start <= end <= len(block["text"]):
            raise DomainError("source_anchor", "选区须在此块的已保存文字范围内")

        # Carry the selected output span alongside each origin. Only a chain
        # of copies permits character-for-character reverse navigation.
        pending = [(False, revision["id"], block_id, start, end, "copy", start, end)]
        seen = set()
        while pending:
            marker = pending.pop()
            if marker in seen:
                continue
            seen.add(marker)
            if len(seen) > 10000:
                raise DomainError("source_anchor_limit", "此范围的来源记录过多，请选择较短的一段文字")
            is_source, document, bid, a, z, role, manuscript_start, manuscript_end = marker
            if is_source:
                yield (document, bid, a, z, role, manuscript_start, manuscript_end)
                continue
            current = current_block(bid) if document == revision["id"] else historical_block(document, bid)
            if current is None:
                raise DomainError("source_anchor", "找不到来源记录引用的内容块")
            links = []
            for edge in current.get("provenance", []):
                left, right = max(a, edge["output_start"]), min(z, edge["output_end"])
                empty_copy = not current["text"] and edge["kind"] == "copy" and left == right == 0
                if right <= left and not empty_copy:
                    continue
                output = ((manuscript_start + left - a, manuscript_start + right - a)
                          if role == "copy" else (manuscript_start, manuscript_end))
                if edge["kind"] == "copy":
                    span = edge.get("source") or edge
                    origin = span["start"] + left - edge["output_start"]
                    source_id = span.get("source_id")
                    links.append((source_id is not None, source_id or span["revision_id"], span["block_id"],
                                  origin, origin + right - left, role, *output))
                elif edge["kind"] == "edit":
                    record = operation(edge["operation_id"])
                    old = record["payload"]
                    if old["end"] > old["start"]:
                        links.append((False, record["input_revision"], old["input_block"], old["start"],
                                      old["end"], "evidence" if role == "evidence" else "original", *output))
                    for ref in edge.get("evidence", []):
                        if ref.get("source_id"):
                            links.append((True, ref["source_id"], ref["block_id"], ref["start"], ref["end"], "evidence", *output))
                        elif ref.get("kind") == "merge_input":
                            links.append((False, ref["revision_id"], ref["block_id"], ref["start"], ref["end"], "evidence", *output))
            pending.extend(reversed(links))
    return trace


def source_anchors(wb, revision_id, block_id, start=None, end=None):
    revision = wb.revision(revision_id, summary=True)
    sha = revision["document_sha"]
    with wb.project.object_path(sha).open("rb") as file, wb.project.connect() as db:
        index = wb.document_pages.index(file, sha)

        @lru_cache(maxsize=32)
        def current_block(bid):
            number = index.positions.get(bid)
            return index.block(file, number) if number is not None else None

        trace = _trace_reader(wb, db, revision, current_block)
        unique = dict.fromkeys(row[:5] for row in trace(block_id, start, end))
    return [{"source_id": sid, "block_id": bid, "start": a, "end": z, "role": role}
            for sid, bid, a, z, role in unique]


def _targets(wb, source_id, block_id, start, end, page):
    preview = wb.sources.preview
    source = preview.header(source_id, metadata=page)
    with preview.open(source) as (_, index):
        at = index.positions.get(block_id) if index is not None else None
        if at is None:
            raise DomainError("source_anchor", "来源中没有这个块", 404)
        if page:
            number = index.pages[at]
            if start is not None or end is not None or not number or source["source_format"] != "pdf":
                raise DomainError("source_page", "原件没有可靠的 PDF 页码")
            return {index.block_ids[i]: (0, index.text_lengths[i]) for i, reported in enumerate(index.pages)
                    if reported == number}
        length = index.text_lengths[at]
        if start is None and end is None:
            start, end = 0, length
        if type(start) is not int or type(end) is not int or not 0 <= start <= end <= length:
            raise DomainError("source_anchor", "来源选区无效")
        return {block_id: (start, end)}


def _intersection(target, a, z, role, output_start, output_end):
    left, right = max(target[0], a), min(target[1], z)
    if right <= left and not (a == z == target[0] == target[1]):
        return None
    if role == "copy":
        output_end = output_start + right - a
        output_start += left - a
    return output_start, output_end, role


def _window_matches(wb, db, revision, blocks, positions, begin, end, source_id, targets, verified):
    def load(dependencies=None):
        page = [(i, blocks(i)) for i in range(begin, end)]
        by_id = {b["id"]: b for _, b in page}
        def current_block(block_id):
            if block_id in by_id:
                return by_id[block_id]
            i = positions.get(block_id)
            return blocks(i) if i is not None else None

        trace = _trace_reader(wb, db, revision, current_block, dependencies)
        for i, b in page:
            for origin in trace(b["id"]):
                yield i, origin

    def build(window):
        for i, origin in load(window):
            window.add(i, origin)

    key = revision["id"], revision["document_sha"], begin
    try:
        window = wb.source_locations.window(key, wb, db, revision["book_id"], verified, build)
    except WindowTooLarge:
        # Keep streaming even when one manuscript block has thousands of uses.
        active_number, matches = None, set()
        for i, (sid, bid, *span) in load():
            if i != active_number:
                if matches:
                    yield active_number, sorted(matches)
                active_number, matches = i, set()
            if sid == source_id and bid in targets and (match := _intersection(targets[bid], *span)):
                matches.add(match)
        if matches:
            yield active_number, sorted(matches)
        return
    matches = defaultdict(set)
    for bid, target in targets.items():
        for i, *span in window.origins.get((source_id, bid), ()):
            if match := _intersection(target, *span):
                matches[i].add(match)
    for i in sorted(matches):
        yield i, sorted(matches[i])


def manuscript_locations(wb, revision_id, source_id, block_id, start=None, end=None, *, page=False, cursor=0, skip=0):
    targets = _targets(wb, source_id, block_id, start, end, page)
    revision = wb.revision(revision_id, summary=True)
    sha = revision["document_sha"]
    with wb.project.object_path(sha).open("rb") as file, wb.project.connect() as db:
        db.execute("BEGIN")
        index = wb.document_pages.index(file, sha)
        total = len(index.starts)
        if not 0 <= cursor <= total or skip < 0:
            raise DomainError("source_cursor", "整理稿位置分页参数无效")
        stop = min(cursor + 1024, total)
        items, verified = [], {}
        def block_at(i):
            return index.block(file, i)
        for begin in range(cursor - cursor % WINDOW, stop, WINDOW):
            for i, matches in _window_matches(wb, db, revision, block_at, index.positions, begin, min(begin + WINDOW, total),
                                              source_id, targets, verified):
                if not cursor <= i < stop:
                    continue
                block = block_at(i)
                for j, (a, z, role) in enumerate(matches):
                    if i == cursor and j < skip:
                        continue
                    if len(items) == 24:
                        return {"items": items, "next": {"cursor": i, "skip": j}}
                    items.append({"block_id": block["id"], "number": i + 1, "start": a, "end": z,
                                  "role": role, "text": block["text"][a:min(z, a + 60)]})
    return {"items": items, "next": {"cursor": stop, "skip": 0} if stop < total else None}


def _excerpt(source, file, index, number, anchor):
    a, z = anchor["start"], anchor["end"]
    if not 0 <= a <= z <= index.text_lengths[number]:
        raise DomainError("source_anchor", "原件摘录与保存的来源区间不一致")
    page = index.pages[number]
    source_format = source["source_format"]
    preview_end = min(z, a + 3000)
    pdf_page = bool(page and source_format == "pdf")

    def neighbor(direction):
        for i in range(number + direction, len(index) if direction > 0 else -1, direction):
            other_page = index.pages[i]
            if not pdf_page or (other_page and other_page != page):
                return {"id": index.block_ids[i], "number": i + 1, "page": other_page}
        return None

    relative_start = max(0, a - 40)
    _, (excerpt, after) = index.excerpts(file, number, (relative_start, preview_end), (z, z + 40))
    return {**anchor, "name": source["name"], "text": excerpt[a - relative_start:],
            "before": excerpt[:a - relative_start], "after": after,
            "truncated": preview_end < z, "page": page, "page_preview": pdf_page,
            "image_asset": source["asset_sha"] if source_format == "image" and
                           source["name"].lower().endswith((".png", ".jpg", ".jpeg")) else None,
            "previous": neighbor(-1), "following": neighbor(1), "number": number + 1}


def original_excerpt(wb, source_id, block_id):
    preview = wb.sources.preview
    source = preview.header(source_id, metadata=True)
    with preview.open(source) as (file, index):
        number = index.positions.get(block_id) if index is not None else None
        if number is not None:
            return _excerpt(source, file, index, number, {"source_id": source_id, "block_id": block_id, "start": 0,
                                                        "end": index.text_lengths[number], "role": "source"})
    raise DomainError("source_anchor", "来源中没有这个块", 404)


def source_witnesses(wb, revision_id, block_id, start=None, end=None, *, offset=0):
    if type(offset) is not int or offset < 0:
        raise DomainError("source_anchor", "来源摘录起点无效")
    anchors = source_anchors(wb, revision_id, block_id, start, end)
    items, sources = [], {}
    preview = wb.sources.preview
    with ExitStack() as stack:
        for anchor in anchors[offset:offset + 8]:
            sid = anchor["source_id"]
            if sid not in sources:
                source = preview.header(sid, metadata=True)
                file, index = stack.enter_context(preview.open(source))
                sources[sid] = source, file, index
            source, file, index = sources[sid]
            number = index.positions.get(anchor["block_id"]) if index is not None else None
            if number is None:
                raise DomainError("source_anchor", "原件摘录引用的块不存在")
            items.append(_excerpt(source, file, index, number, anchor))
    next_offset = offset + len(items)
    return {"items": items, "total": len(anchors), "offset": offset,
            "next_offset": next_offset if next_offset < len(anchors) else None}
