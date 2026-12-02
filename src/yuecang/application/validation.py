"""Validate a frozen manuscript using one database snapshot and a single pass over its history."""
import json
from collections import defaultdict
from itertools import batched
from dataclasses import dataclass

from yuecang.core.hashing import sha256_text
from yuecang.storage.project import DomainError

from .find_replace import validate_match_batches
from .review_scope import basis_excerpt
from .source_spans import selection_ids, selection_range
from .structure import has_manuscript_content, validate_authored


@dataclass
class Edge:
    block: dict
    record: dict

    @property
    def output(self):
        return self.block["text"][self.record["output_start"]:self.record["output_end"]]


def _edges(blocks):
    ids = set()
    for block in blocks:
        block_id = block.get("id")
        if not isinstance(block_id, str) or not block_id or block_id in ids:
            raise DomainError("provenance", "整理稿块标识缺失或重复")
        ids.add(block_id)
        if not isinstance(block.get("text"), str) or not isinstance(block.get("provenance"), list):
            raise DomainError("provenance", "整理稿正文或来源结构非法")
        for record in block["provenance"]:
            if not isinstance(record, dict) or any(type(record.get(k)) is not int for k in ("output_start", "output_end")):
                raise DomainError("provenance", "来源区间必须使用Unicode码点整数")
        cursor = 0
        for record in sorted(block["provenance"], key=lambda r: (r["output_start"], r["output_end"])):
            start, end = record["output_start"], record["output_end"]
            if start != cursor or not start <= end <= len(block["text"]):
                raise DomainError("provenance", "整理稿存在缺失或重叠的来源区间")
            cursor = end
            edge = Edge(block, record)
            if record.get("text_sha256") and record["text_sha256"] != sha256_text(edge.output):
                raise DomainError("source_drift", "来源片段哈希不匹配")
            if sum(bool(record.get(k)) for k in ("source", "revision_id", "operation_id")) != 1:
                raise DomainError("provenance", "每个来源区间必须且只能有一个证据对象")
            yield edge
        if cursor != len(block["text"]):
            raise DomainError("provenance", "整理稿来源没有覆盖全文")


def _ancestry(db, revision):
    history = {revision["id"]: revision}
    parent_id = revision.get("parent_id")
    while parent_id:
        if parent_id in history:
            raise DomainError("provenance", "整理稿父修订关系存在循环")
        parent = db.execute("SELECT id, parent_id, book_id, document_sha FROM revisions WHERE id=?", (parent_id,)).fetchone()
        if parent is None:
            raise DomainError("not_found", "父修订不存在", 404)
        if parent["book_id"] != revision["book_id"]:
            raise DomainError("provenance", "父修订属于另一图书")
        history[parent_id] = dict(parent)
        parent_id = parent["parent_id"]
    return history


def _check_source(project, db, source_id, edges):
    row = db.execute("SELECT blocks_sha FROM sources WHERE id=?", (source_id,)).fetchone()
    if row is None:
        raise DomainError("not_found", "来源不存在", 404)
    source = project.read_json(row[0]) if row[0] else []
    blocks = {block["id"]: block for block in source}
    for edge in edges:
        span = edge.record["source"]
        block = blocks.get(span["block_id"])
        start, end = selection_range(span, block)
        if block["text"][start:end] != edge.output:
            raise DomainError("source_drift", "复制内容与来源不一致")


def _operation_inputs(db, history, edges_by_id):
    """Group edits by the input document that will authenticate them."""
    inputs = defaultdict(list)
    for batch in batched(edges_by_id, 500):
        params = ",".join("?" for _ in batch)
        rows = db.execute(f"SELECT * FROM operations WHERE id IN ({params})", batch).fetchall()
        if len(rows) != len(batch):
            raise DomainError("provenance", "编辑操作记录缺失")
        for row in rows:
            change = json.loads(row["payload"])
            created = history.get(row["output_revision"])
            for edge in edges_by_id[row["id"]]:
                authored = edge.record["kind"] == "authored"
                if (created is None or row["input_revision"] not in history or created["parent_id"] != row["input_revision"]
                        or change.get("id") != row["id"] or change.get("output_block") != edge.block["id"]
                        or edge.record.get("actor") != row["actor"]):
                    raise DomainError("provenance", "新增文字的操作与修订不一致" if authored else "编辑来源与操作记录不一致")
                if not authored and (change.get("text") != edge.output
                        or change.get("output_start", change.get("start")) != edge.record["output_start"]
                        or change.get("evidence", []) != edge.record.get("evidence", [])
                        or change.get("manuscript_basis") != edge.record.get("manuscript_basis")):
                    raise DomainError("provenance", "编辑来源与操作记录不一致")
                inputs[row["input_revision"]].append((edge, change))
    return inputs


def _check_copy(edge, texts):
    record = edge.record
    original = texts.get(record.get("block_id"))
    a, b = record.get("start"), record.get("end")
    if (original is None or type(a) is not int or type(b) is not int
            or not 0 <= a <= b <= len(original) or original[a:b] != edge.output):
        raise DomainError("source_drift", "父修订引用不一致")


