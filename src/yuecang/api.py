from __future__ import annotations

import asyncio
import contextlib
import multiprocessing
import secrets
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from yuecang.application.service import Workbench
from yuecang.http_api.editor import editor_router
from yuecang.http_api.library import library_router
from yuecang.http_api.operations import operations_router
from yuecang.http_api.uploads import uploads_router
from yuecang.storage.project import DomainError, digest


def is_local_host(host):
    try:
        parsed = urlsplit(f"http://{host}")
        return (parsed.netloc == host and parsed.username is None
                and parsed.hostname in {"127.0.0.1", "localhost", "::1", "testserver"}
                and (parsed.port is None or 0 < parsed.port <= 65535))
    except ValueError:
        return False


def create_app(project_root, *, start_worker=True):
    wb = Workbench(project_root)
    project = wb.project
    project_key = digest([project.meta("project_id"), str(project.root)])
    sessions = {}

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

    @app.exception_handler(DomainError)
    async def domain_error(request, exc):
        return JSONResponse({"error": {"code": exc.code, "message": str(exc), "details": exc.details}}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        # Validation errors can contain the rejected value, including credentials.
        return JSONResponse({"error": {"code": "request_format", "message": "请求参数格式无效"}}, status_code=422)

    @app.middleware("http")
    async def local_guard(request, call_next):
        hosts = request.headers.getlist("host")
        if len(hosts) != 1 or not is_local_host(hosts[0]):
            return JSONResponse({"error": {"code": "host", "message": "仅接受本机访问"}}, 403)
        origin = request.headers.get("origin")
        if origin and origin != f"{request.url.scheme}://{hosts[0]}":
            return JSONResponse({"error": {"code": "origin", "message": "拒绝跨站访问"}}, 403)
        if request.url.path.startswith("/api/") and request.url.path != "/api/session":
            token = sessions.get(request.cookies.get("yuecang-session", ""))
            supplied = request.headers.get("X-Yuecang-CSRF", "")
            if not token or (request.method not in {"GET", "HEAD"}
                             and (not supplied.isascii() or not secrets.compare_digest(supplied, token))):
                return JSONResponse({"error": {"code": "session", "message": "请重新打开阅藏页面"}}, 403)
        response = await call_next(request)
        response.headers.update({"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store", "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; frame-src 'none'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"})
        return response

    @app.get("/api/session")
    async def session(request: Request):
        current = request.cookies.get("yuecang-session")
        if current in sessions:
            token = sessions[current]
        else:
            current, token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            if len(sessions) >= 100:
                sessions.pop(next(iter(sessions)))
            sessions[current] = token
        response = JSONResponse({"csrf_token": token, "project_key": project_key})
        response.set_cookie("yuecang-session", current, httponly=True, samesite="strict")
        return response

    app.include_router(uploads_router(project))
    app.include_router(library_router(wb))
    app.include_router(editor_router(wb))
    app.include_router(operations_router(wb))

    dist = Path(__file__).parent / "web" / "dist"
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True), name="workbench")
    else:
        @app.get("/")
        def missing_frontend():
            return JSONResponse({"error": {"code": "frontend_missing", "message": "尚未构建管理界面，请按开发文档构建"}}, 503)
    return app
