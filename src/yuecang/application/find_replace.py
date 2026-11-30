"""Apply checked exact text spans in one optimistic revision, retaining unchanged source ranges."""
from collections import defaultdict
from copy import deepcopy

from yuecang.storage.project import DomainError, digest, uid


def replace_matches(wb, branch_id, expected_revision_id, query=None, replacement=None, matches=None):
    # Older clients send one literal query and a start offset for each hit.
    individual = replacement is None and query is None
    if (not individual and not isinstance(replacement, str)
            or query is not None and (not isinstance(query, str) or not query)):
        raise DomainError("replace_text", "查找和替换内容须为文字，查找内容不能为空")
    if not isinstance(matches, list) or not 0 < len(matches) <= 2000:
        raise DomainError("replace_matches", "每次可替换 1–2000 个已勾选位置")
    branch = wb.project.row("branches", branch_id)
    if branch["head_revision_id"] != expected_revision_id:
        raise DomainError("revision_conflict", "整理稿已变化，请重新查找", 409)
    revision = wb.revision(expected_revision_id)
    checked, groups = [], defaultdict(list)
    blocks = deepcopy(revision["blocks"])
    by_id = {block["id"]: block for block in blocks}
    required = {"block_id", "start"} if query is not None else {"block_id", "start", "end", "old_text"}
    if individual:
        required.add("replacement")
    total_written = 0
    for match in matches:
        if not isinstance(match, dict) or set(match) != required or not isinstance(match["block_id"], str):
            raise DomainError("replace_matches", "匹配位置格式错误")
        block, start = by_id.get(match["block_id"]), match["start"]
        old = query if query is not None else match["old_text"]
        if not block or type(start) is not int or start < 0 or not isinstance(old, str) or not old:
            raise DomainError("replace_matches", "所选位置与查找原文不一致")
        end = start + len(old)
        if ((query is None and (type(match["end"]) is not int or match["end"] != end))
                or not block["text"].startswith(old, start)):
            raise DomainError("replace_matches", "所选位置与查找原文不一致")
        new = match["replacement"] if individual else replacement
        if not isinstance(new, str):
            raise DomainError("replace_text", "各处替换结果必须为文字")
        total_written += len(new)
        if total_written > 4_000_000:
            raise DomainError("replace_text", "单次写入的替换文字超过四百万字符，请分批操作")
        if old == new:
            raise DomainError("replace_text", "勾选位置的原文与替换结果相同")
        groups[block["id"]].append((start, end, old, new))
    for previous_id, positions in groups.items():
        block = by_id[previous_id]
        original = block["text"]
        output_id = uid()
        source_cursor = output_cursor = 0
        pieces, edges = [], []
        for start, end, old, replacement in sorted(positions):
            if start < source_cursor:
                raise DomainError("replace_matches", "所选范围重复或重叠")
            if start > source_cursor:
                pieces.append(original[source_cursor:start])
                edges.append({"kind": "copy", "revision_id": expected_revision_id, "block_id": previous_id,
                              "start": source_cursor, "end": start, "output_start": output_cursor,
                              "output_end": output_cursor + start - source_cursor})
                output_cursor += start - source_cursor
            op_id = uid()
            checked.append({"id": op_id, "type": "replace_match", "input_block": previous_id, "output_block": output_id,
                            "start": start, "end": end, "output_start": output_cursor,
                            "old_text": old, "text": replacement, "expected_sha256": digest(old.encode()), "evidence": []})
            if replacement:
                pieces.append(replacement)
                edges.append({"kind": "edit", "operation_id": op_id, "actor": "user", "output_start": output_cursor,
                              "output_end": output_cursor + len(replacement), "evidence": []})
                output_cursor += len(replacement)
            source_cursor = end
        if source_cursor < len(original):
            pieces.append(original[source_cursor:])
            edges.append({"kind": "copy", "revision_id": expected_revision_id, "block_id": previous_id,
                          "start": source_cursor, "end": len(original), "output_start": output_cursor,
                          "output_end": output_cursor + len(original) - source_cursor})
        block.update(id=output_id, text="".join(pieces), provenance=edges)
        block.pop("source_span", None)
        if block["type"] in {"table", "formula", "figure", "unknown"} or block.get("resources"):
            block.setdefault("attributes", {})["structure_stale"] = True
            for item in block.get("resources", []):
                item["role"] = "pre_edit_source"
    return wb._commit_edits(branch, revision, blocks, checked, "user", None, None)


def validate_match_batches(ancestry):
    """Rebuild each multi-hit block once, including pure deletions with no new text edge."""
    verified = set()
    for revision in ancestry.values():
        batches = defaultdict(list)
        for row in revision.get("changes", []):
            operation = row["payload"]
            if operation.get("type") == "replace_match":
                if row["actor"] != "user" or row["output_revision"] != revision["id"] or row["input_revision"] != revision["parent_id"]:
                    raise DomainError("provenance", "查找替换来源与修订关系不一致")
                batches[(operation["input_block"], operation["output_block"])].append(operation)
        if not batches:
            continue
        original = {b["id"]: b["text"] for b in ancestry[revision["parent_id"]]["blocks"]}
        updated = {b["id"]: b["text"] for b in revision["blocks"]}
        for (old_id, new_id), operations in batches.items():
            if old_id not in original or new_id not in updated:
                raise DomainError("provenance", "查找替换的内容块不存在")
            body = original[old_id]
            cursor = delta = 0
            pieces = []
            for op in sorted(operations, key=lambda op: op["start"]):
                a, b = op["start"], op["end"]
                if (type(a) is not int or type(b) is not int or not cursor <= a < b <= len(body)
                        or body[a:b] != op["old_text"] or digest(body[a:b].encode()) != op["expected_sha256"]
                        or op["output_start"] != a+delta):
                    raise DomainError("source_drift", "查找替换范围或原文已变化")
                pieces.extend((body[cursor:a], op["text"]))
                delta += len(op["text"])-(b-a)
                cursor = b
                verified.add(op["id"])
            pieces.append(body[cursor:])
            if "".join(pieces) != updated[new_id]:
                raise DomainError("source_drift", "无法从勾选的替换记录重建正文")
    return verified
