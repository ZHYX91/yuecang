from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from yuecang.api import create_app
from yuecang.application.merge import edit_metadata, fork_revision
from yuecang.application.service import Workbench
from yuecang.application.source_witnesses import source_anchors
from yuecang.storage.project import DomainError


def test_original_starts_empty_then_publishes_an_authored_paragraph(tmp_path):
    app = create_app(tmp_path / "library", start_worker=False)
    wb = app.state.workbench
    with TestClient(app) as client:
        client.headers["X-Yuecang-CSRF"] = client.get("/api/session").json()["csrf_token"]
        created = client.post("/api/originals", json={"title": "夜雨", "author": "合成作者"})
        assert created.status_code == 200, created.text
        receipt = created.json()
        root, branch = receipt["revision_id"], receipt["branch_id"]
        empty = wb.revision(root)
        assert empty["blocks"] == [] and empty["metadata"]["writing_mode"] == "original"
        assert empty["metadata"]["source_ids"] == [] and empty["parent_id"] is None
        assert empty["metadata"]["title"] == "夜雨" and empty["metadata"]["author"] == "合成作者"
        assert empty["changes"][0]["payload"]["type"] == "create_original"
        assert client.get(f"/api/revisions/{root}/blocks").json()["total"] == 0
        with pytest.raises(DomainError, match="没有内容"):
            wb.finalize(root)
        text = "听，雨点落在纸伞上。🌧"
        operation = {"type": "insert_block", "before_block_id": None, "text": text}
        def add_first():
            return client.post(f"/api/branches/{branch}/structure?compact=true", json={
                "expected_revision_id": root, "operation": operation})
        saved = add_first()
        assert saved.status_code == 200, saved.text
        written = wb.revision(saved.json()["revision_id"])
        assert add_first().status_code == 409
        assert wb.revision(root)["blocks"] == [] and written["parent_id"] == root
        block, = written["blocks"]
        edge, = block["provenance"]
        assert edge["kind"] == "authored" and edge["actor"] == "user" and edge["output_end"] == len(text)
        assert source_anchors(wb, written["id"], block["id"]) == []
        assert wb.state()["sources"] == [] and wb.state()["assignments"] == []
        wb.validate_revision(written)
        renamed = edit_metadata(wb, branch, written["id"], {"title": "檐下"})
        assert wb.revision(renamed["revision_id"])["metadata"]["writing_mode"] == "original"
        wb.finalize(renamed["revision_id"])
        path = Path(wb.export(renamed["revision_id"], "txt")["report"]["output_path"])
        assert path.read_text(encoding="utf-8") == text


def test_original_uses_selected_edition_without_disturbing_existing_heads(tmp_path):
    wb = Workbench(tmp_path / "library")
    book = wb.create_book("独立书稿", author="作者")
    edition = wb.create_edition(book["id"], "繁体初稿", "zh-Hant")
    first = wb.create_original(book_id=book["id"])
    second = wb.create_original(book_id=book["id"], edition_id=edition["id"])
    assert first["edition_id"] == book["edition_id"] and second["edition_id"] == edition["id"]
    assert first["branch_id"] != second["branch_id"]
    assert wb.project.row("branches", first["branch_id"])["head_revision_id"] == first["revision_id"]
    second_meta = wb.revision(second["revision_id"])["metadata"]
    assert (second_meta["language"], second_meta["edition"]) == ("zh-Hant", "繁体初稿")
    other = wb.create_book("另一本")
    with pytest.raises(DomainError, match="版本不属于"):
        wb.create_original(book_id=book["id"], edition_id=other["edition_id"])
    assert len(wb.state()["branches"]) == 2


def test_revision_timeline_lists_only_this_manuscript_and_keeps_versions_after_restore(tmp_path):
    app = create_app(tmp_path / "library", start_worker=False)
    wb = app.state.workbench
    original = wb.create_original(title="时间线验收")
    root, branch = original["revision_id"], original["branch_id"]
    first = wb.edit_structure(branch, root, {"type": "insert_block", "before_block_id": None, "text": "初稿"})["revision"]
    fork = fork_revision(wb, first["id"], "试写分支")
    sibling = wb.edit(fork["id"], first["id"], [{"block_id": first["blocks"][0]["id"], "text": "分支稿"}])
    tip = wb.edit(branch, first["id"], [{"block_id": first["blocks"][0]["id"], "text": "修改后的稿件"}])["revision"]
    with TestClient(app) as client:
        client.headers["X-Yuecang-CSRF"] = client.get("/api/session").json()["csrf_token"]
        path = f"/api/branches/{branch}"
        saved = client.post(path + "/checkpoints", json={"expected_revision_id": tip["id"], "name": "初校"})
        assert saved.status_code == 200
        response = client.post(path + "/select", json={"expected_revision_id": tip["id"], "revision_id": first["id"]})
        assert response.status_code == 200
        result = client.get(path + "/timeline").json()
        assert result["total"] == 5
        restore, checkpoint, edit, added, created = result["items"]
        assert restore["category"] == "restore" and restore["revision_id"] == first["id"]
        assert checkpoint["category"] == "checkpoint" and checkpoint["name"] == "初校"
        assert edit["revision_id"] == tip["id"] and not edit["on_current_path"]
        assert edit["actor"] == "user" and edit["operation"] == "replace"
        assert added["revision_id"] == first["id"] and added["on_current_path"]
        assert created["revision_id"] == root and created["operation"] == "create_original"
        assert sibling["revision_id"] not in {item["revision_id"] for item in result["items"]}
        assert client.get(path + "/timeline?offset=1&limit=1").json()["items"] == [checkpoint]
        assert client.get(path + "/timeline?offset=20").json() == {"items": [], "total": 5}
        assert client.get(path + "/timeline?limit=101").status_code == 400
        diff = client.get(f"/api/revisions/{tip['id']}/blocks/{tip['blocks'][0]['id']}/history", params={
            "ancestor_revision_id": first["id"], "include_current": "true",
        }).json()
        assert (diff["historical_text"], diff["current_text"]) == ("初稿", "修改后的稿件")


def test_failed_original_creation_does_not_leave_catalog_rows_or_events(tmp_path, monkeypatch):
    wb = Workbench(tmp_path / "library")
    with pytest.raises(DomainError, match="图书名称"):
        wb.create_original(title=" ")
    def fail(*_):
        raise RuntimeError("simulated failure")
    monkeypatch.setattr(wb, "_revision_refs", fail)
    with pytest.raises(RuntimeError, match="simulated"):
        wb.create_original(title="中断的书稿")
    state = wb.state()
    assert state["event_id"] == 0
    for collection in ("books", "editions", "branches", "revisions"):
        assert state[collection] == []
