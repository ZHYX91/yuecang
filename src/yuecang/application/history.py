"""Branch bookmarks and single-block restoration from immutable ancestors."""
import time

from yuecang.core.text_diff import compare_texts
from yuecang.storage.project import DomainError, uid


_BRANCH_HISTORY = """WITH RECURSIVE
    moves AS MATERIALIZED (
        SELECT id, created, json_extract(payload,'$.revision_id') AS revision_id,
               json_extract(payload,'$.previous_revision_id') AS previous_id
        FROM events WHERE kind='branch.selected' AND object_id=:branch_id
    ),
    current_path(id) AS (
        SELECT :head WHERE :head IS NOT NULL
        UNION SELECT r.parent_id FROM revisions r JOIN current_path p ON r.id=p.id
              WHERE r.parent_id IS NOT NULL
    ),
    history(id) AS (
        SELECT id FROM current_path
        UNION SELECT previous_id FROM moves WHERE previous_id IS NOT NULL
        UNION SELECT r.parent_id FROM revisions r JOIN history h ON r.id=h.id
              WHERE r.parent_id IS NOT NULL
    )
"""


def select_revision(wb, branch_id, expected_revision_id, revision_id):
    if not isinstance(revision_id, str) or not revision_id:
        raise DomainError("revision_history", "请提供有效的历史修订标识")
    with wb.project.transaction() as db:
        branch = wb.project.row("branches", branch_id, db)
        if branch["head_revision_id"] != expected_revision_id:
            raise DomainError("revision_conflict", "分支已变化", 409)
        revision = wb.project.row("revisions", revision_id, db)
        if branch["book_id"] != revision["book_id"]:
            raise DomainError("revision_book", "不能选择另一图书的修订")
        if revision_id != expected_revision_id:
            binding = {"branch_id": branch_id, "head": expected_revision_id, "target": revision_id}
            allowed = db.execute(_BRANCH_HISTORY + "SELECT 1 FROM history WHERE id=:target", binding).fetchone()
            if not allowed:
                raise DomainError("revision_history", "所选修订不在本分支的时间线中", 409)
            db.execute("UPDATE branches SET head_revision_id=?,version=version+1 WHERE id=?", (revision_id, branch_id))
            wb.project.event(db, "branch.selected", branch_id, {
                "revision_id": revision_id, "previous_revision_id": expected_revision_id,
            })
    return {"revision_id": revision_id, "branch_id": branch_id}


def revision_timeline(wb, branch_id, offset=0, limit=20):
    if not 0 <= offset < 2**63 or not 1 <= limit <= 100:
        raise DomainError("pagination", "修订时间线分页参数无效")
    with wb.project.connect() as db:
        db.execute("BEGIN")
        branch = wb.project.row("branches", branch_id, db)
        rows = db.execute(_BRANCH_HISTORY + """,
            entries AS MATERIALIZED (
                SELECT 'revision' AS category, r.id, r.id AS revision_id, r.created, NULL AS name
                FROM history h JOIN revisions r ON r.id=h.id
                UNION ALL
                SELECT 'checkpoint', id, revision_id, created, name
                FROM revision_checkpoints WHERE branch_id=:branch_id
                UNION ALL
                SELECT 'restore', CAST(id AS TEXT), revision_id, created, NULL
                FROM moves WHERE revision_id IS NOT NULL
            ),
            page AS MATERIALIZED (
                SELECT * FROM entries ORDER BY created DESC, category, id LIMIT :limit OFFSET :offset
            )
            SELECT tally.total, p.*, r.parent_id, r.status,
                   EXISTS(SELECT 1 FROM current_path WHERE id=r.id) AS on_current_path,
                   o.actor, json_extract(o.payload,'$.type') AS operation
            FROM (SELECT count(*) AS total FROM entries) tally
            LEFT JOIN page p ON 1
            LEFT JOIN revisions r ON r.id=p.revision_id
            LEFT JOIN operations o ON o.id=(
                SELECT id FROM operations WHERE output_revision=p.revision_id ORDER BY rowid LIMIT 1
            )
            ORDER BY p.created DESC, p.category, p.id
        """, {"branch_id": branch_id, "head": branch["head_revision_id"], "limit": limit, "offset": offset}).fetchall()
    total = rows[0]["total"]
    items = []
    for row in rows:
        if row["id"] is not None:
            item = dict(row)
            del item["total"]
            item["on_current_path"] = bool(item["on_current_path"])
            items.append(item)
    return {"items": items, "total": total}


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
    try:
        name.encode("utf-8")
    except UnicodeError as exc:
        raise DomainError("checkpoint_name", "检查点名称包含无效字符") from exc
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


