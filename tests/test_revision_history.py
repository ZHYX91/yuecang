from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from test_workbench import library
from yuecang.api import create_app
from yuecang.application.history import compare_block, create_checkpoint, list_ancestors, list_checkpoints, restore_block
from yuecang.application.merge import fork_revision
from yuecang.storage.project import DomainError


def test_checkpoints_idempotent_persistent_and_branch_scoped(library):
    wb, _, _, draft = library
    branch, base = draft["branch_id"], draft["revision_id"]
    with ThreadPoolExecutor(2) as pool:
        left, right = pool.map(lambda _: create_checkpoint(wb, branch, base, "  初校  "), range(2))
    assert left == right and left["name"] == "初校"
    fork = fork_revision(wb, base, "另稿")
    assert list_checkpoints(wb, fork["id"])["total"] == 0
    head = wb.edit(branch, base, [{"block_id": draft["revision"]["blocks"][0]["id"], "text": "修订"}])["revision_id"]
    with pytest.raises(DomainError, match="分支已变化"):
        create_checkpoint(wb, branch, base, "未保存")
    with pytest.raises(DomainError, match="同名"):
        create_checkpoint(wb, branch, head, "初校")
    with pytest.raises(DomainError, match="名称"):
        create_checkpoint(wb, branch, head, " ")
    create_checkpoint(wb, branch, head, "复校")
    assert list_checkpoints(wb, branch, offset=1, limit=1) == {"total": 2, "items": [left]}
    assert wb.revision(base)["metadata"] == draft["revision"]["metadata"]


def test_restore_after_edits_and_reordering_keeps_exact_evidence_and_neighbors(library):
    wb, _, _, draft = library
    branch, base = draft["branch_id"], draft["revision_id"]
    before = draft["revision"]["blocks"]
    old = before[-1]
    edited = wb.edit(branch, base, [{"block_id": old["id"], "text": "🌱" + old["text"]},
                                    {"block_id": before[0]["id"], "text": "新题名"}])
    edited_block = edited["revision"]["blocks"][-1]
    moved = wb.edit_structure(branch, edited["revision_id"], {"type": "move_block", "block_id": edited_block["id"],
                              "before_block_id": edited["revision"]["blocks"][0]["id"]})
    target = moved["revision"]["blocks"][0]
    diff = compare_block(wb, moved["revision_id"], target["id"], base)
    assert diff["differences"] == [{"before": [0, 0], "after": [0, 1]}]
    assert diff["historical_block_id"] == old["id"]
    restored = restore_block(wb, branch, moved["revision_id"], target["id"], base)
    assert restored["revision"]["blocks"] == [old, *moved["revision"]["blocks"][1:]]
    assert restored["revision"]["parent_id"] == moved["revision_id"]
    assert restored["revision"]["changes"][0]["payload"]["ancestor_revision_id"] == base
    wb.validate_revision(restored["revision"])
    assert restore_block(wb, branch, restored["revision_id"], old["id"], base)["unchanged"]
    with pytest.raises(DomainError, match="分支已变化"):
        restore_block(wb, branch, moved["revision_id"], target["id"], base)
    redo = restore_block(wb, branch, restored["revision_id"], old["id"], moved["revision_id"])
    assert redo["revision"]["blocks"] == moved["revision"]["blocks"]
    wb.validate_revision(redo["revision"])


def test_local_history_never_guesses_from_positions_text_or_sibling_revisions(library):
    wb, _, _, draft = library
    branch, base = draft["branch_id"], draft["revision_id"]
    original = draft["revision"]["blocks"][-1]
    other_branch = fork_revision(wb, base, "另稿")["id"]
    sibling = wb.edit(other_branch, base, [{"block_id": original["id"], "text": "另一分支"}])
    edit = wb.edit_structure(branch, base, {"type": "split_block", "block_id": original["id"], "offset": 2})
    block = edit["revision"]["blocks"][-1]
    for revision_id, message in ((base, "一一对应"), (sibling["revision_id"], "祖先链")):
        with pytest.raises(DomainError, match=message):
            compare_block(wb, edit["revision_id"], block["id"], revision_id)
        with pytest.raises(DomainError, match=message):
            restore_block(wb, branch, edit["revision_id"], block["id"], revision_id)
    assert wb.project.row("branches", branch)["head_revision_id"] == edit["revision_id"]


def test_restore_explicit_deletions_once_at_chosen_position(library):
    from yuecang.application.history import reinsert_block, removed_block_preview, removed_blocks
    wb, _, _, draft = library
    branch, base = draft["branch_id"], draft["revision_id"]
    blocks = draft["revision"]["blocks"]
    deleted = wb.edit_structure(branch, base, {"type": "remove_block", "block_id": blocks[0]["id"]})
    removed, = removed_blocks(wb, deleted["revision_id"])["items"]
    assert removed["number"] == 1 and removed["excerpt"] == blocks[0]["text"][:40]
    assert removed_block_preview(wb, deleted["revision_id"], removed["id"])["text"] == blocks[0]["text"]
    with pytest.raises(DomainError, match="不在当前修订"):
        reinsert_block(wb, branch, deleted["revision_id"], removed["id"], "unknown")
    with pytest.raises(DomainError, match="删除记录"):
        removed_block_preview(wb, base, removed["id"])
    restored = reinsert_block(wb, branch, deleted["revision_id"], removed["id"], blocks[2]["id"])
    assert restored["revision"]["blocks"] == [blocks[1], blocks[0], *blocks[2:]]
    wb.validate_revision(restored["revision"])
    assert removed_blocks(wb, restored["revision_id"])["total"] == 0
    with pytest.raises(DomainError, match="已经恢复"):
        reinsert_block(wb, branch, restored["revision_id"], removed["id"], None)
    assert removed_blocks(wb, deleted["revision_id"])["total"] == 1


