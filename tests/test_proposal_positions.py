"""A frozen suggestion stays anchored to exact text on its branch."""
import json

import pytest
from fastapi.testclient import TestClient

from test_editorial_review import book, correction, proof
from yuecang.api import create_app
from yuecang.application.find_replace import replace_matches
from yuecang.application.proposal_positions import writing_suggestions
from yuecang.application.review_progress import review_progress
from yuecang.storage.project import DomainError


def test_writing_page_tracks_identical_words_and_handles_simultaneous_clicks(tmp_path):
    wb, review, draft = book(tmp_path, "错😀风，错😀风。\r\n尾。\r\n\r\n另段。")
    base, branch = draft["revision_id"], draft["branch_id"]
    req = review.create(base, mode="polish")
    block, other = req["payload"]["blocks"]
    first, second, off_page = review.receive(req["id"], {"corrections": [
        correction(block, 1, 3, "春风", proof(req)), correction(block, 5, 7, "微风", proof(req)),
        correction(other, 0, 1, "本", proof(req))]})["proposal_ids"]
    # Both matches use original Unicode coordinates; both change lengths.
    edited = replace_matches(wb, branch, base, "错", "描写", [
        {"block_id": block["id"], "start": index} for index in (0, 4)])
    changed_block = edited["revision"]["blocks"][0]
    appended = wb.edit_structure(branch, edited["revision_id"], {
        "type": "insert_block", "before_block_id": None, "text": "作者新写的段落。"})
    head = appended["revision_id"]
    client = TestClient(create_app(wb.project.root, start_worker=False))
    csrf = {"X-Yuecang-CSRF": client.get("/api/session").json()["csrf_token"]}

    def page(rev, bid, offset=0):
        return client.get(f"/api/revisions/{rev}/writing-suggestions", params={
            "branch_id": branch, "block_ids": bid, "limit": 1, "offset": offset})

    pages = [page(head, changed_block["id"], i).json() for i in range(2)]
    assert [(p["total"], p["next_offset"]) for p in pages] == [(2, 1), (2, None)]
    records = {item["id"]: item for p in pages for item in p["items"]}
    assert set(records) == {first, second}
    assert (records[first]["start"], records[second]["start"]) == (2, 7)
    assert all(r["old_text"] == "😀风" and not r["stale"] and r["revision_id"] == base for r in records.values())
    assert page(head, other["id"]).json()["items"][0]["id"] == off_page
    path = f"/api/proposals/{second}/decide?compact=true"
    assert client.post(path, json={"decision":"accept", "expected_revision_id": base}, headers=csrf).status_code == 409
    saved = client.post(path, json={"decision":"accept", "expected_revision_id": head}, headers=csrf)
    assert saved.status_code == 200
    receipt = saved.json()
    assert set(receipt) == {"branch_id", "revision_id"}
    assert page(head, changed_block["id"]).status_code == 409
    assert client.post(path, json={"decision": "accept", "expected_revision_id": head}, headers=csrf).status_code == 409
    current = wb.revision(receipt["revision_id"])
    assert [b["text"] for b in current["blocks"]] == ["描写😀风，描写微风。\r\n尾。\r\n\r\n", "另段。", "作者新写的段落。"]
    assert page(current["id"], current["blocks"][0]["id"]).json()["items"][0]["id"] == first
    assert "错😀风" in wb.revision(base)["blocks"][0]["text"]
    wb.validate_revision(current)