def _original_ids(wb, current_id, block_ids, ancestor_revision_id):
    # Walk the revision path once for the selected identities.
    tracked = {bid: bid for bid in block_ids}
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
                ORDER BY path.depth""", (current_id, ancestor_revision_id, ancestor_revision_id))
        reached = False
        for revision_id, input_id, output_id in rows:
            if revision_id == ancestor_revision_id:
                reached = True
                break
            if output_id in tracked and input_id != output_id:
                descendant = tracked.pop(output_id)
                # A shared predecessor has no unambiguous one-to-one match.
                tracked[input_id] = None if input_id in tracked else descendant
    if not reached:
        raise DomainError("history_ancestor", "所选修订不在当前修订的祖先链上", 409)
    return {descendant: original for original, descendant in tracked.items() if descendant is not None}


def _blocks(wb, revision_id):
    row = wb.project.row("revisions", revision_id)
    return wb.project.read_json(row["document_sha"])


def _block_pair(wb, current_id, current_blocks, block_id, ancestor_revision_id):
    if not isinstance(block_id, str) or not isinstance(ancestor_revision_id, str):
        raise DomainError("history_block", "请提供有效的块和历史修订编号")
    block = next((b for b in current_blocks if b["id"] == block_id), None)
    if not block:
        raise DomainError("history_block", "当前修订中没有这个块", 404)
    origins = _original_ids(wb, current_id, (b["id"] for b in current_blocks), ancestor_revision_id)
    historical_id = origins.get(block_id)
    historical = next((b for b in _blocks(wb, ancestor_revision_id) if b["id"] == historical_id), None)
    if not historical:
        raise DomainError("history_structure", "此块在所选修订中没有一一对应的旧块，可能经过了新增、拆分或合并", 409)
    return block, historical


def _snapshot(block):
    # Source and content remain significant even when the displayed text matches.
    return {key: value for key, value in block.items() if key != "id"}


def changed_blocks(wb, revision_id, ancestor_revision_id, offset=0, limit=20):
    if not 0 <= offset < 2**63 or not 1 <= limit <= 100:
        raise DomainError("pagination", "差异清单分页参数无效")
    current = _blocks(wb, revision_id)
    origins = _original_ids(wb, revision_id, (b["id"] for b in current), ancestor_revision_id)
    historical = _blocks(wb, ancestor_revision_id)
    old = {b["id"]: (number, b) for number, b in enumerate(historical, 1)}
    paired = {bid: origin for bid, origin in origins.items() if origin in old}
    # Compare ranks among matched blocks only. An insertion does not move
    # every later paragraph; a move alters the relative order of matched IDs.
    matched = set(paired.values())
    historical_order = (b["id"] for b in historical if b["id"] in matched)
    old_ranks = {bid: rank for rank, bid in enumerate(historical_order, 1)}
    rank = total = 0
    items = []

    def append(kind, number, block, old_number=None, old_id=None, reordered=False):
        nonlocal total
        if offset <= total < offset + limit:
            items.append({"kind": kind, "number": number, "block_id": block["id"] if number else None,
                          "old_number": old_number, "old_id": old_id, "reordered": reordered,
                          "excerpt": block["text"][:100]})
        total += 1

    for number, block in enumerate(current, 1):
        origin = paired.get(block["id"])
        if origin is None:
            append("current_only", number, block)
            continue
        rank += 1
        old_number, prior = old[origin]
        reordered = old_ranks[origin] != rank
        if block != prior and _snapshot(block) != _snapshot(prior):
            append("changed", number, block, old_number, origin, reordered)
        elif reordered:
            append("reordered", number, block, old_number, origin, True)
    for number, block in enumerate(historical, 1):
        if block["id"] not in matched:
            append("historical_only", None, block, number, block["id"])
    return {"items": items, "total": total}


def compare_block(wb, revision_id, block_id, ancestor_revision_id, *, include_current=False):
    current, historical = _block_pair(wb, revision_id, _blocks(wb, revision_id), block_id, ancestor_revision_id)
    before, after = historical["text"], current["text"]
    coarse = before != after and len(before) + len(after) > 400_000
    if coarse or not before or not after:
        ranges = [] if before == after else [{"left_span": [0, len(before)], "right_span": [0, len(after)]}]
    else:
        ranges = compare_texts(before, after)["opcodes"]
    if len(ranges) > 1000:
        ranges = [{"left_span": [0, len(before)], "right_span": [0, len(after)]}]
        coarse = True
    result = {"coarse": coarse, "historical_block_id": historical["id"], "historical_text": before,
              "changed": _snapshot(current) != _snapshot(historical),
              "differences": [{"before": r["left_span"], "after": r["right_span"]} for r in ranges]}
    if include_current:
        result["current_text"] = after
    return result


def restore_block(wb, branch_id, expected_revision_id, block_id, ancestor_revision_id):
    branch = wb.project.row("branches", branch_id)
    if branch["head_revision_id"] != expected_revision_id:
        raise DomainError("revision_conflict", "分支已变化，请重新对照后恢复", 409)
    revision = wb.revision(expected_revision_id)
    current, historical = _block_pair(wb, revision["id"], revision["blocks"], block_id, ancestor_revision_id)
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


def list_ancestors(wb, revision_id, branch_id, offset=0, limit=30):
    if not 0 <= offset < 2**63 or not 1 <= limit <= 100:
        raise DomainError("pagination", "对照修订分页参数无效")
    with wb.project.connect() as db:
        revision = wb.project.row("revisions", revision_id, db)
        branch = wb.project.row("branches", branch_id, db)
        if revision["book_id"] != branch["book_id"]:
            raise DomainError("revision_book", "修订与分支不属于同一本书")
        rows = db.execute("""
            WITH RECURSIVE ancestors(id, parent_id, created, depth) AS (
                SELECT id, parent_id, created, 1 FROM revisions WHERE id=?
                UNION ALL
                SELECT r.id, r.parent_id, r.created, a.depth+1
                FROM ancestors a JOIN revisions r ON r.id=a.parent_id
            ), page AS MATERIALIZED (
                SELECT id, created, depth FROM ancestors ORDER BY depth LIMIT ? OFFSET ?
            )
            SELECT tally.total, p.id, p.created, p.depth,
                   (SELECT name FROM revision_checkpoints c
                    WHERE c.branch_id=? AND c.revision_id=p.id ORDER BY c.created DESC, c.id LIMIT 1) AS checkpoint
            FROM (SELECT count(*) AS total FROM ancestors) tally LEFT JOIN page p ON 1
            ORDER BY p.depth
        """, (revision["parent_id"], limit, offset, branch_id)).fetchall()
    return {"items": [{key: row[key] for key in ("id", "created", "depth", "checkpoint")}
                      for row in rows if row["id"] is not None], "total": rows[0]["total"]}
