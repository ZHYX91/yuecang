"""Project frozen proposal positions through the recorded edits on one ancestry path."""
from collections import defaultdict
from dataclasses import dataclass
from itertools import groupby
import json

from yuecang.storage.project import DomainError


def conflict():
    return DomainError("revision_conflict", "整理稿中这处原文或段落关系已变化，请重新审阅", 409)


class RevisionStep:
    def __init__(self, changes):
        self.edits = defaultdict(list)
        self.outputs = {}
        self.moved = set()
        self.before = set()
        self.unknown = False
        for op in changes:
            kind = op.get("type")
            if kind in ("replace", "delete", "replace_match"):
                source = op["input_block"]
                self.edits[source].append((op["start"], op["end"], len(op["text"])))
                self.outputs[source] = op["output_block"]
            elif kind in ("join_blocks", "split_block", "remove_block", "restore_block"):
                source = op.get("input_block") or op["block_id"]
                self.outputs[source] = op.get("output_block")
                if kind == "join_blocks":
                    self.outputs[op["next_block_id"]] = op["output_block"]
            elif kind in ("move_block", "insert_block", "insert_source", "reinsert_block"):
                if kind == "move_block":
                    self.moved.add(op["block_id"])
                if op.get("before_block_id"):
                    self.before.add(op["before_block_id"])
            elif kind not in ("metadata", "assemble", "create_original"):
                self.unknown = True
        # replace_match coordinates share one frozen input. Descending edits
        # preserve the coordinate system for the remaining changes in this block.
        for spans in self.edits.values():
            spans.sort(reverse=True)
        self.touched = self.outputs.keys() | self.moved | self.before


@dataclass
class Position:
    block_id: str | None
    next_id: str | None
    start: int | None
    end: int | None
    changed_at: int = -1

    @classmethod
    def from_op(cls, op):
        return cls(op["block_id"], op.get("next_block_id"), op.get("start"), op.get("end"))

    def advance(self, step, depth):
        if step.unknown:
            self.changed_at = depth
        if self.next_id and (self.next_id in step.before or self.next_id in step.outputs or
                             self.block_id in step.moved or self.next_id in step.moved):
            self.changed_at = depth
        if self.block_id not in step.outputs:
            return
        old = self.block_id
        self.block_id = step.outputs[old]
        if self.start is None or old not in step.edits:
            self.changed_at = depth
            self.start = self.end = None
            return
        for a, b, size in step.edits[old]:
            delta = size - (b - a)
            # An insertion exactly at either boundary has ambiguous affinity.
            boundary = ((a == b and self.start <= a <= self.end) or
                        (self.start == self.end and a <= self.start <= b))
            if not boundary and b <= self.start:
                self.start += delta
                self.end += delta
            elif boundary or a < self.end:
                self.changed_at = depth
                self.start = min(self.start, a)
                self.end = max(a + size, self.end + delta)


class ProposalHistory:
    def __init__(self, db, head, oldest=None):
        # One journal traversal per page, even if its suggestions are from
        # different revisions. Never read or deserialize ancestor manuscripts.
        rows = db.execute("""
            WITH RECURSIVE path(id,parent,depth) AS (
                SELECT id,parent_id,0 FROM revisions WHERE id=?
                UNION ALL SELECT r.id,r.parent_id,p.depth+1 FROM revisions r JOIN path p
                ON p.parent=r.id WHERE p.id IS NOT ?)
            SELECT p.id,o.payload FROM path p LEFT JOIN operations o
            ON o.output_revision=p.id AND p.parent IS NOT NULL AND p.id IS NOT ?
            ORDER BY p.depth DESC,o.rowid""", (head, oldest, oldest))
        self.depths = {}
        self.steps = []
        for revision, entries in groupby(rows, lambda r: r["id"]):
            self.depths[revision] = len(self.steps)
            records = (json.loads(r["payload"]) if r["payload"] else {} for r in entries)
            self.steps.append(RevisionStep(records))

    def candidate_blocks(self, visible):
        candidates = set(visible)
        for step in reversed(self.steps):
            candidates.update(old for old, new in step.outputs.items() if new in candidates)
        return candidates

    def locate(self, base, op):
        position = Position.from_op(op)
        for depth in range(self.depths[base] + 1, len(self.steps)):
            position.advance(self.steps[depth], depth)
        return position

    def operations(self, base, operations):
        if base not in self.depths:
            raise conflict()
        projected = []
        for frozen in operations:
            current = self.locate(base, frozen)
            if current.changed_at >= 0:
                raise conflict()
            op = {**frozen, "block_id": current.block_id}
            if current.start is not None:
                op.update(start=current.start, end=current.end)
            projected.append(op)
        return projected


