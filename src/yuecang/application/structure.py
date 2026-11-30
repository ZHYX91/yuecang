"""Structural changes anchored to immutable revision and block identities."""
from __future__ import annotations

import copy

from yuecang.core.hashing import sha256_text
from yuecang.formats.common import ExtractionError, xml_root
from yuecang.storage.project import DomainError, uid


_FIELDS = {
    "join_blocks": {"block_id", "next_block_id", "separator"},
    "split_block": {"block_id", "offset"},
    "move_block": {"block_id", "before_block_id"},
    "insert_block": {"before_block_id", "text"},
    "insert_source": {"before_block_id", "source"},
    "remove_block": {"block_id"},
}


# Legacy and edited Markdown blocks have no trustworthy original token. Cache
# only the classification and immutable revision-block ID, never book contents.
_markdown_paragraphs = {}


def _markdown_paragraph(block, attrs):
    original = block.get("source_span") or {}
    locator = block.get("locator") or {}
    token_type = attrs.get("markdown_block_type")
    if token_type and original.get("start") == 0 and "end" in locator and "start" in locator:
        if original.get("end") == locator["end"] - locator["start"]:
            return token_type == "paragraph_open" or (token_type == "unmapped" and not block["text"].strip())
    key = block.get("id")
    if key in _markdown_paragraphs:
        return _markdown_paragraphs[key]
    from yuecang.formats.plaintext import markdown_parser
    text = block["text"]
    tokens = markdown_parser().parse(text)
    roots = [t.type for t in tokens if t.level == 0 and t.map and t.nesting >= 0]
    plain = roots == ["paragraph_open"] or (not roots and not text.strip())
    if key:
        if len(_markdown_paragraphs) >= 8192:
            _markdown_paragraphs.clear()
        _markdown_paragraphs[key] = plain
    return plain


def with_structure_capabilities(revision):
    """Compute UI capabilities without adding presentation fields to frozen data."""
    return {**revision, "blocks": [{**b, "can_structure_edit": is_plain_paragraph(b)} for b in revision["blocks"]]}


def is_plain_paragraph(block):
    if block.get("type") != "paragraph" or block.get("resources"):
        return False
    attrs = block.get("attributes") or {}
    if attrs.get("links") or attrs.get("note_references") or attrs.get("structure_stale"):
        return False
    if attrs.get("raw_markdown"):
        return _markdown_paragraph(block, attrs)
    if attrs.get("source_tag") in {"li", "blockquote"}:
        return False
    if attrs.get("xml"):
        # EPUB preserves XML even for a plain <p>. Rich inline elements and
        # complex Word paragraphs must keep their structure as a single unit.
        if attrs.get("source_tag") != "p":
            return False
        try:
            return len(xml_root(attrs["xml"].encode())) == 0
        except ExtractionError:
            return False
    return True


def join_parts(left_text, right_text, separator=""):
    if separator not in ("", " "):
        raise DomainError("join_separator", "两段之间可选择直接连接或保留一个空格")
    left, right = left_text.rstrip("\r\n"), right_text.lstrip("\r\n")
    return left, right, left + separator + right


def _paragraph(text, provenance, *, raw_markdown=False):
    return {"id": uid(), "type": "paragraph", "level": None, "text": text, "provenance": provenance,
            "locator": {}, "attributes": {"raw_markdown": True} if raw_markdown else {}, "resources": []}


def _copy(revision_id, block, start, end, output_start):
    return {"kind": "copy", "revision_id": revision_id, "block_id": block["id"], "start": start, "end": end,
            "output_start": output_start, "output_end": output_start + end - start}


def _authored(record, actor, start, end):
    return {"kind": "authored", "operation_id": record["id"], "actor": actor, "output_start": start, "output_end": end}


def _raw(block):
    return bool((block.get("attributes") or {}).get("raw_markdown"))


