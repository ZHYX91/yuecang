"""Read the immutable source anchors behind a manuscript selection."""
from __future__ import annotations

from functools import lru_cache

from yuecang.application.service import unpack
from yuecang.storage.project import DomainError


def _trace_reader(wb, db, revision):
    """Reuse revision indices and operation records while tracing one frozen manuscript."""
    current_index = {b["id"]: b for b in revision["blocks"]}

    @lru_cache(maxsize=3)
    def historical_index(document):
        record = wb.revision(document)
        if record["book_id"] != revision["book_id"]:
            raise DomainError("source_anchor", "引用的修订属于其他图书")
        return {b["id"]: b for b in record["blocks"]}

    @lru_cache(maxsize=1024)
    def operation(operation_id):
        row = db.execute("SELECT * FROM operations WHERE id=?", (operation_id,)).fetchone()
        if row is None:
            raise DomainError("source_anchor", "找不到对应的修订操作")
        return unpack(row)

    def trace(block_id, start=None, end=None):
        block = current_index.get(block_id)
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
            index = current_index if document == revision["id"] else historical_index(document)
            current = index.get(bid)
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
    revision = wb.revision(revision_id)
    with wb.project.connect() as db:
        trace = _trace_reader(wb, db, revision)
        unique = dict.fromkeys(row[:5] for row in trace(block_id, start, end))
    return [{"source_id": sid, "block_id": bid, "start": a, "end": z, "role": role}
            for sid, bid, a, z, role in unique]


def manuscript_locations(wb, revision_id, source_id, block_id, start=None, end=None, *, page=False, cursor=0, skip=0):
    source = wb.source(source_id)
    block = next((b for b in source["blocks"] if b["id"] == block_id), None)
    if block is None:
        raise DomainError("source_anchor", "来源中没有这个块", 404)
    if page:
        number = (block.get("locator") or {}).get("page")
        if start is not None or end is not None or not number or source["metadata"].get("source_format") != "pdf":
            raise DomainError("source_page", "原件没有可靠的 PDF 页码")
        targets = {b["id"]: (0, len(b["text"])) for b in source["blocks"] if (b.get("locator") or {}).get("page") == number}
    else:
        if start is None and end is None:
            start, end = 0, len(block["text"])
        if type(start) is not int or type(end) is not int or not 0 <= start <= end <= len(block["text"]):
            raise DomainError("source_anchor", "来源选区无效")
        targets = {block_id: (start, end)}
    revision = wb.revision(revision_id)
    blocks = revision["blocks"]
    if not 0 <= cursor <= len(blocks) or skip < 0:
        raise DomainError("source_cursor", "整理稿位置分页参数无效")
    # A query page bounds both the manuscript scan and the response. A single
    # source sentence can have many independent uses, including in one block.
    stop = min(cursor + 1024, len(blocks))
    items = []
    with wb.project.connect() as db:
        trace = _trace_reader(wb, db, revision)
        for i in range(cursor, stop):
            manuscript = blocks[i]
            matches = set()
            for sid, bid, a, z, role, output_start, output_end in trace(manuscript["id"]):
                if sid != source_id or bid not in targets:
                    continue
                target_start, target_end = targets[bid]
                left, right = max(target_start, a), min(target_end, z)
                if right <= left and not (a == z == target_start == target_end):
                    continue
                if role == "copy":
                    output_end = output_start + right - a
                    output_start += left - a
                matches.add((output_start, output_end, role))
            for index, (a, z, role) in enumerate(sorted(matches)):
                if i == cursor and index < skip:
                    continue
                if len(items) == 24:
                    return {"items": items, "next": {"cursor": i, "skip": index}}
                items.append({"block_id": manuscript["id"], "number": i + 1, "start": a, "end": z,
                              "role": role, "text": manuscript["text"][a:min(z, a + 60)]})
    return {"items": items, "next": {"cursor": stop, "skip": 0} if stop < len(blocks) else None}


def _excerpt(source, index, anchor):
    blocks = source["blocks"]
    block = blocks[index]
    a, z = anchor["start"], anchor["end"]
    if not 0 <= a <= z <= len(block["text"]):
        raise DomainError("source_anchor", "原件摘录与保存的来源区间不一致")
    page = (block.get("locator") or {}).get("page")
    source_format = source["metadata"].get("source_format")
    preview_end = min(z, a + 3000)
    pdf_page = bool(page and source_format == "pdf")

    def neighbor(direction):
        for i in range(index + direction, len(blocks) if direction > 0 else -1, direction):
            item = blocks[i]
            other_page = (item.get("locator") or {}).get("page")
            if not pdf_page or (other_page and other_page != page):
                return {"id": item["id"], "number": i + 1, "page": other_page}
        return None

    return {**anchor, "name": source["name"], "text": block["text"][a:preview_end],
            "before": block["text"][max(0, a - 40):a], "after": block["text"][z:z + 40],
            "truncated": preview_end < z, "page": page, "page_preview": pdf_page,
            "image_asset": source["asset_sha"] if source_format == "image" and
                           source["name"].lower().endswith((".png", ".jpg", ".jpeg")) else None,
            "previous": neighbor(-1), "following": neighbor(1), "number": index + 1}


def original_excerpt(wb, source_id, block_id):
    source = wb.source(source_id)
    for i, block in enumerate(source["blocks"]):
        if block["id"] == block_id:
            return _excerpt(source, i, {"source_id": source_id, "block_id": block_id, "start": 0,
                                        "end": len(block["text"]), "role": "source"})
    raise DomainError("source_anchor", "来源中没有这个块", 404)


def source_witnesses(wb, revision_id, block_id, start=None, end=None, *, offset=0):
    if type(offset) is not int or offset < 0:
        raise DomainError("source_anchor", "来源摘录起点无效")
    anchors = source_anchors(wb, revision_id, block_id, start, end)
    items, sources = [], {}
    for anchor in anchors[offset:offset + 8]:
        sid = anchor["source_id"]
        if sid not in sources:
            source = wb.source(sid)
            sources[sid] = (source, {b["id"]: i for i, b in enumerate(source["blocks"])})
        source, indices = sources[sid]
        index = indices.get(anchor["block_id"])
        if index is None:
            raise DomainError("source_anchor", "原件摘录引用的块不存在")
        items.append(_excerpt(source, index, anchor))
    next_offset = offset + len(items)
    return {"items": items, "total": len(anchors), "offset": offset,
            "next_offset": next_offset if next_offset < len(anchors) else None}
