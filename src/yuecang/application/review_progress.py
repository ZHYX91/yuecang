"""Derive chapter progress from frozen targets and the selected branch history."""
import json
from collections import defaultdict
from dataclasses import dataclass, field
from .review_scope import MODES, chapters
from yuecang.storage.project import DomainError

AI_ACTORS = {"ai-approved", "ai-creative", "user-adjusted-ai", "user-adjusted-ai-creative"}


def union(ranges):
    result = []
    for start, end in sorted(ranges):
        if result and start <= result[-1][1]:
            result[-1] = (result[-1][0], max(result[-1][1], end))
        else:
            result.append((start, end))
    return result


@dataclass
class Pending:
    request_id: str
    generation: int
    base: str
    depth: int
    start: int | None
    end: int | None
    changed_at: int = -1

    def after_edit(self, op, depth):
        if self.start is None:
            self.changed_at = depth
            return
        a, b = op["start"], op["end"]
        new_end = a + len(op["text"])
        delta = new_end - b
        at_boundary = (self.start == self.end and a <= self.start <= b) or (a == b and self.start <= a <= self.end)
        if not at_boundary and b <= self.start:
            self.start += delta
            self.end += delta
        elif at_boundary or a < self.end:
            self.changed_at = depth
            self.start = min(self.start, a)
            self.end = max(new_end, self.end + delta)


@dataclass
class BlockProgress:
    coverage: list = field(default_factory=list)
    requests: set = field(default_factory=set)
    proposals: dict = field(default_factory=dict)
    changed: bool = False
    rechecks: dict = field(default_factory=dict)


def edit_coverage(progress, op, approved):
    start, end = op["start"], op["end"]
    size = len(op["text"])
    delta = size - (end-start)
    next_ranges = []
    for a, b in union(progress.coverage):
        if a < start:
            next_ranges.append((a, min(b, start)))
        if b > end:
            next_ranges.append((max(a, end) + delta, b + delta))
        if approved and a <= start <= end <= b:
            next_ranges.append((start, start+size))
    if not approved:
        # A deletion can create a new word at the seam with no new characters.
        if not size:
            next_ranges = [(a, min(start-1, b)) for a, b in next_ranges if a < start-1] + [
                (max(start+1, a), b) for a, b in next_ranges if b > start+1]
        progress.changed |= bool(progress.requests)
    progress.coverage = union(next_ranges)


def apply_history(state, operation, actor, depth):
    kind = operation.get("type")
    if kind in ("replace", "delete"):
        info = state.pop(operation["input_block"], None)
        if info:
            for pending in info.proposals.values():
                pending.after_edit(operation, depth)
            info.rechecks.clear()
            edit_coverage(info, operation, actor in AI_ACTORS)
            state[operation["output_block"]] = info
    elif kind in ("join_blocks", "split_block", "restore_block"):
        inputs = [operation["input_block"] if kind == "restore_block" else operation["block_id"]]
        if kind == "join_blocks":
            inputs.append(operation["next_block_id"])
        histories = [state.pop(i) for i in inputs if i in state]
        for old in histories:
            for pending in old.proposals.values():
                pending.changed_at = depth
                pending.start = pending.end = None
        outputs = operation.get("output_blocks") or [operation["output_block"]]
        for block_id in outputs:
            info = BlockProgress(changed=bool(histories))
            for old in histories:
                info.requests.update(old.requests)
                info.proposals.update(old.proposals)
            state[block_id] = info
    elif kind == "remove_block":
        state.pop(operation["block_id"], None)


def uncovered(ranges, length):
    if not length:
        return [] if ranges else [(0, 0)]
    missing, position = [], 0
    for a, b in union(ranges):
        if a > position:
            missing.append((position, a))
        position = max(position, b)
    if position < length:
        missing.append((position, length))
    return missing