def _join(revision_id, left, right, record, actor):
    if not is_plain_paragraph(left) or not is_plain_paragraph(right):
        raise DomainError("structure_kind", "仅可合并相邻的普通正文段落")
    separator = record.get("separator", "")
    a, b, text = join_parts(left["text"], right["text"], separator)
    edges = [_copy(revision_id, left, 0, len(a), 0)]
    if separator:
        edges.append(_authored(record, actor, len(a), len(a) + len(separator)))
    edges.append(_copy(revision_id, right, len(right["text"]) - len(b), len(right["text"]), len(a) + len(separator)))
    return _paragraph(text, edges, raw_markdown=_raw(left) or _raw(right))


def split_ranges(text, offset):
    if type(offset) is not int or not 0 < offset < len(text):
        raise DomainError("split_offset", "拆分位置须在段落内部，按 Unicode 码点计算")
    if text[offset-1:offset+1] == "\r\n":
        raise DomainError("split_offset", "不能在 CRLF 换行符中间拆分段落")
    left_end = right_start = offset
    if text[offset-1] in "\r\n":
        left_end -= 2 if text[max(0, offset-2):offset] == "\r\n" else 1
    elif text[offset] in "\r\n":
        right_start += 2 if text.startswith("\r\n", offset) else 1
    if left_end == 0 or right_start == len(text):
        raise DomainError("split_offset", "拆分后两段均需保留文字")
    return left_end, right_start


def _split(revision_id, block, offset):
    if not is_plain_paragraph(block):
        raise DomainError("structure_kind", "仅可拆分普通正文段落")
    text = block["text"]
    left_end, right_start = split_ranges(text, offset)
    return [_paragraph(text[a:b], [_copy(revision_id, block, a, b, 0)], raw_markdown=_raw(block))
            for a, b in ((0, left_end), (right_start, len(text)))]


def _insert_source(wb, revision, source):
    if not isinstance(source, dict) or set(source) - {"source_id", "block_id", "start", "end"}:
        raise DomainError("selection", "插入来源需要一个有效的原文区间")
    selected = wb._selections([source])[0]
    span = {key: selected[key] for key in ("source_id", "block_id", "start", "end")}
    block = copy.deepcopy(selected["block"])
    text = block["text"][span["start"]:span["end"]]
    block.update(id=uid(), text=text, source_span=span, provenance=[{
        "kind": "copy", "source": span, "output_start": 0, "output_end": len(text), "text_sha256": sha256_text(text)}])
    # Check the current assignments inside the commit transaction so reassignment
    # cannot publish a source slice from another edition during an insertion.
    def check(db):
        rows = db.execute("SELECT start,end FROM assignments WHERE book_id=? AND edition_id=? "
                          "AND source_id=? AND block_id=? AND start<=? AND end>=? ORDER BY start,end",
                          (revision["book_id"], revision["edition_id"], span["source_id"], span["block_id"],
                           span["end"], span["start"]))
        cursor = span["start"]
        for a, b in rows:
            if a > cursor:
                break
            cursor = max(cursor, b)
            if cursor >= span["end"]:
                composite = revision["metadata"].get("assembly_policy") == "composite-confirmed"
                issue = wb._edition_conflict(db, span, revision["edition_id"], composite)
                if issue and not composite:
                    raise DomainError("edition_conflict", issue["message"], 409)
                if issue and issue not in revision["issues"]:
                    revision["issues"].append(issue)
                return
        raise DomainError("source_assignment", "所选原文须完整归属到当前图书及版本", 409)

    ids = revision["metadata"].get("source_ids", [])
    revision["metadata"]["source_ids"] = sorted(set(ids) | {span["source_id"]})
    for issue in selected["source"]["issues"]:
        marked = {"severity": "warning", **issue, "source_id": span["source_id"]}
        if marked not in revision["issues"]:
            revision["issues"].append(marked)
    return block, check