def test_restored_block_keeps_old_notes_source_evidence_and_export(library):
    from pathlib import Path
    from yuecang.application.editorial_checks import add_note, editorial_records, quality_report
    from yuecang.application.source_witnesses import source_anchors
    wb, _, _, draft = library
    branch, original = draft["branch_id"], draft["revision_id"]
    block = draft["revision"]["blocks"][-1]
    anchors = source_anchors(wb, original, block["id"], 0, 2)
    note = add_note(wb, branch, original, block["id"], 0, 2, "核对这个词")
    edited = wb.edit(branch, original, [{"block_id": block["id"], "text": "临时文字"}])
    restored = restore_block(wb, branch, edited["revision_id"], edited["revision"]["blocks"][-1]["id"], original)
    restored_id = restored["revision_id"]
    assert source_anchors(wb, restored_id, block["id"], 0, 2) == anchors
    row, = editorial_records(wb, restored_id, branch)["notes"]
    assert (row["id"], row["revision_id"], row["block_id"], row["anchors"]) == (note["id"], original, block["id"], anchors)
    assert quality_report(wb, restored_id, "txt")["counts"]["note"] == 1
    wb.finalize(restored_id)
    exported = wb.export(restored_id, "txt")["report"]["output_path"]
    assert Path(exported).read_bytes() == "\n\n".join(b["text"] for b in draft["revision"]["blocks"]).encode()


def test_document_change_inventory_uses_lineage_and_paginates_structural_changes(library):
    from yuecang.application.history import changed_blocks
    wb, _, _, draft = library
    branch, base = draft["branch_id"], draft["revision_id"]
    blocks = draft["revision"]["blocks"]
    assert changed_blocks(wb, base, base)["total"] == 0
    # An insertion changes absolute positions but preserves relative order.
    inserted = wb.edit_structure(branch, base, {"type":"insert_block","before_block_id":blocks[0]["id"],"text":"相同字形"})
    new = inserted["revision"]["blocks"][0]
    only, = changed_blocks(wb, inserted["revision_id"], base)["items"]
    assert (only["kind"], only["block_id"], only["old_id"]) == ("current_only", new["id"], None)
    edited = wb.edit(branch, inserted["revision_id"], [{"block_id":blocks[-1]["id"],"text":"相同字形"}])
    edited_block = edited["revision"]["blocks"][-1]
    rows = changed_blocks(wb, edited["revision_id"], base, offset=1, limit=1)
    assert rows["total"] == 2
    row, = rows["items"]
    assert (row["kind"],row["old_id"],row["block_id"]) == ("changed",blocks[-1]["id"],edited_block["id"])
    moved = wb.edit_structure(branch, edited["revision_id"], {"type":"move_block","block_id":edited_block["id"],"before_block_id":blocks[0]["id"]})
    moved_rows = changed_blocks(wb, moved["revision_id"], base)["items"]
    assert any(row["kind"] == "changed" and row["reordered"] for row in moved_rows)
    assert any(row["kind"] == "reordered" for row in moved_rows)
    split = wb.edit_structure(branch, moved["revision_id"], {"type":"split_block","block_id":edited_block["id"],"offset":2})
    rows = changed_blocks(wb, split["revision_id"], moved["revision_id"])["items"]
    assert [r["kind"] for r in rows] == ["current_only", "current_only", "historical_only"]
    assert rows[-1]["old_id"] == edited_block["id"]
    fork = fork_revision(wb, base, "旁支")
    sibling = wb.edit(fork["id"], base, [{"block_id":blocks[-1]["id"],"text":"相同字形"}])
    with pytest.raises(DomainError, match="祖先链"):
        changed_blocks(wb, split["revision_id"], sibling["revision_id"])


def test_comparison_ancestors_paginate_only_the_revision_path_with_branch_labels(library):
    wb, _, _, draft = library
    branch, base = draft["branch_id"], draft["revision_id"]
    block_id = draft["revision"]["blocks"][-1]["id"]
    create_checkpoint(wb, branch, base, "主稿起点")
    other = fork_revision(wb, base, "旁支")["id"]
    create_checkpoint(wb, other, base, "旁支起点")
    wb.edit(other, base, [{"block_id": block_id, "text": "旁支正文"}])
    first = wb.edit(branch, base, [{"block_id": block_id, "text": "初校"}])
    head = wb.edit(branch, first["revision_id"], [
        {"block_id": first["revision"]["blocks"][-1]["id"], "text": "复校"},
    ])["revision_id"]

    parent, = list_ancestors(wb, head, branch, limit=1)["items"]
    assert (parent["id"], parent["depth"], parent["checkpoint"]) == (first["revision_id"], 1, None)
    older = list_ancestors(wb, head, branch, offset=1, limit=1)
    assert older["total"] == 2
    ancestor, = older["items"]
    assert (ancestor["id"], ancestor["depth"], ancestor["checkpoint"]) == (base, 2, "主稿起点")
    assert list_ancestors(wb, head, branch, offset=2) == {"items": [], "total": 2}
    assert list_ancestors(wb, base, branch) == {"items": [], "total": 0}
    with TestClient(create_app(wb.project.root, start_worker=False)) as client:
        client.get("/api/session").raise_for_status()
        response = client.get(f"/api/revisions/{head}/ancestors", params={"branch_id": branch, "offset": 1, "limit": 1})
        assert response.status_code == 200 and response.json() == older