def review_progress(wb, revision_id, branch_id=None, mode=None):
    revision = wb.revision(revision_id)
    branch_id = branch_id or revision["branch_id"]
    if not branch_id or wb.project.row("branches", branch_id)["book_id"] != revision["book_id"]:
        raise DomainError("branch_head", "请选择当前图书的分支")
    if mode is not None and mode not in MODES:
        raise DomainError("ai_mode", "未知审阅方式")
    history = """WITH RECURSIVE history(id,parent_id,depth) AS (
        SELECT id,parent_id,0 FROM revisions WHERE id=? UNION ALL
        SELECT r.id,r.parent_id,h.depth+1 FROM revisions r JOIN history h ON r.id=h.parent_id) """
    by_revision, changes, proposals = defaultdict(list), defaultdict(list), defaultdict(list)
    pending_details = {}
    with wb.project.connect() as db:
        db.execute("BEGIN")
        ids = [row[0] for row in db.execute(history + "SELECT id FROM history ORDER BY depth DESC", (revision_id,))]
        for row in db.execute(history + "SELECT q.* FROM review_requests q JOIN history h ON h.id=q.revision_id WHERE q.branch_id=? ORDER BY q.created,q.id", (revision_id, branch_id)):
            by_revision[row["revision_id"]].append(row)
        for row in db.execute(history + "SELECT o.actor,o.payload,o.output_revision,q.revision_id AS frozen FROM operations o JOIN history h ON h.id=o.output_revision LEFT JOIN review_requests q ON q.id=o.request_id ORDER BY o.created,o.id", (revision_id,)):
            changes[row["output_revision"]].append((json.loads(row["payload"]), row["actor"], row["frozen"]))
        for row in db.execute(history + "SELECT p.id,p.request_id,p.operations,p.reason,p.risk,p.revision_id FROM proposals p JOIN history h ON h.id=p.revision_id WHERE p.branch_id=? AND p.state='pending'", (revision_id, branch_id)):
            proposals[row["request_id"]].append((row["id"], json.loads(row["operations"])[0]))
            pending_details[row["id"]] = {"proposal_id": row["id"], "request_id": row["request_id"],
                                          "revision_id": row["revision_id"], "reason": row["reason"], "risk": row["risk"]}
    state, requests, generation, manual_depth = {}, {}, 0, -1
    last_approved = {}
    for depth, rev in enumerate(ids):
        matched = defaultdict(list)
        for op, actor, frozen in changes[rev]:
            if actor not in AI_ACTORS or not frozen:
                generation += 1
                manual_depth = depth
            else:
                last_approved[frozen] = depth
            if op.get("type") == "replace_match":
                matched[(op["input_block"], op["output_block"])].append(op)
            else:
                apply_history(state, op, actor, depth)
        # Each match uses coordinates in the same immutable input. Apply from
        # right to left so a length change cannot move an unprocessed match.
        for (original_id, result_id), operations in matched.items():
            info = state.pop(original_id, None)
            if info:
                info.rechecks.clear()
                for op in sorted(operations, key=lambda op: op["start"], reverse=True):
                    for pending in info.proposals.values():
                        pending.after_edit(op, depth)
                    edit_coverage(info, op, approved=False)
                state[result_id] = info
        for row in by_revision[rev]:
            payload = wb.project.read_json(row["payload_sha"])
            if mode is not None and payload.get("mode", "proofread") != mode:
                continue
            request = row["id"]
            requests[request] = (row["status"], generation, row["created"])
            for target in payload["blocks"]:
                block = state.setdefault(target["id"], BlockProgress())
                block.requests.add(request)
                if row["status"] == "completed" and not payload.get("boundary_only"):
                    interval = target.get("start", 0), target.get("end", len(target["text"]))
                    block.coverage.append(interval)
                    if block.proposals:
                        block.rechecks.setdefault(depth, []).append(interval)
            for proposal_id, op in proposals[request]:
                entry = Pending(request, generation, rev, depth, op.get("start"), op.get("end"))
                for block_id in (op["block_id"], op.get("next_block_id")):
                    if block_id in state:
                        state[block_id].proposals[proposal_id] = entry
    last_two = sorted(last_approved.items(), key=lambda it: it[1], reverse=True)[:2]

    def stale_since(entry):
        mixed = max((when for base, when in last_two if when > entry.depth and base != entry.base), default=-1)
        return max(entry.changed_at, manual_depth if entry.generation != generation else -1, mixed)

    result = chapters(revision["blocks"])
    lengths = {b["id"]: len(b["text"]) for b in revision["blocks"]}
    for chapter in result:
        remaining, stale, pending, considered, reviewed = [], [], {}, set(), 0
        for block_id in chapter["block_ids"]:
            info = state.get(block_id, BlockProgress())
            length = lengths[block_id]
            missing = uncovered(info.coverage, length)
            for entry in info.proposals.values():
                threshold = stale_since(entry)
                if threshold < 0:
                    continue
                # The frozen proposal cannot be accepted, even when the human
                # changed only another chapter. Recheck its current location once.
                left, right = (0, length) if entry.start is None else (entry.start, entry.end)
                checked = [span for when, spans in info.rechecks.items() if when >= threshold for span in spans]
                if left == right and not any(a <= left <= b for a, b in checked):
                    missing.append((left, right))
                missing.extend((max(left, a), min(right, b)) for a, b in uncovered(checked, length)
                               if max(left, a) < min(right, b))
            missing = union(missing)
            remaining.extend({"block_id": block_id, "start": a, "end": b} for a, b in missing)
            reviewed += not missing
            if missing and (info.changed or any(stale_since(p) >= 0 for p in info.proposals.values())):
                stale.append(block_id)
            considered.update(info.requests)
            pending.update(info.proposals)
        fresh = [p for p in pending if stale_since(pending[p]) < 0]
        obsolete = [p for p in pending if stale_since(pending[p]) >= 0]
        ordered = sorted(considered, key=lambda r: (-requests[r][2], r))
        waiting = [r for r in ordered if requests[r][0] != "completed" and requests[r][1] == generation]
        next_requests = [pending[p].request_id for p in fresh] + waiting + [pending[p].request_id for p in obsolete]
        if any(requests[r][0] in ("needs_attention", "failed") for r in waiting):
            status = "needs_attention"
        elif fresh:
            status = "pending"
        elif waiting:
            status = "waiting"
        elif stale or obsolete:
            status = "stale"
        elif not remaining:
            status = "complete"
        elif considered:
            status = "partial"
        else:
            status = "unreviewed"
        chapter.update(status=status, pending=len(pending), reviewed_blocks=reviewed,
                       completed_requests=sum(requests[r][0] == "completed" for r in considered),
                       total_requests=len(considered), request_ids=ordered,
                       pending_request_id=next(iter(next_requests), None),
                       proposal_requests={p: entry.request_id for p, entry in pending.items()},
                       pending_proposal_ids=fresh, stale_proposal_ids=obsolete, stale_block_ids=stale,
                       remaining_ranges=remaining)
    located = {pid for chapter in result for pid in chapter["proposal_requests"]}
    removed = [row for pid, row in pending_details.items() if row["request_id"] in requests and pid not in located]
    return {"revision_id": revision_id, "branch_id": branch_id, "mode": mode, "chapters": result,
            "removed_pending": removed}
