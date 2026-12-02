"""Exercise an installed wheel or portable Python from outside the source checkout."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import time
import zipfile

import httpx

REPOSITORY = Path(__file__).resolve().parents[1]


def run_python(python, arguments, directory):
    result = subprocess.run([str(python), "-I", "-B", "-X", "utf8", *arguments], cwd=directory,
                            capture_output=True, text=True, encoding="utf-8", timeout=120, check=True)
    return json.loads(result.stdout)


@contextmanager
def server(python, project, directory):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    log = directory / (project.name + "-server.log")
    command = [str(python), "-I", "-B", "-X", "utf8", "-m", "yuecang", "--project", str(project),
               "serve", "--port", str(port), "--no-browser"]
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    with log.open("w", encoding="utf-8") as output:
        process = subprocess.Popen(command, cwd=directory, stdout=output, stderr=output, creationflags=flags)
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=15, trust_env=False) as client:
                deadline = time.monotonic() + 60
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError(log.read_text(encoding="utf-8"))
                    try:
                        session = client.get("/api/session")
                        if session.is_success:
                            break
                    except httpx.ConnectError:
                        pass
                    time.sleep(.1)
                else:
                    raise TimeoutError("Installed application did not start")
                client.headers["X-Yuecang-CSRF"] = session.json()["csrf_token"]
                yield client
                # Keep a real workbench connection open during console shutdown.
                with client.stream("GET", "/api/events") as response:
                    response.raise_for_status()
                    # An edited library replays events before its first heartbeat.
                    assert next(response.iter_lines()), "The event stream did not become active"
                    process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
                    code = process.wait(timeout=15)
                    if os.name != "nt":
                        assert code == 0, log.read_text(encoding="utf-8")
                assert "Application shutdown complete" in log.read_text(encoding="utf-8")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)


def get_json(client, path):
    response = client.get(path)
    response.raise_for_status()
    return response.json()


def post_json(client, path, payload=None):
    response = client.post(path, json=payload or {})
    response.raise_for_status()
    return response.json()


def job_result(client, job):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        current = get_json(client, "/api/jobs/" + job["id"])
        if current["state"] == "succeeded":
            return current["result"]
        if current["state"] in {"failed", "needs_attention", "cancelled", "paused"}:
            raise RuntimeError(f"Release smoke job failed: {current['kind']} {current.get('error')}")
        time.sleep(.1)
    raise TimeoutError("Release smoke job did not finish")


def load_browser_scenario(name):
    spec = importlib.util.spec_from_file_location(name, REPOSITORY / "tests/ui" / f"{name}.py")
    acceptance = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(acceptance)
    return acceptance


def browser_acceptance(client, executable):
    from playwright.sync_api import sync_playwright

    original = load_browser_scenario("original_writing_acceptance")
    guided = load_browser_scenario("guided_acceptance")
    url = str(client.base_url).rstrip("/")
    with sync_playwright() as playwright:
        options = {} if executable == "auto" else {"executable_path": executable}
        with playwright.chromium.launch(**options) as browser:
            with original.local_model() as provider:
                page = browser.new_page()
                original.exercise(page, url, provider)
                page.close()
            guided.exercise_mixed_source(browser.new_page(), url)


def exercise(client):
    index = client.get("/")
    index.raise_for_status()
    assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', index.text)
    assert assets, "The installed package is missing the workbench frontend"
    for path in assets:
        asset = client.get(path)
        asset.raise_for_status()
        assert asset.content and "text/html" not in asset.headers.get("content-type", "")
    notices = client.get("/THIRD-PARTY-NOTICES.txt")
    notices.raise_for_status()
    assert notices.content.strip() and "text/plain" in notices.headers.get("content-type", "")
    body = "包内启动、编辑和恢复验收。🌧\n\n这一段用于校验文字与导出。"
    response = client.post("/api/imports", files={"files": ("synthetic.txt", body.encode("utf-8"), "text/plain")})
    response.raise_for_status()
    imported = job_result(client, response.json()["jobs"][0])
    source = get_json(client, "/api/sources/" + imported["source_id"])
    frozen = [(block["id"], block["text"]) for block in source["blocks"]]
    book = post_json(client, "/api/books", {"title": "发布验收合成稿", "author": "合成作者"})
    selected = [{"source_id": source["id"], "block_id": block["id"], "start": 0, "end": len(block["text"])}
                for block in source["blocks"]]
    post_json(client, "/api/assignments", {"book_id": book["id"], "spans": selected})
    assembled = post_json(client, "/api/books/" + book["id"] + "/assemble", {"selections": selected})
    revision = get_json(client, "/api/revisions/" + assembled["revision_id"])
    block = revision["blocks"][0]
    updated = block["text"] + " 新修订保留原稿。"
    saved = post_json(client, "/api/branches/" + assembled["branch_id"] + "/edits?compact=true", {
        "expected_revision_id": revision["id"], "operations": [{"block_id": block["id"], "text": updated}]})
    current = get_json(client, "/api/revisions/" + saved["revision_id"])
    assert get_json(client, "/api/revisions/" + revision["id"])["blocks"][0]["text"] == block["text"]
    assert [(b["id"], b["text"]) for b in get_json(client, "/api/sources/" + source["id"])["blocks"]] == frozen
    post_json(client, "/api/revisions/" + current["id"] + "/finalize")
    expected = "\n\n".join(block["text"] for block in current["blocks"])
    exports = {}
    for format in ("txt", "markdown", "epub"):
        job = post_json(client, "/api/exports", {"revision_id": current["id"], "format": format})["job"]
        exported = job_result(client, job)
        downloaded = client.get("/api/exports/" + exported["export_id"] + "/download")
        downloaded.raise_for_status()
        if format == "txt":
            assert downloaded.content.decode("utf-8") == expected
        elif format == "epub":
            with zipfile.ZipFile(io.BytesIO(downloaded.content)) as archive:
                assert archive.read("mimetype") == b"application/epub+zip"
                assert archive.testzip() is None
                assert updated in archive.read("OEBPS/content.xhtml").decode("utf-8")
        else:
            assert updated in downloaded.content.decode("utf-8")
        exports[format] = (exported["export_id"], downloaded.content)
    return {"revision_id": current["id"], "document_sha": current["document_sha"],
            "exports": exports}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", type=Path, required=True, help="Python inside the installed candidate")
    parser.add_argument("--work-dir", type=Path, required=True, help="New disposable directory outside the checkout")
    parser.add_argument("--browser", help="Chromium executable or auto for Playwright's installed browser")
    options = parser.parse_args()
    python, directory = options.python.absolute(), options.work_dir.resolve()
    if directory.is_relative_to(REPOSITORY) or directory.exists():
        parser.error("--work-dir must be new and outside the checkout")
    directory.mkdir(parents=True)
    identity = run_python(python, ["-c", """import json,sys,importlib.metadata
