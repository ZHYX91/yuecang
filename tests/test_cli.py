"""Exercise the desktop entry point with real listeners and a persistent page feed."""
import os
import signal
import socket
import subprocess
import sys
import threading
import time

import httpx
import pytest
import uvicorn

from yuecang import api, cli


def without_worker(monkeypatch):
    create = api.create_app
    monkeypatch.setattr(api, "create_app", lambda root: create(root, start_worker=False))


def test_browser_opens_only_after_its_actual_listener_is_ready(tmp_path, monkeypatch):
    without_worker(monkeypatch)
    run = uvicorn.Server.run
    server = None
    outcomes = []

    def record_server(instance):
        nonlocal server
        server = instance
        return run(instance)

    def open_browser(url):
        try:
            with httpx.Client(trust_env=False, timeout=5) as client:
                response = client.get(url + "/api/session")
            outcomes.append(response.status_code)
        except Exception as exc:
            outcomes.append(type(exc).__name__)
        finally:
            server.should_exit = True

    monkeypatch.setattr(uvicorn.Server, "run", record_server)
    monkeypatch.setattr(cli.webbrowser, "open", open_browser)
    assert cli.main(["--project", str(tmp_path / "library"), "serve", "--port", "0"]) == 0
    assert outcomes == [200]


def test_failed_bind_never_opens_another_services_page(tmp_path, monkeypatch):
    without_worker(monkeypatch)
    opened = threading.Event()
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: opened.set())
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        port = occupied.getsockname()[1]
        with pytest.raises(SystemExit) as failed:
            cli.main(["--project", str(tmp_path / "library"), "serve", "--port", str(port)])
        assert failed.value.code != 0
        assert not opened.wait(1.2)


def test_console_shutdown_closes_the_server_with_a_workbench_event_feed_open(tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    log = tmp_path / "server.log"
    command = [sys.executable, "-m", "yuecang", "--project", str(tmp_path / "library"),
               "serve", "--port", str(port), "--no-browser"]
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    with log.open("w") as output:
        process = subprocess.Popen(command, stdout=output, stderr=output, creationflags=flags)
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=5, trust_env=False) as client:
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    assert process.poll() is None, log.read_text()
                    try:
                        if client.get("/api/session").status_code == 200:
                            break
                    except httpx.ConnectError:
                        pass
                    time.sleep(.05)
                else:
                    pytest.fail("Server startup timed out: " + log.read_text())
                with client.stream("GET", "/api/events") as response:
                    assert response.status_code == 200
                    lines = response.iter_lines()
                    assert next(lines) == ": heartbeat"
                    process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
                    code = process.wait(timeout=10)
                    # Uvicorn re-raises Ctrl+Break after graceful Windows shutdown.
                    if os.name != "nt":
                        assert code == 0
            assert "Application shutdown complete" in log.read_text()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
