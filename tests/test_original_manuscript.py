from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from yuecang.api import create_app
from yuecang.application.merge import edit_metadata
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
