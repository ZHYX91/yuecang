"""Read the immutable source anchors behind a manuscript selection."""
from __future__ import annotations

from functools import lru_cache

from yuecang.application.service import unpack
from yuecang.storage.project import DomainError


def source_anchors(wb, revision_id, block_id, start=None, end=None):
    revision = wb.revision(revision_id)

    @lru_cache(maxsize=3)
    def block_index(document):
        record = revision if document == revision_id else wb.revision(document)
        if record["book_id"] != revision["book_id"]:
            raise DomainError("source_anchor", "引用的修订属于其他图书")
        return {b["id"]: b for b in record["blocks"]}

    block = block_index(revision_id).get(block_id)
    if block is None:
        raise DomainError("source_anchor", "当前修订没有这个块", 404)
    if start is None and end is None:
        start, end = 0, len(block["text"])
    if type(start) is not int or type(end) is not int or not 0 <= start <= end <= len(block["text"]):
        raise DomainError("source_anchor", "选区须在此块的已保存文字范围内")

    # A copy keeps exact offsets. A replacement provides the whole earlier
    # passage or its explicit evidence; its characters need not align at all.
    pending = [(False, revision_id, block_id, start, end, "copy")]
    seen, anchors, operations = set(), [], {}
    with wb.project.connect() as db:
        while pending:
            marker = pending.pop()
            if marker in seen:
                continue
            seen.add(marker)
            if len(seen) > 10000:
                raise DomainError("source_anchor_limit", "此范围的来源记录过多，请选择较短的一段文字")
            is_source, document, bid, a, z, role = marker
            if is_source:
                anchors.append({"source_id": document, "block_id": bid, "start": a, "end": z, "role": role})
                continue
            current = block_index(document).get(bid)
            if current is None:
                raise DomainError("source_anchor", "找不到来源记录引用的内容块")
            links = []
            for edge in current.get("provenance", []):
                left, right = max(a, edge["output_start"]), min(z, edge["output_end"])
                empty_copy = not current["text"] and edge["kind"] == "copy" and left == right == 0
                if right <= left and not empty_copy:
                    continue
                if edge["kind"] == "copy":
                    span = edge.get("source") or edge
                    origin = span["start"] + left - edge["output_start"]
                    source_id = span.get("source_id")
                    links.append((source_id is not None, source_id or span["revision_id"], span["block_id"],
                                  origin, origin + right - left, role))
                elif edge["kind"] == "edit":
                    operation_id = edge["operation_id"]
                    if operation_id not in operations:
                        row = db.execute("SELECT * FROM operations WHERE id=?", (operation_id,)).fetchone()
                        if row is None:
                            raise DomainError("source_anchor", "找不到对应的修订操作")
                        operations[operation_id] = unpack(row)
                    operation = operations[operation_id]
                    old = operation["payload"]
                    if old["end"] > old["start"]:
                        links.append((False, operation["input_revision"], old["input_block"], old["start"],
                                      old["end"], "evidence" if role == "evidence" else "original"))
                    for ref in edge.get("evidence", []):
                        if ref.get("source_id"):
                            links.append((True, ref["source_id"], ref["block_id"], ref["start"], ref["end"], "evidence"))
                        elif ref.get("kind") == "merge_input":
                            links.append((False, ref["revision_id"], ref["block_id"], ref["start"], ref["end"], "evidence"))
            pending.extend(reversed(links))
    return anchors


def source_witnesses(wb, revision_id, block_id, start=None, end=None, *, offset=0):
    if type(offset) is not int or offset < 0:
        raise DomainError("source_anchor", "来源摘录起点无效")
    anchors = source_anchors(wb, revision_id, block_id, start, end)
    items, sources = [], {}
    for anchor in anchors[offset:offset + 8]:
        sid = anchor["source_id"]
        if sid not in sources:
            source = wb.source(sid)
            sources[sid] = (source, {b["id"]: b for b in source["blocks"]})
        source, blocks = sources[sid]
        block = blocks.get(anchor["block_id"])
        a, z = anchor["start"], anchor["end"]
        if block is None or not 0 <= a <= z <= len(block["text"]):
            raise DomainError("source_anchor", "原件摘录与保存的来源区间不一致")
        page = (block.get("locator") or {}).get("page")
        source_format = source["metadata"].get("source_format")
        inline_image = source_format == "image" and source["name"].lower().endswith((".png", ".jpg", ".jpeg"))
        preview_end = min(z, a + 3000)
        items.append({**anchor, "name": source["name"], "text": block["text"][a:preview_end],
                      "before": block["text"][max(0, a - 40):a], "after": block["text"][z:z + 40],
                      "truncated": preview_end < z, "page": page,
                      "page_preview": bool(page and source_format == "pdf"),
                      "image_asset": source["asset_sha"] if inline_image else None})
    next_offset = offset + len(items)
    return {"items": items, "total": len(anchors), "offset": offset,
            "next_offset": next_offset if next_offset < len(anchors) else None}
