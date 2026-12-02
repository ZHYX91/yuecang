from fastapi.testclient import TestClient

from yuecang.api import create_app
from yuecang.application.workspace_state import SCOPES
from yuecang.jobs import JobQueue


def test_cursor_updates_only_affected_collections_and_recovers_from_unknown_events(tmp_path):
    app = create_app(tmp_path / "project", start_worker=False)
    wb = app.state.workbench
    with TestClient(app) as client:
        assert client.get("/api/workspace-state").status_code == 403
        client.get("/api/session")
        def state(after=None):
            response = client.get("/api/workspace-state", params={} if after is None else {"after": after})
            response.raise_for_status()
            return response.json()

        initial = state()
        assert set(initial["versions"]) == SCOPES
        assert initial["totals"] == {"books": 0, "sources": 0} and initial["event_id"] == 0
        assert initial["project"] == {
            "id": wb.project.meta("project_id"), "name": "project",
            "path": str(wb.project.root), "key": client.get("/api/session").json()["project_key"],
        }
        assert state(0)["versions"] == {} and state(0)["project"] == initial["project"]
        book = wb.create_book("合成书稿")
        patch = state(0)
        assert set(patch["versions"]) == {"books", "editions"}
        assert patch["books"][0]["id"] == book["id"] and "sources" not in patch

        queue = JobQueue(wb.project)
        queue.enqueue("analyze", {})
        job = queue.claim()
        updated = state(patch["event_id"])
        assert updated["state_counts"] == {"jobs": {"running": 1}} and "books" not in updated
        assert "review_requests" not in updated["versions"]
        queue.heartbeat(job["id"], job["token"], progress=0.5)
        assert set(state(updated["event_id"])["versions"]) == {"jobs"}
        cursor = state()["event_id"]
        queue.heartbeat(job["id"], job["token"])
        assert state(cursor)["versions"] == {}
        wb.project.save_settings({"ai": {
            "api_key": "synthetic-secret", "endpoint": "http://127.0.0.1:8766", "model": "test",
        }})
        settings = state(cursor)
        assert sorted(settings["versions"]) == ["settings", "storage"] and "synthetic-secret" not in str(settings)
        with wb.project.transaction() as db:
            wb.project.event(db, "future.feature", "test")
        assert set(state(settings["event_id"])["versions"]) == SCOPES
        assert set(state(1000)["versions"]) == SCOPES
        assert client.get("/api/workspace-state", params={"after": -1}).status_code == 400


def test_source_lists_omit_suggested_block_ids(tmp_path):
    app = create_app(tmp_path / "project", start_worker=False)
    wb = app.state.workbench
    original = tmp_path / "来源.txt"
    original.write_text("第一段。\n\n第二段。", encoding="utf-8")
    sid = wb.import_file(original)["source_id"]
    source = wb.source(sid)
    assert source["metadata"]["suggested_segments"][0]["block_ids"]
    with TestClient(app) as client:
        client.get("/api/session")
        catalog = wb.list_page("sources", search=source["metadata"]["title"])["items"][0]
        shared = client.get("/api/workspace-state").json()["sources"][0]
        assert catalog == shared
        assert shared["id"] == sid and shared["block_count"] == 2
        assert shared["metadata"]["title"] == source["metadata"]["title"]
        assert "suggested_segments" not in shared["metadata"]
