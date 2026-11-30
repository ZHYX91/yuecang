"""Branch bookmarks and single-block restoration from immutable ancestors."""
import time

from yuecang.core.text_diff import compare_texts
from yuecang.storage.project import DomainError, uid


def list_checkpoints(wb, branch_id, offset=0, limit=30):
    wb.project.row("branches", branch_id)
    if not 0 <= offset < 2**63 or not 1 <= limit <= 100:
        raise DomainError("pagination", "检查点分页参数无效")
    with wb.project.connect() as db:
        db.execute("BEGIN")
        total = db.execute("SELECT count(*) FROM revision_checkpoints WHERE branch_id=?", (branch_id,)).fetchone()[0]
        rows = db.execute("SELECT * FROM revision_checkpoints WHERE branch_id=? ORDER BY created DESC,id LIMIT ? OFFSET ?",
                          (branch_id, limit, offset)).fetchall()
    return {"items": [dict(row) for row in rows], "total": total}


def create_checkpoint(wb, branch_id, expected_revision_id, name):
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120:
        raise DomainError("checkpoint_name", "请输入 1 至 120 字的检查点名称")
    name = name.strip()
    with wb.project.transaction() as db:
        branch = wb.project.row("branches", branch_id, db)
        if branch["head_revision_id"] != expected_revision_id:
            raise DomainError("revision_conflict", "分支已变化，请刷新后再保存检查点", 409)
        row = db.execute("SELECT * FROM revision_checkpoints WHERE branch_id=? AND name=?", (branch_id, name)).fetchone()
        if row:
            if row["revision_id"] == expected_revision_id:
                return dict(row)
            raise DomainError("checkpoint_name", "本分支已有同名检查点，请使用其他名称", 409)
        item = {"id": uid(), "branch_id": branch_id, "revision_id": expected_revision_id, "name": name, "created": time.time()}
        db.execute("INSERT INTO revision_checkpoints(id,branch_id,revision_id,name,created) "
                   "VALUES(:id,:branch_id,:revision_id,:name,:created)", item)
        wb.project.event(db, "checkpoint.created", item["id"], {"revision_id": expected_revision_id})
    return item


def _block_pair(wb, current, block_id, ancestor_revision_id):
    if not isinstance(block_id, str) or not isinstance(ancestor_revision_id, str):
        raise DomainError("history_block", "请提供有效的块和历史修订编号")
    block = next((b for b in current["blocks"] if b["id"] == block_id), None)
    if not block:
        raise DomainError("history_block", "当前修订中没有这个块", 404)
    historical_id = block_id
    # Read only immutable relation/operation identifiers, without loading each
    # intermediate document or relying on the position or wording of a block.
    with wb.project.connect() as db:
        rows = db.execute("""
            WITH RECURSIVE path(id,parent_id,depth) AS (
                SELECT id,parent_id,0 FROM revisions WHERE id=?
                UNION ALL SELECT r.id,r.parent_id,p.depth+1 FROM revisions r JOIN path p
                    ON r.id=p.parent_id WHERE p.id<>?
            ) SELECT path.id, json_extract(o.payload,'$.input_block') AS input_block,
                json_extract(o.payload,'$.output_block') AS output_block FROM path
                LEFT JOIN operations o ON o.output_revision=path.id AND path.id<>?
                    AND json_extract(o.payload,'$.type') IN ('replace','delete','replace_match','restore_block')
                ORDER BY path.depth""", (current["id"], ancestor_revision_id, ancestor_revision_id))
        reached = False
        for revision_id, input_id, output_id in rows:
            if revision_id == ancestor_revision_id:
                reached = True
                break
            if output_id == historical_id:
                historical_id = input_id
    if not reached:
        raise DomainError("history_ancestor", "所选修订不在当前修订的祖先链上", 409)
    old_revision = wb.revision(ancestor_revision_id)
    historical = next((b for b in old_revision["blocks"] if b["id"] == historical_id), None)
    if not historical:
        raise DomainError("history_structure", "此块在所选修订中没有一一对应的旧块，可能经过了新增、拆分或合并", 409)
    return block, historical


def _snapshot(block):
    # Source and content remain significant even when the displayed text matches.
    return {key: value for key, value in block.items() if key != "id"}


def compare_block(wb, revision_id, block_id, ancestor_revision_id):
    current, historical = _block_pair(wb, wb.revision(revision_id), block_id, ancestor_revision_id)
    before, after = historical["text"], current["text"]
    coarse = before != after and len(before) + len(after) > 400_000
    if coarse or not before or not after:
        ranges = [] if before == after else [{"left_span": [0, len(before)], "right_span": [0, len(after)]}]
    else:
        ranges = compare_texts(before, after)["opcodes"]
    if len(ranges) > 1000:
        ranges = [{"left_span": [0, len(before)], "right_span": [0, len(after)]}]
        coarse = True
    return {"coarse": coarse, "historical_block_id": historical["id"], "historical_text": before,
            "changed": _snapshot(current) != _snapshot(historical),
            "differences": [{"before": r["left_span"], "after": r["right_span"]} for r in ranges]}


