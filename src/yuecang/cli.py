from __future__ import annotations

import argparse
import asyncio
import json
import logging
import multiprocessing
import os
from pathlib import Path
import socket
import threading
import webbrowser

from yuecang.storage.project import DomainError, Project


def default_project():
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "YueCang" / "Library"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "yuecang" / "library"


def serve_project(project, port, *, open_browser):
    import uvicorn
    from yuecang.api import create_app

    class WorkbenchServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets)
            if self.started:
                logging.getLogger("uvicorn.error").info("Uvicorn running on %s (Press CTRL+C to quit)", url)
                if open_browser:
                    threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()

        async def shutdown(self, sockets=None):
            # Close persistent event feeds before waiting for active responses.
            app.state.stopping = True
            await super().shutdown(sockets)

    host = "127.0.0.1"
    # Acquire the loopback port before opening or upgrading a library or
    # starting its worker. Uvicorn takes over the same socket without a gap.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        option = socket.SO_EXCLUSIVEADDRUSE if os.name == "nt" else socket.SO_REUSEADDR
        listener.setsockopt(socket.SOL_SOCKET, option, 1)
        listener.bind((host, port))
        url = f"http://{host}:{listener.getsockname()[1]}"
        app = create_app(project)
        server = WorkbenchServer(uvicorn.Config(
            app, host=host, port=port, access_log=False, timeout_graceful_shutdown=5,
        ))
        try:
            if os.name == "nt":
                # CPython 3.12's Proactor can leave a reset client attached
                # to the listener, preventing the worker's lifespan shutdown.
                with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                    runner.run(server.serve(sockets=[listener]))
            else:
                server.run(sockets=[listener])
        except KeyboardInterrupt:
            pass
        return 0 if server.started else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="阅藏：本地图书整理工作台")
    parser.add_argument("--project", type=Path, default=default_project(), help="独立书库目录")
    sub = parser.add_subparsers(dest="command")
    serve = sub.add_parser("serve", help="启动本地管理界面")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--no-browser", action="store_true")
    sub.add_parser("init", help="创建空书库")
    sub.add_parser("verify", help="验证数据库、对象和来源")
    sub.add_parser("backup", help="生成独立备份")
    restore = sub.add_parser("restore", help="恢复到新的空目录")
    restore.add_argument("snapshot", type=Path)
    sub.add_parser("cache", help="清理可重建临时对象")
    args = parser.parse_args(argv)
    try:
        if args.command in {None, "serve"}:
            port = getattr(args, "port", 8765)
            if not 0 <= port <= 65535:
                parser.error("--port 必须介于 0 和 65535 之间")
            return serve_project(args.project, port, open_browser=not getattr(args, "no_browser", False))
        from yuecang.storage import maintenance
        if args.command == "restore":
            result = maintenance.restore_project(args.snapshot, args.project)
        elif args.command == "verify":
            result = maintenance.verify_project(args.project)
        else:
            project = Project(args.project)
            result = {"project": str(project.root)} if args.command == "init" else {
                "backup": maintenance.backup_project,
                "cache": lambda p: maintenance.cleanup_cache(p, apply=True),
            }[args.command](project)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (DomainError, OSError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
