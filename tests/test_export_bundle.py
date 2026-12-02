import asyncio
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from starlette.requests import ClientDisconnect

from test_formats import make_epub
from test_workbench import library
from yuecang.api import create_app
from yuecang.application.service import Workbench
from yuecang.http_api.export_bundle import export_bundle_response


def assert_no_download_scratch(project):
    with project.connect() as db:
        assert db.execute("SELECT count(*) FROM reservations").fetchone()[0] == 0
    assert not list((project.root / "tmp").iterdir())


def test_export_bundle_keeps_markdown_resources_and_exact_sidecars(tmp_path):
    wb = Workbench(tmp_path / "project")
    original = make_epub(tmp_path / "book.epub")
    imported = wb.import_file(original)
    source = wb.source(imported["source_id"])
    book = wb.create_book("合成教材")
    draft = wb.assemble(book["id"], [{"source_id": source["id"], "block_id": block["id"]} for block in source["blocks"]])
    exported = wb.export(draft["revision_id"], "markdown", allow_draft=True)
    output = Path(exported["report"]["destination"])
    expected = {path.relative_to(output).as_posix(): path.read_bytes() for path in output.rglob("*") if path.is_file()}
    assert {"book.md", "issues.json", "revision.json", "manifest.json"} <= expected.keys()
    image = next(name for name in expected if name.startswith("resources/") and name.endswith(".png"))
    assert image.encode("utf-8") in expected["book.md"]

    client = TestClient(create_app(wb.project.root, start_worker=False))
    url = f"/api/exports/{exported['export_id']}"
    assert client.get(f"{url}/bundle").status_code == 403
    client.get("/api/session").raise_for_status()
    response = client.get(f"{url}/bundle")
    response.raise_for_status()
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["content-disposition"].startswith('attachment; filename="yuecang-markdown')
    assert int(response.headers["content-length"]) == len(response.content)
    with ZipFile(BytesIO(response.content)) as archive:
        assert archive.testzip() is None
        assert {name: archive.read(name) for name in archive.namelist()} == expected
    assert client.get(f"{url}/download").content == expected["book.md"]
    assert_no_download_scratch(wb.project)


def test_bundle_rejects_tamper_and_respects_space_budget(library):
    wb, _, _, draft = library
    exported = wb.export(draft["revision_id"], "txt", allow_draft=True)
    primary = Path(exported["report"]["output_path"])
    client = TestClient(create_app(wb.project.root, start_worker=False))
    client.get("/api/session").raise_for_status()
    url = f"/api/exports/{exported['export_id']}/bundle"

    wb.project.save_settings({"storage": {"temporary_bytes": 1}})
    low_space = client.get(url)
    assert low_space.status_code == 507
    assert low_space.json()["error"]["code"] == "space_budget"
    primary.write_bytes(b"changed synthetic export")
    tampered = client.get(url)
    assert tampered.status_code == 409
    assert tampered.json()["error"]["code"] == "export_invalid"
    assert_no_download_scratch(wb.project)


def test_disconnected_bundle_closes_spool_and_releases_reservation(library):
    wb, _, _, draft = library
    exported = wb.export(draft["revision_id"], "txt", allow_draft=True)
    response = export_bundle_response(wb.project, exported["export_id"])

    async def receive():
        raise AssertionError("ASGI 2.4 detects disconnects on send")

    async def send(message):
        if message["type"] == "http.response.body":
            raise OSError("synthetic client disconnect")

    with pytest.raises(ClientDisconnect):
        asyncio.run(response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send))
    assert_no_download_scratch(wb.project)
