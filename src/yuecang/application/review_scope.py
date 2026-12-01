"""Frozen editorial scope, chapter navigation and proposal presentation."""
import re
from collections import defaultdict

from yuecang.storage.project import DomainError, digest

MODES = {
    "proofread": "校对文字、标点与识别错误，保持原意。",
    "polish": "按原意润色选定文字，保留事实和作者立场。",
    "condense": "精简重复或冗长表达，保留必要信息。",
    "expand": "按用户指示扩写所选片段。新增内容是创作，不能冒充原书引文；不能杜撰出处。",
    "repair_breaks": "检查错误断行或段落切分，保留诗行、列表及有意分段。可提出文字或结构校订。",
}

STYLE_MODES = {"polish", "condense"}
STYLE_TEXT = {"paragraph", "heading", "list", "footnote"}
# Compare numeric literals in context so replacing a decimal point or removing a
# percent sign cannot silently change a value in a wording-only proposal.
# Capture value and unit separately so their spacing remains a formatting edit.
NUMBERS = re.compile(r"([+−-]?\d+(?:[.,，．:：/-]\d+)*)(?:[ \t]*([%％‰]|(?:mg|[kcm]?g|[cmk]?m|[mµμ]?L|[mk]?Hz)(?![a-zA-Z])))?")


STRUCTURE_PROMPT = """
段落操作放入可选数组 structures，限本请求列出的 joinable 相邻段（join_blocks），或可拆的正文块（split_block）。
合段格式 {"type":"join_blocks","block_id":"左块","next_block_id":"右块","separator":"","reason":"理由","evidence":[...]}，separator 只能为空或一个空格。
分段格式 {"type":"split_block","block_id":"块ID","offset":3,"reason":"理由","evidence":[...]}。offset 是块的原始码点。仅在合法选区内提出，须提供来源证据。"""


def chapters(blocks):
    result = []
    for block in blocks:
        if not result or block["type"] == "heading":
            title = block["text"].strip().splitlines()
            title = title[0][:120] if block["type"] == "heading" and title else "正文"
            result.append({"id": block["id"], "title": title, "block_ids": []})
        result[-1]["block_ids"].append(block["id"])
    return result


def targets(blocks, ranges, chapter_id):
    if ranges is not None and chapter_id is not None:
        raise DomainError("ai_scope", "请选择章节或文字范围中的一种")
    if chapter_id is not None:
        chapter = next((item for item in chapters(blocks) if item["id"] == chapter_id), None)
        if not chapter:
            raise DomainError("ai_scope", "此修订中没有指定章节")
        chosen = set(chapter["block_ids"])
        return [(b, 0, len(b["text"])) for b in blocks if b["id"] in chosen]
    if ranges is None:
        return [(b, 0, len(b["text"])) for b in blocks]
    if not isinstance(ranges, list) or not ranges:
        raise DomainError("ai_scope", "必须至少选择一个正文范围")
    by_id = {b["id"]: b for b in blocks}
    selected = defaultdict(list)
    for item in ranges:
        if not isinstance(item, dict) or set(item) != {"block_id", "start", "end"} or not isinstance(item["block_id"], str):
            raise DomainError("ai_scope", "每个选区须有块 ID、起点和终点")
        b = by_id.get(item["block_id"])
        a, z = item["start"], item["end"]
        if b is None or type(a) is not int or type(z) is not int or not 0 <= a <= z <= len(b["text"]):
            raise DomainError("ai_scope", "文字选区超出当前修订")
        selected[b["id"]].append((a, z))
    result = []
    for b in blocks:
        previous = -1
        for a, z in sorted(selected.get(b["id"], [])):
            if a < previous or a == previous == z:
                raise DomainError("ai_scope", "选区重叠，请合并后重试")
            result.append((b, a, z))
            previous = z
    return result