def _check_edit(edge, change, texts, positions):
    if edge.record["kind"] == "authored":
        validate_authored(change, texts, positions, edge.block, edge.record, edge.output)
        return
    if change.get("type") == "replace_match":
        # These operations, including deletions without an edge, are always
        # replayed together against their persisted input and output below.
        return
    previous = texts.get(change.get("input_block"))
    a, b = change.get("start"), change.get("end")
    if previous is None or type(a) is not int or type(b) is not int or not 0 <= a <= b <= len(previous):
        raise DomainError("provenance", "编辑操作的原文范围不存在")
    if (previous[a:b] != change.get("old_text") or sha256_text(previous[a:b]) != change.get("expected_sha256")
            or previous[:a] + change["text"] + previous[b:] != edge.block["text"]):
        raise DomainError("source_drift", "编辑内容不能由记录中的原文和替换重建")


def _replacement_batches(db, revision):
    batches = defaultdict(list)
    rows = db.execute("""SELECT id,actor,input_revision,payload FROM operations
        WHERE output_revision=? AND json_extract(payload,'$.type')='replace_match'""", (revision["id"],))
    for row in rows:
        change = json.loads(row["payload"])
        if (row["actor"] != "user" or row["input_revision"] is None or row["input_revision"] != revision["parent_id"]
                or change.get("id") != row["id"]):
            raise DomainError("provenance", "查找替换来源与修订关系不一致")
        batches[(change["input_block"], change["output_block"])].append(change)
    return batches


def _block_texts(project, revision, needed):
    # Full JSON snapshots are the authoritative format. Even an ancestor whose
    # text has no surviving reference must still pass its on-disk hash check.
    if "blocks" in revision:
        blocks = revision["blocks"]
    elif needed:
        blocks = project.read_json(revision["document_sha"])
    else:
        sha = revision["document_sha"]
        if project.hash_file(project.object_path(sha)) != sha:
            raise DomainError("corrupt_object", "内容对象哈希不匹配")
        return {}, {}
    texts, positions = {}, {}
    for number, block in enumerate(blocks):
        if block["id"] in needed:
            texts[block["id"]] = block["text"]
            positions[block["id"]] = number
    return texts, positions


def _check_history(project, db, history, copies, edits, manuscript_refs):
    child_batches, child_outputs = {}, {}
    for revision in history.values():
        revision_id = revision["id"]
        batches = _replacement_batches(db, revision)
        needed = {block_id for block_id, _ in child_batches} | {block_id for _, block_id in batches}
        for edge in copies[revision_id]:
            needed.add(edge.record.get("block_id"))
        for _, change in edits[revision_id]:
            needed.update(change.get(key) for key in ("input_block", "block_id", "next_block_id") if change.get(key))
        needed.update(ref["block_id"] for ref in manuscript_refs[revision_id])
        texts, positions = _block_texts(project, revision, needed)
        for ref in manuscript_refs[revision_id]:
            basis_excerpt(ref, texts.get(ref["block_id"]))
        for edge in copies[revision_id]:
            _check_copy(edge, texts)
        for edge, change in edits[revision_id]:
            _check_edit(edge, change, texts, positions)
        validate_match_batches(child_batches, texts, child_outputs)
        # Carry only this batch's resulting texts to the next (parent) pass.
        child_batches = batches
        child_outputs = {block_id: texts[block_id] for _, block_id in batches if block_id in texts}


def validate_revision(project, revision):
    copies, sources, operations = defaultdict(list), defaultdict(list), defaultdict(list)
    manuscript_refs = defaultdict(list)
    with project.connect() as db:
        db.execute("BEGIN")
        history = _ancestry(db, revision)
        for edge in _edges(revision["blocks"]):
            record = edge.record
            if "manuscript_basis" in record:
                ref = record["manuscript_basis"]
                if (record.get("kind") != "edit" or not isinstance(ref, dict)
                        or not isinstance(ref.get("revision_id"), str) or ref["revision_id"] not in history
                        or ref["revision_id"] == revision["id"] or not isinstance(ref.get("block_id"), str)):
                    raise DomainError("provenance", "送审原句必须引用本书的祖先修订")
                manuscript_refs[ref["revision_id"]].append(ref)
            if record.get("source"):
                if record.get("kind") != "copy":
                    raise DomainError("provenance", "来源复制类型非法")
                source_id, _ = selection_ids(record["source"])
                sources[source_id].append(edge)
            elif record.get("revision_id"):
                origin = record["revision_id"]
                if record.get("kind") != "copy" or origin == revision["id"] or origin not in history:
                    raise DomainError("provenance", "复制片段必须引用本书的祖先修订")
                copies[origin].append(edge)
            elif record.get("kind") in {"edit", "authored"}:
                operations[record["operation_id"]].append(edge)
            else:
                raise DomainError("provenance", "未知来源类型")
        if not has_manuscript_content(revision["blocks"]):
            raise DomainError("empty_revision", "整理稿没有内容，请添加正文或资源后再定版和导出")
        edits = _operation_inputs(db, history, operations)
        for source_id, edges in sources.items():
            _check_source(project, db, source_id, edges)
        _check_history(project, db, history, copies, edits, manuscript_refs)

    resources = {r["sha256"] for block in revision["blocks"] for r in block.get("resources", []) if r.get("sha256")}
    for sha in resources:
        if project.hash_file(project.object_path(sha)) != sha:
            raise DomainError("resource_hash", "资源哈希不一致")
