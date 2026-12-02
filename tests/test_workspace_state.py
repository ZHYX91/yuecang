import asyncio
import json
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient

from yuecang.api import create_app
from yuecang.application.workspace_state import SCOPES
from yuecang.http_api.operations import operations_router
from yuecang.jobs import JobQueue


def test_cursor_updates_only_affected_collections_and_recovers_from_unknown_events(tmp_path):
    app = create_app(tmp_path / "project", start_worker=False)
    wb = app.state.workbench
    with TestClient(app) as client:
        assert client.get("/api/workspace-state").status_code == 403
        headers = {"X-Yuecang-CSRF": client.get("/api/session").json()["csrf_token"]}
        def state(after=None):
            response = client.get("/api/workspace-state", params={} if after is None else {"after": after})
            response.raise_for_status()
            return response.json()

        initial = state()
        assert initial["worker_state"] == state(0)["worker_state"] == "disabled"
        restart = client.post("/api/worker/restart", headers=headers)
        assert restart.status_code == 409 and restart.json()["error"]["code"] == "worker_unavailable"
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


def test_worker_exit_is_reported_and_restart_respects_job_recovery(tmp_path):
    app = create_app(tmp_path / "project")
    project = app.state.workbench.project
    with TestClient(app) as client:
        headers = {"X-Yuecang-CSRF": client.get("/api/session").json()["csrf_token"]}
        initial = client.get("/api/workspace-state").json()
        assert initial["worker_state"] == "running"
        worker = app.state.worker
        stopped = worker._process
        stopped.terminate()
        stopped.join(10)
        assert not stopped.is_alive()
        cursor = initial["event_id"]
        unchanged = client.get(f"/api/workspace-state?after={cursor}").json()
        assert unchanged["worker_state"] == "stopped"
        assert unchanged["event_id"] == cursor and unchanged["versions"] == {}
        assert client.post("/api/worker/restart").status_code == 403

        # Seed two previous attempts while the coordinator is stopped. Their
        # leases have expired according to the live coordinator's clock.
        queue = JobQueue(project, clock=lambda: time.time() - 60)
        sha = project.put_bytes("合成书稿，恢复后台后导入。".encode("utf-8"), "source")
        local = queue.enqueue("import", {"asset_sha": sha, "name": "fixture.txt"})
        local_attempt = queue.claim()
        external = queue.enqueue("review", {"request_id": "synthetic"})
        external_attempt = queue.claim()
        queue.mark_external_started(external["id"], external_attempt["token"])
        assert local_attempt["id"] == local["id"]
        assert external_attempt["id"] == external["id"]

        assert client.post("/api/worker/restart", headers=headers).json() == {"worker_state": "running"}
        process = worker._process
        assert process is not stopped
        assert client.post("/api/worker/restart", headers=headers).json() == {"worker_state": "running"}
        assert worker._process is process

        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            finished = queue.get(local["id"])
            if finished["state"] in {"succeeded", "failed"}:
                break
            time.sleep(.05)
        assert finished["state"] == "succeeded", finished
        assert finished["attempt"] == 2
        assert queue.get(external["id"])["state"] == "needs_attention"
        assert queue.get(external["id"])["attempt"] == 1
        retry = client.post(f"/api/jobs/{external['id']}/retry", json={}, headers=headers)
        assert retry.status_code == 409 and retry.json()["error"]["code"] == "job_external_unknown"


def test_worker_status_event_leaves_durable_event_cursor_untouched(tmp_path):
    app = create_app(tmp_path / "project", start_worker=False)
    worker_state = "running"
    app.state.worker = SimpleNamespace(status=lambda: worker_state)
    router = operations_router(app.state.workbench)
    endpoint = next(route.endpoint for route in router.routes if route.path == "/api/events")

    async def connected():
        return False

    async def observe():
        nonlocal worker_state
        request = SimpleNamespace(app=app, headers={}, is_disconnected=connected)
        stream = (await endpoint(request)).body_iterator
        try:
            assert await anext(stream) == ": heartbeat\n\n"
            worker_state = "stopped"
            event = (await asyncio.wait_for(anext(stream), 3)).splitlines()
            assert event[0] == "event: worker"
            assert json.loads(event[1].removeprefix("data: ")) == {"worker_state": "stopped"}
            assert not any(line.startswith("id:") for line in event)
            app.state.workbench.create_book("合成书稿")
            assert (await anext(stream)).startswith("id: 1\n")
        finally:
            await stream.aclose()

    asyncio.run(observe())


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