def writing_suggestions(wb, branch_id, revision_id, blocks, offset=0, limit=40):
    visible = set(blocks)
    if not visible or "" in visible or len(blocks) > 100 or any(len(k) > 128 for k in visible):
        raise DomainError("suggestion_blocks", "请选择当前页的正文块")
    if not 0 <= offset < 2**63 or not 1 <= limit <= 100:
        raise DomainError("suggestion_page", "建议分页参数有误")
    items, total = [], 0
    with wb.project.connect() as db:
        db.execute("BEGIN")
        if wb.project.row("branches", branch_id, db)["head_revision_id"] != revision_id:
            raise conflict()
        # On an unchanged manuscript, a page query needs no journal traversal.
        # Otherwise consider only frozen IDs which could lead to visible blocks.
        # Find the oldest relevant ancestor by lineage, not wall-clock time.
        # Later requests should never pay to read years of unrelated edit text.
        oldest = db.execute("""
            WITH RECURSIVE path(id,parent,depth) AS (
                SELECT id,parent_id,0 FROM revisions WHERE id=? AND EXISTS (
                    SELECT 1 FROM proposals WHERE state='pending' AND branch_id=? AND revision_id!=?)
                UNION ALL SELECT r.id,r.parent_id,p.depth+1 FROM revisions r JOIN path p ON r.id=p.parent)
            SELECT id FROM path WHERE depth>0 AND EXISTS (
                SELECT 1 FROM proposals WHERE state='pending' AND revision_id=path.id AND branch_id=?)
            ORDER BY depth DESC LIMIT 1""", (revision_id, branch_id, revision_id, branch_id)).fetchone()
        history = ProposalHistory(db, revision_id, oldest[0]) if oldest else None
        candidates = history.candidate_blocks(visible) if history else visible
        rows = db.execute("""SELECT p.id,p.operations,p.request_id,p.revision_id,p.reason,p.risk,q.payload_sha
            FROM proposals p JOIN review_requests q ON q.id=p.request_id
            WHERE p.state='pending' AND p.branch_id=?
            AND json_extract(p.operations, '$[0].block_id') IN (SELECT value FROM json_each(?))
            AND json_extract(p.operations, '$[0].start') IS NOT NULL
            AND COALESCE(json_extract(p.operations, '$[0].review_mode'), 'polish')='polish'
            ORDER BY p.created,p.id""", (branch_id, json.dumps(sorted(candidates))))
        modes = {}
        for row in rows:
            op = json.loads(row["operations"])[0]
            base = row["revision_id"]
            if base == revision_id:
                current = Position.from_op(op)
            else:
                if not history or base not in history.depths:
                    continue
                current = history.locate(base, op)
            if current.block_id not in visible:
                continue
            if "review_mode" not in op:
                sha = row["payload_sha"]
                if sha not in modes:
                    modes[sha] = wb.project.read_json(sha).get("mode", "proofread")
                if modes[sha] != "polish":
                    continue
            if offset <= total < offset + limit:
                items.append({"id": row["id"], "request_id": row["request_id"], "revision_id": base,
                              "block_id": current.block_id, "start": current.start, "end": current.end,
                              "old_text": op["old_text"], "new_text": op["text"], "reason": row["reason"],
                              "risk": row["risk"], "stale": current.changed_at >= 0})
            total += 1
    return {"items": items, "total": total, "offset": offset,
            "next_offset": offset + limit if total > offset + limit else None}