from pathlib import Path
import yuecang,fastapi,httpx,uvicorn,lxml.etree,markdown_it,pypdf,PIL.Image,pypdfium2
print(json.dumps({"version":importlib.metadata.version("yuecang"),
                  "module":str(Path(yuecang.__file__).resolve()),"python":sys.version}))"""], directory)
    assert not Path(identity["module"]).is_relative_to(REPOSITORY), "Smoke must run installed code"
    project = directory / "library"
    with server(python, project, directory) as client:
        if options.browser:
            browser_acceptance(client, options.browser)
        expected = exercise(client)
    verified = run_python(python, ["-m", "yuecang", "--project", str(project), "verify"], directory)
    assert verified["ok"]
    snapshot = run_python(python, ["-m", "yuecang", "--project", str(project), "backup"], directory)
    restored = directory / "restored"
    run_python(python, ["-m", "yuecang", "--project", str(restored), "restore", snapshot["path"]], directory)
    assert run_python(python, ["-m", "yuecang", "--project", str(restored), "verify"], directory)["ok"]
    with server(python, restored, directory) as client:
        revision = get_json(client, "/api/revisions/" + expected["revision_id"])
        assert revision["document_sha"] == expected["document_sha"]
        for format, (export_id, content) in expected["exports"].items():
            downloaded = client.get("/api/exports/" + export_id + "/download")
            downloaded.raise_for_status()
            assert downloaded.content == content, f"Restored {format} bytes differ from the original export"
    report = {"ok": True, "installed": identity, "browser_writing": bool(options.browser),
              "checks": ["frontend", "frontend_notices", "native_imports", "queued_import", "edit", "frozen_source",
                         "finalize", "txt", "markdown", "epub", "console_shutdown", "backup", "restore",
                         "restored_export_bytes"]}
    if options.browser:
        report["checks"].append("mixed_source_distinct_books_selected_draft_and_witness")
    (directory / "smoke-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
