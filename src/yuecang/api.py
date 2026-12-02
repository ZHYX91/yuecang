from __future__ import annotations

import asyncio
import contextlib
import json
import multiprocessing
import secrets
import tempfile
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from anyio import to_thread
from starlette.formparsers import MultiPartParser, MultiPartException
from yuecang.ai import ReviewService
from yuecang.application.service import Workbench
from yuecang.storage.project import DomainError, uid, linked, digest, canonical


def fields(payload, allowed, required=()):
    if set(payload) - set(allowed) or set(required) - set(payload):
        raise DomainError("request_fields", "请求字段不完整或包含不允许的字段")
    return payload


def create_app(project_root, *, start_worker=True):
    wb = Workbench(project_root)
    project, review, sessions = wb.project, ReviewService(wb), {}

    @contextlib.asynccontextmanager
    async def lifespan(app):
        app.state.stopping = False
        process = stop_writer = None
        if start_worker:
            from yuecang.worker import worker_main
            context = multiprocessing.get_context("spawn")
            # EOF is a stop signal even if a process exits abruptly. Unlike
            # Event.set(), closing this endpoint cannot wait for a dead waiter.
            stop_reader, stop_writer = context.Pipe(duplex=False)
            process = context.Process(target=worker_main, args=(str(project.root), stop_reader))
            try:
                process.start()
            except BaseException:
                stop_writer.close()
                raise
            finally:
                stop_reader.close()
        try:
            yield
        finally:
            app.state.stopping = True
            if stop_writer is not None:
                stop_writer.close()
                await asyncio.to_thread(process.join, 4)
                if process.is_alive():
                    process.terminate()
                    await asyncio.to_thread(process.join, 3)
                if process.is_alive():
                    process.kill()
                    await asyncio.to_thread(process.join, 2)
                if not process.is_alive():
                    process.close()

    app = FastAPI(title="阅藏", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.workbench = wb
    app.state.stopping = False
    from yuecang.application.txt_preview import TxtPreviews
    txt_previews = TxtPreviews()

    @app.exception_handler(DomainError)
    async def domain_error(request, exc):
        return JSONResponse({"error": {"code": exc.code, "message": str(exc), "details": exc.details}}, status_code=exc.status)

    @app.middleware("http")
    async def local_guard(request, call_next):
        host = request.headers.get("host", "")
        if urlsplit("http://" + host).hostname not in {"127.0.0.1", "localhost", "::1", "testserver"}:
            return JSONResponse({"error": {"code": "host", "message": "仅接受本机访问"}}, 403)
        origin = request.headers.get("origin")
        if origin and origin != f"{request.url.scheme}://{host}":
            return JSONResponse({"error": {"code": "origin", "message": "拒绝跨站访问"}}, 403)
        if request.url.path.startswith("/api/") and request.url.path != "/api/session":
            token = sessions.get(request.cookies.get("yuecang-session", ""))
            if not token or request.method not in {"GET", "HEAD"} and not secrets.compare_digest(request.headers.get("X-Yuecang-CSRF", ""), token):
                return JSONResponse({"error": {"code": "session", "message": "请重新打开阅藏页面"}}, 403)
        response = await call_next(request)
        response.headers.update({"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store", "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; frame-src 'none'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"})
        return response

    @app.get("/api/session")
    def session(request: Request):
        current = request.cookies.get("yuecang-session")
        if current in sessions:
            token = sessions[current]
        else:
            current, token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            if len(sessions) > 100:
                sessions.pop(next(iter(sessions)))
            sessions[current] = token
        response = JSONResponse({"csrf_token": token})
        response.set_cookie("yuecang-session", current, httponly=True, samesite="strict")
        return response

    @app.get("/api/state")
    def state():
        return wb.state()

    @app.get("/api/workspace-state")
    def workspace_state(after: int | None = None):
        from yuecang.application.workspace_state import workspace_state
        return workspace_state(project, after)

    @app.get("/api/import-options")
    def import_options():
        from yuecang.core.encoding import ENCODINGS
        from yuecang.formats.legacy_doc import detect_converters
        detected = detect_converters()
        labels = {"libreoffice": "LibreOffice", "word": "Microsoft Word", "wps": "WPS 文字"}
        return {"encodings": [{"id": k, "label": v} for k, v in ENCODINGS.items()],
                "converters": [{"id": "auto", "label": "自动（仅 LibreOffice）", "available": True},
                               *[{**item, "label": labels[item["id"]]} for item in detected]]}

    @app.get("/api/events")
    async def events(request: Request, after: int = 0):
        try:
            cursor = int(request.headers.get("last-event-id", after))
        except ValueError:
            cursor = after
        if not 0 <= cursor < 2**63:
            raise DomainError("event_cursor", "工作区事件游标无效")

        async def stream():
            after = cursor
            while not app.state.stopping and not await request.is_disconnected():
                with project.connect() as db:
                    rows = db.execute("SELECT * FROM events WHERE id>? ORDER BY id LIMIT 100", (after,)).fetchall()
                for row in rows:
                    after = row["id"]
                    yield f"id: {after}\ndata: {json.dumps(dict(row), ensure_ascii=False)}\n\n"
                if not rows:
                    yield ": heartbeat\n\n"
                await asyncio.sleep(1)
        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.post("/api/imports/txt-preview/{token}")
    def preview_section(token: str, payload: dict, request: Request):
        fields(payload, {"txt_layout", "block_index"}, {"txt_layout", "block_index"})
        return txt_previews.section(request.cookies.get("yuecang-session"), payload["txt_layout"],
                                    payload["block_index"], token=token)

    @app.post("/api/imports/txt-preview")
    @app.post("/api/imports")
    async def imports(request: Request):
        from yuecang.formats.common import MAX_INPUT_BYTES
        from yuecang.jobs import JobQueue
        lengths = request.headers.getlist("content-length")
        if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit() or request.headers.get("transfer-encoding"):
            raise DomainError("upload_length", "上传必须提供明确的 Content-Length", 411)
        length = int(lengths[0])
        # Keep multipart spools and the object-store copy covered simultaneously.
        if length <= 0 or 2 * length > project.settings()["storage"]["temporary_bytes"]:
            raise DomainError("space_budget", "上传及暂存副本超过项目临时空间预算", 413)
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "multipart/form-data":
            raise DomainError("multipart", "请使用 multipart 文件上传", 415)
        if linked(project.root / "tmp"):
            raise DomainError("linked_directory", "项目临时目录不能是链接")
        reservation, owner = uid(), "upload:" + uid()
        project.reserve(reservation, 2 * length, owner)

        class ProjectMultipartParser(MultiPartParser):
            complete = False

            def on_part_begin(self):
                super().on_part_begin()
                self.part_bytes = 0

            def on_headers_finished(self):
                super().on_headers_finished()
                part = self._current_part
                if part.file is not None:
                    # The base parser has only created an empty in-memory spool.
                    # Replace it before any data arrives; never roll to system tmp.
                    spool = tempfile.TemporaryFile(mode="w+b", dir=project.root / "tmp")
                    self._files_to_close_on_error.append(spool)
                    part.file.file.close()
                    part.file.file = spool

            def on_part_data(self, data, start, end):
                self.part_bytes += end - start
                if request.url.path.endswith("/txt-preview") and self._current_part.file is not None:
                    from yuecang.core.encoding import MAX_RECOVERY_BYTES
                    if self.part_bytes > MAX_RECOVERY_BYTES:
                        raise DomainError("txt_preview_limit", "分段预览上限为 16 MiB，较大 TXT 请在导入选项选择分段方式。", 413)
                if self._current_part.file is not None and self.part_bytes > MAX_INPUT_BYTES:
                    raise DomainError("input_size", "单个来源超过格式处理上限", 413)
                super().on_part_data(data, start, end)

            def on_end(self):
                self.complete = True

        async def bounded_body():
            received = 0
            async for chunk in request.stream():
                received += len(chunk)
                if received > length:
                    raise DomainError("upload_length", "上传数据超过声明长度", 400)
                for offset in range(0, len(chunk), 1024 * 1024):
                    part = chunk[offset:offset + 1024 * 1024]
                    project.check_reservation(reservation, 2 * length, owner, additional_bytes=len(part))
                    yield part
            if received != length:
                raise DomainError("upload_length", "上传数据长度不完整", 400)

        parser = ProjectMultipartParser(request.headers, bounded_body(), max_files=100, max_fields=10, max_part_size=64 * 1024)
        try:
            try:
                form = await parser.parse()
            except MultiPartException:
                raise DomainError("multipart", "文件上传格式无效或字段过多", 400) from None
            if not parser.complete:
                raise DomainError("multipart", "文件上传未完整结束", 400)
            jobs = []
            ocr = str(form.get("ocr", "false")).lower() == "true"
            encoding = str(form.get("encoding", "auto"))
            doc_converter = str(form.get("doc_converter", "auto"))
            from yuecang.core.encoding import validate_options
            try:
                validate_options(encoding)
            except ValueError as exc:
                raise DomainError("text_options", str(exc)) from exc
            if doc_converter not in {"auto", "libreoffice", "word", "wps"}:
                raise DomainError("doc_converter", "未知 DOC 转换器")
            from yuecang.formats.txt_layout import MODES
            layout = str(form.get("txt_layout", "paragraphs"))
            if layout not in MODES:
                raise DomainError("txt_layout", "未知的 TXT 分段方式")
            if request.url.path.endswith("/txt-preview"):
                files = [v for _, v in form.multi_items() if hasattr(v, "file")]
                if len(files) != 1 or Path(files[0].filename or "").suffix.lower() != ".txt":
                    raise DomainError("txt_preview", "请选择一份 TXT 预览")
                try:
                    index = int(form.get("block_index", 0))
                except ValueError:
                    raise DomainError("txt_preview", "预览位置必须是块编号") from None
                return await to_thread.run_sync(partial(txt_previews.section, request.cookies.get("yuecang-session"),
                                                        layout, index, stream=files[0].file, encoding=encoding))
            for _, value in form.multi_items():
                if hasattr(value, "file"):
                    name = Path(value.filename or "source.txt").name
                    # AnyIO waits for the copy even if the request is cancelled;
                    # the reservation cannot be released under an active writer.
                    sha = await to_thread.run_sync(partial(project.put_stream, value.file, "upload", owner=owner,
                                                          max_bytes=min(length, MAX_INPUT_BYTES), reservation=reservation))
                    selected_encoding = encoding if Path(name).suffix.lower() in {".txt", ".md", ".markdown"} else "auto"
                    payload = {"asset_sha": sha, "name": name, "ocr": ocr, "encoding": selected_encoding, "doc_converter": doc_converter}
                    if layout != "paragraphs" and Path(name).suffix.lower() == ".txt":
                        payload["txt_layout"] = layout
                    job = JobQueue(project).enqueue("import", payload, input_key=digest(["import-v2", payload]))
                    with project.connect() as db:
                        latest = db.execute("SELECT id FROM jobs WHERE kind='import' AND payload=? ORDER BY created DESC,rowid DESC LIMIT 1", (canonical(payload),)).fetchone()
                    if latest:
                        job = JobQueue(project).get(latest[0])
                    if job["state"] == "succeeded" and job.get("result", {}).get("source_id"):
                        prior = project.row("sources", job["result"]["source_id"])
                        if not prior["block_count"]:
                            job = JobQueue(project).enqueue("import", payload, input_key=digest(["import-retry", payload, prior["id"]]))
                    jobs.append(job)
            if not jobs:
                raise DomainError("files", "请选择要导入的文件")
            return {"jobs": jobs}
        finally:
            for spool in parser._files_to_close_on_error:
                spool.close()
            project.release_reservation(reservation, owner)

    @app.get("/api/sources/{source_id}")
    def source(source_id: str):
        return wb.source(source_id)

    @app.post("/api/sources/{source_id}/text-preview")
    def text_preview(source_id: str, payload: dict):
        return wb.text_preview(source_id, **fields(payload, {"encoding", "repair"}))

    @app.post("/api/sources/{source_id}/text-apply")
    def text_apply(source_id: str, payload: dict):
        from yuecang.jobs import JobQueue
        fields(payload, {"encoding", "repair", "expected_blocks_sha"}, {"encoding", "repair", "expected_blocks_sha"})
        preview = wb.text_preview(source_id, encoding=payload["encoding"], repair=payload["repair"])
        if payload["expected_blocks_sha"] != preview["expected_blocks_sha"]:
            raise DomainError("source_changed", "来源与预览不一致，请重新预览", 409)
        source = wb.source(source_id)
        parameters = {"asset_sha": source["asset_sha"], "name": source["name"], "encoding": preview["encoding"],
                      "repair": payload["repair"], "derived_from": source_id, "expected_blocks_sha": preview["expected_blocks_sha"]}
        if source["metadata"].get("txt_layout"):
            parameters["txt_layout"] = source["metadata"]["txt_layout"]
        return {"job": JobQueue(project).enqueue("import", parameters, input_key=digest(["text-recovery", parameters]))}

    @app.post("/api/sources/{source_id}/inspect")
    def source_inspect(source_id: str):
        from yuecang.application.source_analysis import SourceAnalysis
        return SourceAnalysis(wb).inspect(source_id)

    @app.post("/api/sources/{source_id}/boundaries/{boundary_id}/decision")
    def boundary_decision(source_id: str, boundary_id: str, payload: dict):
        from yuecang.application.source_analysis import SourceAnalysis
        return SourceAnalysis(wb).set_review_state(source_id, boundary_id, **fields(payload, {"state"}, {"state"}))

    @app.post("/api/sources/{source_id}/boundary-reviews")
    def boundary_review(source_id: str, payload: dict):
        from yuecang.application.source_analysis import SourceAnalysis
        return SourceAnalysis(wb).create_review(source_id, **fields(payload, {"boundary_ids"}))

    @app.get("/api/sources/{source_id}/boundary-reviews")
    def boundary_review_list(source_id: str):
        from yuecang.application.source_analysis import SourceAnalysis
        project.row("sources", source_id)
        with project.connect() as db:
            rows = db.execute("SELECT id FROM candidates WHERE source_id=? AND kind='source_review' ORDER BY created DESC LIMIT 100", (source_id,)).fetchall()
        return {"items": [SourceAnalysis(wb).get_review(row[0]) for row in rows]}

    @app.get("/api/boundary-reviews/{request_id}")
    def get_boundary_review(request_id: str):
        from yuecang.application.source_analysis import SourceAnalysis
        return SourceAnalysis(wb).get_review(request_id)

    @app.post("/api/boundary-reviews/{request_id}/receive")
    def receive_boundary_review(request_id: str, payload: dict):
        from yuecang.application.source_analysis import SourceAnalysis
        # Frozen requests/strict response schemas are validated by the service.
        return SourceAnalysis(wb).receive_review(request_id, payload)

    @app.post("/api/alignment")
    def source_alignment(payload: dict):
        from yuecang.application.source_analysis import SourceAnalysis
        return SourceAnalysis(wb).align(**fields(payload, {"book_id", "edition_id", "left_source_id", "right_source_id"},
                                                {"book_id", "edition_id", "left_source_id", "right_source_id"}))

    @app.get("/api/sources/{source_id}/blocks/{block_id}/page-preview")
    def source_page_preview(source_id: str, block_id: str):
        from fastapi.responses import Response
        from yuecang.formats.page_preview import source_page_png
        return Response(source_page_png(wb, source_id, block_id), media_type="image/png")

    @app.get("/api/sources/{source_id}/resources/{sha}")
    def source_resource(source_id: str, sha: str):
        import mimetypes
        source = wb.source(source_id)
        resource = next((r for b in source["blocks"] for r in b.get("resources", []) if r.get("sha256") == sha), None)
        if source["asset_sha"] == sha:
            name = source["name"]
        elif resource:
            name = resource.get("name", "resource.bin")
        else:
            raise DomainError("resource_scope", "资源不属于当前来源", 404)
        path = project.object_path(sha)
        if project.hash_file(path) != sha:
            raise DomainError("corrupt_object", "资源校验失败")
        mime = (resource or {}).get("mime") or mimetypes.guess_type(name)[0]
        inline = mime in {"image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp"}
        return FileResponse(path, filename=Path(name).name, media_type=mime if inline else "application/octet-stream", content_disposition_type="inline" if inline else "attachment")

    @app.post("/api/sources/{source_id}/analyze")
    def source_analyze(source_id: str):
        return wb.analyze(source_id=source_id)

    @app.post("/api/books")
    def book(payload: dict):
        return wb.create_book(**fields(payload, {"title", "author", "language", "edition"}, {"title"}))

    @app.post("/api/originals")
    def original(payload: dict):
        return wb.create_original(**fields(payload, {"title", "author", "language"}, {"title"}))

    @app.post("/api/books/{book_id}/originals")
    def original_for_book(book_id: str, payload: dict):
        return wb.create_original(book_id=book_id, **fields(payload, {"edition_id"}))

    @app.get("/api/books/{book_id}")
    def get_book(book_id: str):
        return project.row("books", book_id)

    @app.get("/api/editions/{edition_id}")
    def get_edition(edition_id: str):
        return project.row("editions", edition_id)

    @app.get("/api/sources/{source_id}/assignments")
    def source_assignments(source_id: str, offset: int = 0, limit: int = 100):
        from yuecang.application.organization import Organization
        return Organization(wb).assignments(source_id, offset=offset, limit=limit)

    @app.patch("/api/assignments/{assignment_id}")
    def change_assignment(assignment_id: str, payload: dict):
        from yuecang.application.organization import Organization
        if not isinstance(payload.get("target"), dict):
            raise DomainError("assignment_target", "更正归属需要明确的图书和版本")
        return Organization(wb).change_assignment(assignment_id, **fields(payload, {"expected", "target"}, {"expected", "target"}))

    @app.delete("/api/assignments/{assignment_id}")
    def remove_assignment(assignment_id: str, payload: dict):
        from yuecang.application.organization import Organization
        return Organization(wb).change_assignment(assignment_id, **fields(payload, {"expected"}, {"expected"}))

    @app.post("/api/assignment-plans")
    def assignment_plan(payload: dict):
        from yuecang.jobs import JobQueue
        fields(payload, {"source_ids"}, {"source_ids"})
        ids = payload["source_ids"]
        if not isinstance(ids, list) or not 1 <= len(ids) <= 20 or any(not isinstance(item, str) or not item for item in ids) or len(set(ids)) != len(ids):
            raise DomainError("assignment_plan_scope", "请选择 1 至 20 份不同来源")
        for source_id in ids:
            project.row("sources", source_id)
        return {"job": JobQueue(project).enqueue("assignment_plan", payload, input_key="assignment-plan:" + uid())}

    @app.get("/api/assignment-plans/{plan_id}")
    def get_assignment_plan(plan_id: str):
        from yuecang.application.organization import Organization
        return Organization(wb).get(plan_id)

    @app.post("/api/assignment-plans/{plan_id}/apply")
    def apply_assignment_plan(plan_id: str, payload: dict):
        from yuecang.application.organization import Organization
        return Organization(wb).apply(plan_id, **fields(payload, {"decisions"}, {"decisions"}))

    @app.post("/api/books/{book_id}/curation-plans")
    def curation_plan(book_id: str, payload: dict):
        from yuecang.jobs import JobQueue
        fields(payload, {"edition_id", "base_source_id", "donor_source_ids", "allow_composite"}, {"edition_id", "base_source_id", "donor_source_ids"})
        if type(payload.get("allow_composite", False)) is not bool:
            raise DomainError("curation_scope", "跨版本整理须明确选择是否允许")
        if any(not isinstance(payload[field], str) or not payload[field] for field in ("edition_id", "base_source_id")):
            raise DomainError("curation_scope", "版本和底本标识不能为空")
        wb._edition(book_id, payload["edition_id"])
        ids = payload["donor_source_ids"]
        if not isinstance(ids, list) or not 1 <= len(ids) <= 4 or any(not isinstance(item, str) or not item for item in ids) or len(set(ids)) != len(ids) or payload["base_source_id"] in ids:
            raise DomainError("curation_scope", "请选择底本及 1 至 4 份不同补充来源")
        for source_id in [payload["base_source_id"], *ids]:
            project.row("sources", source_id)
        return {"job": JobQueue(project).enqueue("curation_plan", {"book_id": book_id, **payload}, input_key="curation-plan:" + uid())}

    @app.get("/api/curation-plans/{plan_id}")
    def get_curation_plan(plan_id: str):
        from yuecang.application.curation import Curation
        return Curation(wb).get(plan_id)

    @app.post("/api/curation-plans/{plan_id}/assemble")
    def assemble_curation(plan_id: str, payload: dict):
        from yuecang.application.curation import Curation
        return Curation(wb).assemble(plan_id, **fields(payload, {"snapshot_sha", "choices", "title"}, {"snapshot_sha", "choices"}))

    @app.post("/api/books/{book_id}/editions")
    def edition(book_id: str, payload: dict):
        return wb.create_edition(book_id, **fields(payload, {"label", "language", "translator"}, {"label"}))

    @app.post("/api/books/{book_id}/analyze")
    def analyze(book_id: str):
        return wb.analyze(book_id=book_id)

    @app.post("/api/assignments")
    def assign(payload: dict):
        return wb.assign(**fields(payload, {"book_id", "edition_id", "spans"}, {"book_id", "spans"}))

    @app.post("/api/dispositions")
    def dispose(payload: dict):
        return wb.dispose(**fields(payload, {"source_id", "block_id", "start", "end", "kind", "reason"}, {"source_id", "block_id", "start", "end", "kind"}))

    @app.post("/api/books/{book_id}/assemble")
    def assemble(book_id: str, payload: dict):
        return wb.assemble(book_id, **fields(payload, {"selections", "edition_id", "title", "allow_composite"}, {"selections"}))

    @app.get("/api/revisions/{revision_id}")
    def revision(revision_id: str, summary: bool = False, capabilities: bool = False):
        result = wb.revision(revision_id, summary=summary)
        if capabilities and not summary:
            from yuecang.application.structure import with_structure_capabilities
            return with_structure_capabilities(result)
        return result

    @app.get("/api/revisions/{revision_id}/blocks/{block_id}/sources")
    def revision_block_sources(revision_id: str, block_id: str, start: int | None = None,
                               end: int | None = None, offset: int = 0):
        from yuecang.application.source_witnesses import source_witnesses
        return source_witnesses(wb, revision_id, block_id, start, end, offset=offset)

    @app.get("/api/sources/{source_id}/blocks/{block_id}/excerpt")
    def original_excerpt(source_id: str, block_id: str):
        from yuecang.application.source_witnesses import original_excerpt
        return original_excerpt(wb, source_id, block_id)

    @app.get("/api/revisions/{revision_id}/source-locations/{source_id}/{block_id}")
    def reverse_source_locations(revision_id: str, source_id: str, block_id: str, start: int | None = None,
                                 end: int | None = None, page: bool = False, cursor: int = 0, skip: int = 0):
        from yuecang.application.source_witnesses import manuscript_locations
        return manuscript_locations(wb, revision_id, source_id, block_id, start, end,
                                    page=page, cursor=cursor, skip=skip)

    @app.get("/api/branches/{branch_id}")
    def get_branch(branch_id: str):
        return project.row("branches", branch_id)

    @app.post("/api/branches/{branch_id}/edits")
    def edit(branch_id: str, payload: dict, compact: bool = False):
        return wb.edit(branch_id, compact=compact, **fields(payload, {"expected_revision_id", "operations", "auto_polish"}, {"expected_revision_id", "operations"}))

    @app.post("/api/branches/{branch_id}/replace-matches")
    def checked_replacements(branch_id: str, payload: dict, compact: bool = False):
        from yuecang.application.find_replace import replace_matches
        keys = {"expected_revision_id", "query", "replacement", "matches"}
        fields(payload, keys, {"expected_revision_id", "matches"})
        if "replacement" in payload and not isinstance(payload["replacement"], str):
            raise DomainError("replace_text", "替换结果必须为文字")
        return replace_matches(wb, branch_id, compact=compact, **payload)

    @app.post("/api/branches/{branch_id}/structure")
    def structure(branch_id: str, payload: dict, compact: bool = False):
        fields(payload, {"expected_revision_id", "operation", "auto_polish"}, {"expected_revision_id", "operation"})
        return wb.edit_structure(branch_id, payload["expected_revision_id"], payload["operation"], compact=compact, auto_polish=payload.get("auto_polish"))

    @app.post("/api/branches/{branch_id}/select")
    def select(branch_id: str, payload: dict):
        return wb.select_revision(branch_id, **fields(payload, {"expected_revision_id", "revision_id"}, {"expected_revision_id", "revision_id"}))

    @app.get("/api/branches/{branch_id}/timeline")
    def timeline(branch_id: str, offset: int = 0, limit: int = 20):
        from yuecang.application.history import revision_timeline
        return revision_timeline(wb, branch_id, offset, limit)

    @app.get("/api/branches/{branch_id}/checkpoints")
    def checkpoints(branch_id: str, offset: int = 0, limit: int = 30):
        from yuecang.application.history import list_checkpoints
        return list_checkpoints(wb, branch_id, offset, limit)

    @app.post("/api/branches/{branch_id}/checkpoints")
    def save_checkpoint(branch_id: str, payload: dict):
        from yuecang.application.history import create_checkpoint
        keys = {"expected_revision_id", "name"}
        return create_checkpoint(wb, branch_id, **fields(payload, keys, keys))

    @app.get("/api/revisions/{revision_id}/removed-blocks")
    def removed_history_blocks(revision_id: str, offset: int = 0, limit: int = 20):
        from yuecang.application.history import removed_blocks
        return removed_blocks(wb, revision_id, offset, limit)

    @app.get("/api/revisions/{revision_id}/removed-blocks/{removal_id}")
    def preview_removed_history_block(revision_id: str, removal_id: str):
        from yuecang.application.history import removed_block_preview
        return removed_block_preview(wb, revision_id, removal_id)

    @app.post("/api/branches/{branch_id}/reinsert-block")
    def reinsert_removed_block(branch_id: str, payload: dict):
        from yuecang.application.history import reinsert_block
        keys = {"expected_revision_id", "removal_id", "before_block_id"}
        return reinsert_block(wb, branch_id, **fields(payload, keys, keys))

    @app.get("/api/revisions/{revision_id}/changed-blocks")
    def changed_history_blocks(revision_id: str, ancestor_revision_id: str, offset: int = 0, limit: int = 20):
        from yuecang.application.history import changed_blocks
        return changed_blocks(wb, revision_id, ancestor_revision_id, offset, limit)

    @app.get("/api/revisions/{revision_id}/blocks/{block_id}/history")
    def history_block(revision_id: str, block_id: str, ancestor_revision_id: str, include_current: bool = False):
        from yuecang.application.history import compare_block
        return compare_block(wb, revision_id, block_id, ancestor_revision_id, include_current=include_current)

    @app.post("/api/branches/{branch_id}/restore-block")
    def restore_history_block(branch_id: str, payload: dict):
        from yuecang.application.history import restore_block
        keys = {"expected_revision_id", "block_id", "ancestor_revision_id"}
        return restore_block(wb, branch_id, **fields(payload, keys, keys))

    @app.post("/api/revisions/{revision_id}/finalize")
    def finalize(revision_id: str):
        return wb.finalize(revision_id)

    @app.post("/api/revisions/{revision_id}/fork")
    def fork(revision_id: str, payload: dict):
        from yuecang.application.merge import fork_revision
        fields(payload, {"name"}, {"name"})
        return fork_revision(wb, revision_id, payload["name"])

    @app.post("/api/branches/{branch_id}/merge")
    def merge(branch_id: str, payload: dict):
        from yuecang.application.merge import merge_branch
        return merge_branch(wb, branch_id, **fields(payload, {"expected_revision_id", "other_revision_id", "resolutions"}, {"expected_revision_id", "other_revision_id"}))

    @app.post("/api/branches/{branch_id}/metadata")
    def metadata(branch_id: str, payload: dict):
        from yuecang.application.merge import edit_metadata
        fields(payload, {"expected_revision_id", "metadata"}, {"expected_revision_id", "metadata"})
        return edit_metadata(wb, branch_id, payload["expected_revision_id"], payload["metadata"])

    @app.post("/api/revisions/{revision_id}/review")
    def review_create(revision_id: str, payload: dict):
        from yuecang.jobs import JobQueue
        result = review.create(revision_id, **fields(payload, {"provider", "instruction", "branch_id", "mode", "ranges", "chapter_id"}))
        if result["provider"] == "http":
            result["jobs"] = [JobQueue(project).enqueue("review", {"request_id": request_id}, input_key="review:" + request_id)
                              for request_id in result["request_ids"]]
            result["job"] = result["jobs"][0]
        return result

    @app.get("/api/revisions/{revision_id}/review-progress")
    def editorial_progress(revision_id: str, branch_id: str | None = None, mode: str | None = None):
        from yuecang.application.review_progress import review_progress
        return review_progress(wb, revision_id, branch_id, mode)

    @app.get("/api/proposals/{proposal_id}/detail")
    def proposal_detail(proposal_id: str):
        return review.detail(proposal_id)

    @app.get("/api/review-requests/{request_id}")
    def review_get(request_id: str):
        return review.get(request_id)

    @app.post("/api/review-requests/{request_id}/response")
    def review_receive(request_id: str, payload: dict):
        return review.receive(request_id, payload.get("response", payload))

    @app.get("/api/revisions/{revision_id}/writing-suggestions")
    def paragraph_suggestions(revision_id: str, branch_id: str, block_ids: str, offset: int = 0, limit: int = 40):
        from yuecang.application.proposal_positions import writing_suggestions
        return writing_suggestions(wb, branch_id, revision_id, block_ids.split(","), offset, limit)

    @app.post("/api/proposals/{proposal_id}/decide")
    def decide(proposal_id: str, payload: dict, compact: bool = False):
        return review.decide(proposal_id, compact=compact, **fields(payload, {"decision", "replacement", "separator", "expected_revision_id"}, {"decision"}))

    @app.post("/api/compare")
    def compare(payload: dict):
        return wb.compare(**fields(payload, {"left_source_id", "right_source_id"}, {"left_source_id", "right_source_id"}))

    @app.get("/api/revisions/{revision_id}/editorial-records")
    def editorial_records(revision_id: str, branch_id: str, note_state: str | None = None, scope: str = "all",
                          search: str = "", offset: int = 0, limit: int = 20):
        from yuecang.application.editorial_checks import editorial_records
        return editorial_records(wb, revision_id, branch_id, note_state, scope, search, offset, limit)

    @app.post("/api/branches/{branch_id}/reading-notes")
    def create_note(branch_id: str, payload: dict):
        from yuecang.application.editorial_checks import add_note
        keys = {"expected_revision_id", "block_id", "start", "end", "body"}
        return add_note(wb, branch_id, **fields(payload, keys, keys))

    @app.post("/api/branches/{branch_id}/reading-notes/{note_id}")
    def update_note(branch_id: str, note_id: str, payload: dict):
        from yuecang.application.editorial_checks import set_note_state
        keys = {"expected_revision_id", "state"}
        return set_note_state(wb, branch_id, note_id=note_id, **fields(payload, keys, keys))

    @app.post("/api/branches/{branch_id}/terms")
    def create_term(branch_id: str, payload: dict):
        from yuecang.application.editorial_checks import add_term
        return add_term(wb, branch_id, **fields(payload, {"expected_revision_id", "spelling", "preferred"}, {"expected_revision_id", "spelling"}))

    @app.post("/api/branches/{branch_id}/terms/{term_id}/remove")
    def remove_term(branch_id: str, term_id: str, payload: dict):
        from yuecang.application.editorial_checks import remove_term
        return remove_term(wb, branch_id, term_id=term_id, **fields(payload, {"expected_revision_id"}, {"expected_revision_id"}))

    @app.get("/api/revisions/{revision_id}/export-checks")
    def export_checks(revision_id: str, format: str = "markdown", offset: int = 0, category: str = ""):
        from yuecang.application.editorial_checks import quality_report
        return quality_report(wb, revision_id, format, offset, category)

    @app.post("/api/exports")
    def export(payload: dict):
        from yuecang.jobs import JobQueue
        fields(payload, {"revision_id", "format", "allow_draft"}, {"revision_id"})
        return {"job": JobQueue(project).enqueue("export", payload)}

    @app.get("/api/exports/{export_id}/download")
    def download(export_id: str):
        from yuecang.export import verify_export
        row = project.row("exports", export_id)
        base = (project.root / row["path"]).resolve()
        if not base.is_relative_to(project.root / "exports"):
            raise DomainError("export_path", "导出文件路径异常")
        manifest = verify_export(base)
        if manifest["revision_id"] != row["revision_id"]:
            raise DomainError("export_identity", "导出文件与登记修订不一致")
        filename = {"markdown": "book.md", "md": "book.md", "txt": "book.txt", "epub": "book.epub"}.get(row["format"])
        if filename is None:
            raise DomainError("export_format", "未知导出格式")
        path = base / filename
        return FileResponse(path, filename=path.name)

    @app.post("/api/jobs/{job_id}/{action}")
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

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        from yuecang.jobs import JobQueue
        value = JobQueue(project).get(job_id)
        value.pop("token", None)
        value.pop("payload", None)
        value.pop("checkpoint", None)
        return value

    @app.post("/api/settings")
    def settings(payload: dict):
        return project.save_settings(payload)

    @app.post("/api/maintenance/backup")
    def backup():
        from yuecang.jobs import JobQueue
        return {"job": JobQueue(project).enqueue("backup", {}, input_key="backup:" + uid())}

    @app.post("/api/maintenance/cache")
    def cache():
        from yuecang.storage.maintenance import cleanup_cache
        return cleanup_cache(project, apply=True)

    @app.get("/api/{collection}")
    def collection(collection: str, offset: int = 0, limit: int = 100, search: str = "", source_id: str | None = None,
                   book_id: str | None = None, edition_id: str | None = None, kind: str | None = None, state: str | None = None,
                   request_id: str | None = None):
        return wb.list_page(collection, offset=offset, limit=limit, search=search, source_id=source_id,
                            book_id=book_id, edition_id=edition_id, kind=kind, state=state, request_id=request_id)

    from yuecang.application.revision_pages import revision_pages_router
    app.include_router(revision_pages_router(wb))

    dist = Path(__file__).parent / "web" / "dist"
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True), name="workbench")
    else:
        @app.get("/")
        def missing_frontend():
            return JSONResponse({"error": {"code": "frontend_missing", "message": "尚未构建管理界面，请按开发文档构建"}}, 503)
    return app