@pytest.mark.parametrize("start,end,replacement", [(1, 2, "风"), (1, 1, "前"), (2, 2, "后")])
def test_changed_span_and_insertions_at_either_edge_remain_stale(tmp_path, start, end, replacement):
    wb, review, draft = book(tmp_path, "迎风，风。")
    req = review.create(draft["revision_id"], mode="polish")
    block = req["payload"]["blocks"][0]
    pid = review.receive(req["id"], {"corrections": [correction(block, 1, 2, "春风", proof(req))]})["proposal_ids"][0]
    branch = draft["branch_id"]
    edited = wb.edit(branch, draft["revision_id"], [{"block_id": block["id"], "start": start, "end": end, "text": replacement}])
    rev = edited["revision_id"]
    visible = writing_suggestions(wb, branch, rev, [edited["revision"]["blocks"][0]["id"]])
    assert visible["items"][0]["stale"] and review.detail(pid)["stale"]
    assert review_progress(wb, rev)["chapters"][0]["stale_proposal_ids"] == [pid]
    with pytest.raises(DomainError, match="变化"):
        review.decide(pid, "accept", expected_revision_id=rev)
    assert review.decide(pid, "reject", expected_revision_id=rev)["state"] == "rejected"


def test_join_requires_preserved_neighbours_and_undo_returns_to_exact_ancestry(tmp_path):
    wb, review, draft = book(tmp_path, "甲\n\n乙\n\n丙")
    base, branch = draft["revision_id"], draft["branch_id"]
    req = review.create(base, mode="repair_breaks")
    a, b, c = req["payload"]["blocks"]
    op = {"type": "join_blocks", "block_id": a["id"], "next_block_id": b["id"],
          "separator": "", "reason": "接行", "evidence": proof(req)}
    pid = review.receive(req["id"], {"corrections": [], "structures": [op]})["proposal_ids"][0]
    separated = wb.edit_structure(branch, base, {"type": "move_block", "block_id": c["id"], "before_block_id": b["id"]})
    assert review.detail(pid)["stale"]
    assert review_progress(wb, separated["revision_id"])["chapters"][0]["stale_proposal_ids"] == [pid]
    with pytest.raises(DomainError, match="变化"):
        review.decide(pid, "accept")
    # An older frozen ID from the abandoned future is not on this new ancestry.
    future = review.create(separated["revision_id"], mode="polish")
    text = future["payload"]["blocks"][0]
    abandoned = review.receive(future["id"], {"corrections": [correction(text, 0, 1, "春", proof(future))]})["proposal_ids"][0]
    wb.select_revision(branch, separated["revision_id"], base)
    moved = wb.edit_structure(branch, base, {"type": "move_block", "block_id": c["id"], "before_block_id": a["id"]})
    assert review.detail(abandoned)["stale"] and not review.detail(pid)["stale"]
    assert not writing_suggestions(wb, branch, moved["revision_id"], [a["id"]])["items"]
    final = review.decide(pid, "accept", expected_revision_id=moved["revision_id"])
    assert [b["text"].strip() for b in final["revision"]["blocks"]] == ["丙", "甲乙"]
    wb.validate_revision(final["revision"])


def test_legacy_mode_filter_and_ambiguous_split(tmp_path):
    wb, review, draft = book(tmp_path, "春风，疏雨。")
    base, branch = draft["revision_id"], draft["branch_id"]
    pids = []
    bid = draft["revision"]["blocks"][0]["id"]
    for mode in ("proofread", "polish"):
        req = review.create(base, mode=mode)
        t = req["payload"]["blocks"][0]
        pid = review.receive(req["id"], {"corrections":[correction(t, 0, 2, "清风", proof(req))]})["proposal_ids"][0]
        pids.append(pid)
        with wb.project.transaction() as db:
            ops = json.loads(wb.project.row("proposals", pid, db)["operations"])
            ops[0].pop("review_mode")
            db.execute("UPDATE proposals SET operations=? WHERE id=?", (json.dumps(ops), pid))
    assert [p["id"] for p in writing_suggestions(wb, branch, base, [bid])["items"]] == pids[1:]
    split = wb.edit_structure(branch, base, {"type":"split_block", "block_id":bid, "offset":3})
    ids = [b["id"] for b in split["revision"]["blocks"]]
    assert not writing_suggestions(wb, branch, split["revision_id"], ids)["items"]
    assert set(review_progress(wb, split["revision_id"])["chapters"][0]["stale_proposal_ids"]) == set(pids)
    with pytest.raises(DomainError, match="变化"):
        review.decide(pids[1], "accept")
