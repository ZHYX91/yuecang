from __future__ import annotations

import asyncio
import json

from anyio import to_thread
from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, StreamingResponse

from yuecang.application.delivery import normalize_export_format
from yuecang.storage.project import DomainError, uid

from .export_bundle import export_bundle_response, verified_export
from .requests import fields


EVENT_BATCH = 100


def operations_router(wb):
    project = wb.project
    router = APIRouter(prefix="/api")

    @router.get("/workspace-state")
    def workspace_state(request: Request, after: int | None = None):
        from yuecang.application.workspace_state import workspace_state
        snapshot = workspace_state(project, after)
        snapshot["worker_state"] = request.app.state.worker.status()
        return snapshot

    @router.post("/worker/restart")
    def restart_worker(request: Request):
        if request.app.state.stopping:
            raise DomainError("worker_unavailable", "本地服务正在关闭", 409)
        worker = request.app.state.worker
        try:
            worker.start()
        except (OSError, RuntimeError) as exc:
            raise DomainError("worker_start", "后台任务未能启动，请重试或重新打开阅藏", 503) from exc
        return {"worker_state": worker.status()}

    @router.get("/events")
    async def events(request: Request, after: int = 0):
        try:
            cursor = int(request.headers.get("last-event-id", after))
        except ValueError:
            cursor = after
        if not 0 <= cursor < 2**63:
            raise DomainError("event_cursor", "工作区事件游标无效")

        async def stream():
            after = cursor
            worker = request.app.state.worker
            worker_state = worker.status()
            while not request.app.state.stopping and not await request.is_disconnected():
                observed = worker.status()
                if observed != worker_state:
                    worker_state = observed
                    yield f"event: worker\ndata: {json.dumps({'worker_state': worker_state})}\n\n"
                rows = await to_thread.run_sync(events_after, project, after)
                for row in rows:
                    after = row["id"]
                    yield f"id: {after}\ndata: {json.dumps(dict(row), ensure_ascii=False)}\n\n"
                if not rows:
                    yield ": heartbeat\n\n"
                if len(rows) < EVENT_BATCH:
                    await asyncio.sleep(1)
        return StreamingResponse(stream(), media_type="text/event-stream")

    @router.get("/revisions/{revision_id}/export-checks")
    def export_checks(revision_id: str, format: str = "markdown", offset: int = 0, category: str = ""):
        from yuecang.application.editorial_checks import quality_report
        return quality_report(wb, revision_id, format, offset, category)

    @router.post("/exports")
    def export(payload: dict):
        from yuecang.jobs import JobQueue
        fields(payload, {"revision_id", "format", "allow_draft"}, {"revision_id"})
        if type(payload.get("allow_draft", False)) is not bool:
            raise DomainError("draft_export", "草稿导出须明确选择是否允许")
        normalize_export_format(payload.get("format", "markdown"))
        if not isinstance(payload["revision_id"], str) or not payload["revision_id"]:
            raise DomainError("export_revision", "请选择要导出的修订")
        project.row("revisions", payload["revision_id"])
        return {"job": JobQueue(project).enqueue("export", payload)}

    @router.get("/exports/{export_id}/download")
    def download(export_id: str):
        base, _, filename = verified_export(project, export_id)
        return FileResponse(base / filename, filename=filename)

    @router.get("/exports/{export_id}/bundle")
    def download_bundle(export_id: str):
        return export_bundle_response(project, export_id)

    @router.post("/jobs/{job_id}/{action}")
    def job_action(job_id: str, action: str, payload: dict | None = None):
        from yuecang.jobs import JobQueue
        if action not in {"pause", "resume", "cancel", "retry"}:
            raise DomainError("job_action", "未知任务操作")
        queue = JobQueue(project)
        if action == "retry":
            payload = fields(payload or {}, {"acknowledge_external"})
            acknowledged = payload.get("acknowledge_external", False)
            if type(acknowledged) is not bool:
                raise DomainError("job_acknowledgment", "重试确认必须为布尔值")
            return queue.retry(job_id, acknowledge_external=acknowledged)
        fields(payload or {}, set())
        if action == "resume" and queue.get(job_id)["state"] == "failed":
            return queue.retry(job_id)
        return getattr(queue, action)(job_id)

    @router.get("/jobs/{job_id}")
    def get_job(job_id: str):
        from yuecang.jobs import JobQueue
        value = JobQueue(project).get(job_id)
        value.pop("token", None)
        value.pop("payload", None)
        value.pop("checkpoint", None)
        return value

    @router.post("/settings")
    def settings(payload: dict):
        return project.save_settings(fields(payload, {"ai", "storage"}))

    @router.post("/maintenance/backup")
    def backup():
        from yuecang.jobs import JobQueue
        return {"job": JobQueue(project).enqueue("backup", {}, input_key="backup:" + uid())}

    @router.post("/maintenance/cache")
    def cache():
        from yuecang.storage.maintenance import cleanup_cache
        return cleanup_cache(project, apply=True)

    @router.get("/{collection}")
    def collection(collection: str, offset: int = 0, limit: int = 100, search: str = "", source_id: str | None = None,
                   book_id: str | None = None, edition_id: str | None = None, kind: str | None = None, state: str | None = None,
                   request_id: str | None = None):
        return wb.list_page(collection, offset=offset, limit=limit, search=search, source_id=source_id,
                            book_id=book_id, edition_id=edition_id, kind=kind, state=state, request_id=request_id)

    return router


def events_after(project, after):
    with project.connect() as db:
        return db.execute("SELECT * FROM events WHERE id>? ORDER BY id LIMIT ?", (after, EVENT_BATCH)).fetchall()
