from fastapi.testclient import TestClient
from yuecang.api import create_app
from yuecang.application.merge import fork_revision


def test_branch_notes_and_shared_terms_only_change_editorial_records(tmp_path):
    app = create_app(tmp_path / "library", start_worker=False)
    wb = app.state.workbench
    client = TestClient(app)
    client.headers["X-Yuecang-CSRF"] = client.get("/api/session").json()["csrf_token"]
    path = tmp_path / "notes.txt"
    path.write_text("第一章 甲\n😀通塟，通塟名。\n😀通塟，通塟名。\n第二章 乙", encoding="utf-8")
    source = wb.source(wb.import_file(path, txt_layout="lines")["source_id"])
    book = wb.create_book("检核")
    draft = wb.assemble(book["id"], [{"source_id":source["id"], "block_id":b["id"]} for b in source["blocks"]])
    base, branch = draft["revision_id"], draft["branch_id"]
    block = draft["revision"]["blocks"][1]
    branch_path = f"/api/branches/{branch}"
    def write(path, **payload):
        return client.post(branch_path + path, json={"expected_revision_id":base, **payload})
    def report(rev):
        result = client.get(f"/api/revisions/{rev}/export-checks", params={"format":"txt"})
        assert result.is_success, result.text
        return result.json()
    before = wb.revision(base)
    note = write("/reading-notes", block_id=block["id"], start=1, end=3, body="核对底本此处字形")
    assert note.status_code == 200, note.text
    nid = note.json()["id"]
    assert write("/reading-notes", block_id=block["id"], start=-1, end=3, body="越界").status_code == 400
    assert write("/terms", spelling="塟", preferred="葬").status_code == 200
    assert write("/terms", spelling="塟", preferred="葬").status_code == 409
    assert write("/terms", spelling="通塟名").status_code == 200
    report_before = report(base)
    assert report_before["counts"] == {"duplicate":1, "empty_chapter":1, "note":1, "term":2}
    assert [item["start"] for item in report_before["items"] if item["code"] == "term"] == [2,2]
    notes = client.get(f"/api/revisions/{base}/editorial-records", params={"branch_id":branch}).json()["notes"]
    assert notes[0]["anchors"] == [{"source_id":source["id"], "block_id":source["blocks"][1]["id"],
                                     "start":1,"end":3,"role":"copy"}]
    assert before == wb.revision(base)
    other = fork_revision(wb, base, "不同读法")
    assert client.post(f"/api/branches/{other['id']}/reading-notes/{nid}", json={"expected_revision_id":base,"state":"resolved"}).status_code == 404
    assert len(client.get(f"/api/revisions/{base}/editorial-records", params={"branch_id":other["id"]}).json()["terms"]) == 2
    revised = wb.edit(branch, base, [{"block_id":block["id"], "start":1, "end":2, "text":"经"}])["revision_id"]
    assert write("/terms", spelling="过期").status_code == 409
    assert write("/reading-notes/" + nid, state="resolved").status_code == 409
    assert report(revised)["counts"]["note"] == 1
    assert write("/reading-notes/" + nid, expected_revision_id=revised, state="resolved").is_success
    assert "note" not in report(revised)["counts"]
    assert write("/reading-notes/" + nid, expected_revision_id=revised, state="open").is_success
    assert report(revised)["counts"]["note"] == 1
    assert client.get(f"/api/revisions/{base}/export-checks", params={"format":"other"}).status_code == 400
    wb.validate_revision(wb.revision(revised))


def test_export_check_pages_report_whole_document_and_explicit_resources(tmp_path):
    from yuecang.application.editorial_checks import quality_report
    app = create_app(tmp_path / "library", start_worker=False)
    wb = app.state.workbench
    path = tmp_path / "many.txt"
    path.write_text("同文。\n" * 67, encoding="utf-8")
    src = wb.source(wb.import_file(path, txt_layout="lines")["source_id"])
    draft = wb.assemble(wb.create_book("分页")["id"], [{"source_id":src["id"],"block_id":b["id"]} for b in src["blocks"]])
    first = quality_report(wb, draft["revision_id"], "epub")
    rest = quality_report(wb, draft["revision_id"], "epub", 50)
    assert len(first["items"]) == 50 and first["total"] == rest["total"] == 66
    assert [item["number"] for item in rest["items"]] == list(range(52, 68))


def test_markdown_native_table_survives_markdown_export_without_downgrade(tmp_path):
    from yuecang.application.editorial_checks import quality_report
    wb = create_app(tmp_path / "library", start_worker=False).state.workbench
    path = tmp_path / "table.md"
    path.write_text("| 原字 | 校字 |\n| --- | --- |\n| 甲 | 乙 |\n", encoding="utf-8")
    source = wb.source(wb.import_file(path)["source_id"])
    table, = source["blocks"]
    assert table["type"] == "table" and table["attributes"]["raw_markdown"]
    draft = wb.assemble(wb.create_book("表格")["id"], [{"source_id": source["id"], "block_id": table["id"]}])
    assert "format" not in quality_report(wb, draft["revision_id"], "markdown")["counts"]
    assert quality_report(wb, draft["revision_id"], "epub")["counts"]["format"] == 1