def apply_structure(wb, branch_id, expected_revision_id, operation, *, actor="user", request_id=None,
                    proposal_id=None, evidence=None):
    branch = wb.project.row("branches", branch_id)
    if branch["head_revision_id"] != expected_revision_id:
        raise DomainError("revision_conflict", "整理稿已变化，请刷新后重做结构编辑", 409)
    if not isinstance(operation, dict) or not isinstance(operation.get("type"), str):
        raise DomainError("structure_operation", "需要明确的结构操作")
    action = operation["type"]
    allowed = _FIELDS.get(action)
    if allowed is None or set(operation) - {"type"} - allowed or (allowed - {"separator"}) - set(operation):
        raise DomainError("structure_operation", "结构操作类型或字段无效")
    revision = wb.revision(expected_revision_id)
    blocks = list(revision["blocks"])
    indexes = {b["id"]: i for i, b in enumerate(blocks)}

    def index(key):
        value = operation[key]
        if key == "before_block_id" and value is None:
            return len(blocks)
        if not isinstance(value, str) or value not in indexes:
            raise DomainError("structure_anchor", "段落锚点不属于当前整理稿", 409)
        return indexes[value]

    before = index("before_block_id") if "before_block_id" in operation else None
    i = index("block_id") if "block_id" in operation else None
    record = {**operation, "id": uid(), "proposal_id": proposal_id, "evidence": evidence or []}
    check = None
    if action == "join_blocks":
        if index("next_block_id") != i + 1:
            raise DomainError("structure_adjacent", "请按顺序选择相邻的两段正文", 409)
        block = _join(expected_revision_id, blocks[i], blocks[i+1], record, actor)
        blocks[i:i+2] = [block]
        record["output_block"] = block["id"]
    elif action == "split_block":
        result = _split(expected_revision_id, blocks[i], operation["offset"])
        blocks[i:i+1] = result
        record["output_blocks"] = [b["id"] for b in result]
    elif action == "move_block":
        if before in (i, i + 1):
            raise DomainError("structure_unchanged", "段落已经在此位置")
        block = blocks.pop(i)
        blocks.insert(before - (i < before), block)
    elif action == "remove_block":
        removed = blocks.pop(i)
        record.update(number=i + 1, excerpt=removed["text"][:40])
    else:
        if action == "insert_source":
            block, check = _insert_source(wb, revision, operation["source"])
            record["source"] = block["source_span"]
        else:
            text = operation["text"]
            if not isinstance(text, str) or not text:
                raise DomainError("insert_text", "请填写要插入的段落文字")
            try:
                text.encode("utf-8")
            except UnicodeError as exc:
                raise DomainError("insert_text", "段落包含无效字符") from exc
            block = _paragraph(text, [_authored(record, actor, 0, len(text))])
        record["output_block"] = block["id"]
        blocks.insert(before, block)
    return wb._commit_edits(branch, revision, blocks, [record], actor, request_id, proposal_id, precondition=check)


def validate_authored(operation, change, ancestry, block, edge, output):
    """Authenticate a whole new paragraph or the explicit space between two copies."""
    original = ancestry.get(operation["input_revision"])
    created = ancestry.get(operation["output_revision"])
    if (original is None or created is None or created["parent_id"] != original["id"]
            or change.get("output_block") != block["id"] or operation["actor"] != edge.get("actor")):
        raise DomainError("provenance", "新增文字的操作与修订不一致")
    if change.get("type") == "insert_block":
        if edge["output_start"] == 0 and block["text"] == output == change.get("text"):
            return
    elif change.get("type") == "join_blocks":
        pair = [b for b in original["blocks"] if b["id"] in (change.get("block_id"), change.get("next_block_id"))]
        if len(pair) == 2 and pair[0]["id"] == change["block_id"]:
            left, _, text = join_parts(pair[0]["text"], pair[1]["text"], change.get("separator", ""))
            if edge["output_start"] == len(left) and text == block["text"] and output == change.get("separator") == " ":
                return
    raise DomainError("provenance", "新增文字不能从已确认的操作重建")