def manuscript_basis(payload, target, start, end):
    """Derive the evidence from the frozen request, never from a model-supplied locator."""
    if payload.get("evidence_policy") != "manuscript_style" or payload.get("mode") not in STYLE_MODES:
        return None
    if target["type"] not in STYLE_TEXT or not target["text"]:
        return None
    frozen = target["text"]
    offset = target["start"]
    a, b = start - offset, end - offset
    # An insertion has no old_text. Anchor it to saved text inside the same
    # submitted slice rather than recording a hash of an empty string.
    if a == b:
        a, b = max(0, a - 1), min(len(frozen), b + 1)
    return {"revision_id": payload["revision_id"], "block_id": target["id"], "start": a + offset,
            "end": b + offset, "text_sha256": digest(frozen[a:b].encode())}


def changes_number(target, start, end, replacement):
    frozen = target["text"]
    a, b = start - target["start"], end - target["start"]
    left, right = target.get("readonly_before", ""), target.get("readonly_after", "")
    before = left + frozen + right
    after = left + frozen[:a] + replacement + frozen[b:] + right
    return NUMBERS.findall(before) != NUMBERS.findall(after)


def basis_excerpt(basis, original):
    """Verify and resolve a manuscript anchor against its immutable block."""
    a, b = basis.get("start"), basis.get("end")
    if (original is None or type(a) is not int or type(b) is not int or not 0 <= a < b <= len(original)
            or digest(original[a:b].encode()) != basis.get("text_sha256")):
        raise DomainError("source_drift", "送审原句与已记录的依据不一致")
    return original[a:b]


def evidence_items(items, sources, *, allow_empty=False):
    if not isinstance(items, list) or (not items and not allow_empty):
        raise DomainError("ai_evidence", "校订必须提供来源范围证据")
    checked = []
    for item in items:
        if not isinstance(item, dict) or set(item) != {"source_id", "block_id", "start", "end"} or not all(
                isinstance(item[k], str) for k in ("source_id", "block_id")):
            raise DomainError("ai_evidence", "证据格式错误")
        block = sources.get(item["source_id"], {}).get(item["block_id"])
        a, b = item["start"], item["end"]
        span = next((s for s in block["spans"] if type(a) is int and type(b) is int and s["start"] <= a < b <= s["end"]), None) if block else None
        if span is None:
            raise DomainError("ai_evidence", "证据不属于本次提供的来源范围")
        text = span["text"][a-span["start"]:b-span["start"]]
        checked.append({**item, "text_sha256": digest(text.encode())})
    return checked


def check_structure(item, payload, blocks, frozen, sources, occupied):
    if not isinstance(item, dict) or item.get("type") not in ("join_blocks", "split_block"):
        raise DomainError("ai_structure", "未知段落操作")
    kind = item["type"]
    fields = {"next_block_id", "separator"} if kind == "join_blocks" else {"offset"}
    if set(item) != fields | {"type", "block_id", "reason", "evidence"} or not isinstance(item["reason"], str) or not item["reason"].strip():
        raise DomainError("ai_structure", "段落操作格式错误或缺少理由")
    if not isinstance(item["block_id"], str):
        raise DomainError("ai_structure", "段落标识非法")
    target = blocks.get(item["block_id"])
    if not target or not target.get("plain_paragraph"):
        raise DomainError("ai_structure", "此正文不支持段落操作")
    ids = {target["id"]}
    if kind == "join_blocks":
        pair = [target["id"], item["next_block_id"]]
        if pair not in payload.get("joinable", []) or item["separator"] not in ("", " "):
            raise DomainError("ai_structure", "只能连接本片中允许的相邻正文")
        ids.add(item["next_block_id"])
    else:
        offset = item["offset"]
        if payload.get("boundary_only") or type(offset) is not int or not target["start"] <= offset <= target["end"] or not 0 < offset < target["block_length"]:
            raise DomainError("ai_structure", "拆段位置不在本片允许范围内")
        from .structure import split_ranges
        left, right = split_ranges(frozen[target["id"]]["text"], offset)
        if left < target["start"] or right > target["end"]:
            raise DomainError("ai_structure", "拆段不能删除选区以外的换行")
    if occupied & ids:
        raise DomainError("ai_overlap", "段落操作与本次其他修改范围冲突")
    occupied.update(ids)
    operation = {k: item[k] for k in fields | {"type", "block_id"}}
    operation["evidence"] = evidence_items(item["evidence"], sources)
    return operation, item["reason"], "high"