def restore_block(wb, branch_id, expected_revision_id, block_id, ancestor_revision_id):
    branch = wb.project.row("branches", branch_id)
    if branch["head_revision_id"] != expected_revision_id:
        raise DomainError("revision_conflict", "分支已变化，请重新对照后恢复", 409)
    revision = wb.revision(expected_revision_id)
    current, historical = _block_pair(wb, revision, block_id, ancestor_revision_id)
    if _snapshot(current) == _snapshot(historical):
        return {"unchanged": True, "revision_id": expected_revision_id, "branch_id": branch_id}
    # Reusing the immutable historical block preserves its exact evidence, including
    # original operation IDs for AI edits, and restores embedded resource roles.
    blocks = [historical if b["id"] == block_id else b for b in revision["blocks"]]
    record = {"id": uid(), "type": "restore_block", "input_block": block_id,
              "output_block": historical["id"], "ancestor_revision_id": ancestor_revision_id}
    return wb._commit_edits(branch, revision, blocks, [record], "user", None, None)


# A removal is available only within its own ancestry, until a descendant
# explicitly restores it. Moving the branch head or forking changes that set.
_REMOVED = """WITH RECURSIVE path(id) AS (
    VALUES (?) UNION SELECT r.parent_id FROM revisions r JOIN path ON r.id=path.id WHERE r.parent_id IS NOT NULL
), removed AS (
    SELECT o.id,o.created,o.input_revision AS revision_id,json_extract(o.payload,'$.block_id') AS block_id,
           json_extract(o.payload,'$.number') AS number,json_extract(o.payload,'$.excerpt') AS excerpt
    FROM operations o JOIN path ON path.id=o.output_revision WHERE json_extract(o.payload,'$.type')='remove_block'
    AND o.id NOT IN (SELECT json_extract(s.payload,'$.removal_id') FROM operations s JOIN path p ON p.id=s.output_revision
                     WHERE json_extract(s.payload,'$.type')='reinsert_block' AND json_extract(s.payload,'$.removal_id') IS NOT NULL)
) """


def removed_blocks(wb, revision_id, offset=0, limit=20):
    wb.project.row("revisions", revision_id)
    if not 0 <= offset < 2**63 or not 1 <= limit <= 100:
        raise DomainError("pagination", "删除记录分页参数无效")
    with wb.project.connect() as db:
        total = db.execute(_REMOVED + "SELECT count(*) FROM removed", (revision_id,)).fetchone()[0]
        rows = db.execute(_REMOVED + "SELECT * FROM removed ORDER BY created DESC,id LIMIT ? OFFSET ?",
                          (revision_id, limit, offset)).fetchall()
    return {"items": [dict(row) for row in rows], "total": total}


def _removed_snapshot(wb, revision_id, removal_id):
    if not isinstance(removal_id, str):
        raise DomainError("history_removal", "删除记录编号无效")
    with wb.project.connect() as db:
        removal = db.execute(_REMOVED + "SELECT * FROM removed WHERE id=?", (revision_id, removal_id)).fetchone()
    if not removal:
        raise DomainError("history_removal", "此删除记录不在当前分支历史内，或已经恢复", 409)
    revision = wb.revision(removal["revision_id"])
    block = next((b for b in revision["blocks"] if b["id"] == removal["block_id"]), None)
    if block is None:
        raise DomainError("history_removal", "删除记录与旧修订不一致", 409)
    return block


def removed_block_preview(wb, revision_id, removal_id):
    block = _removed_snapshot(wb, revision_id, removal_id)
    return {"type": block["type"], "text": block["text"]}


def reinsert_block(wb, branch_id, expected_revision_id, removal_id, before_block_id):
    branch = wb.project.row("branches", branch_id)
    if branch["head_revision_id"] != expected_revision_id:
        raise DomainError("revision_conflict", "分支已变化，请重新选择插入位置", 409)
    revision = wb.revision(expected_revision_id)
    block = _removed_snapshot(wb, expected_revision_id, removal_id)
    blocks = revision["blocks"].copy()
    ids = [b["id"] for b in blocks]
    if block["id"] in ids:
        raise DomainError("history_removal", "历史块已在当前稿中", 409)
    if before_block_id is not None and before_block_id not in ids:
        raise DomainError("structure_anchor", "插入位置不在当前修订中", 409)
    position = len(blocks) if before_block_id is None else ids.index(before_block_id)
    blocks.insert(position, block)
    record = {"id": uid(), "type": "reinsert_block", "removal_id": removal_id, "output_block": block["id"],
              "before_block_id": before_block_id}
    return wb._commit_edits(branch, revision, blocks, [record], "user", None, None)
