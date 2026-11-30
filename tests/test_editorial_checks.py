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
    by_term = client.get(f"/api/revisions/{base}/export-checks", params={"category":"term"}).json()
    assert by_term["total"] == 2 and by_term["counts"] == report_before["counts"]
    assert by_term["items"][0]["block_id"] == block["id"]
    assert (by_term["items"][0]["start"], by_term["items"][0]["end"]) == (2, 3)
    assert by_term["items"][1]["block_id"] != block["id"]
    duplicate, = [i for i in report_before["items"] if i["code"] == "duplicate"]
    assert duplicate["related_block_id"] == block["id"] and duplicate["related_number"] == 2
    frozen, = [i for i in report_before["items"] if i["code"] == "note"]
    assert frozen["target_revision_id"] == base and frozen["block_id"] == block["id"]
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


def test_note_queue_orders_by_current_chapter_and_pages_frozen_anchors(tmp_path):
    app = create_app(tmp_path / "library", start_worker=False)
    wb = app.state.workbench
    client = TestClient(app)
    client.headers["X-Yuecang-CSRF"] = client.get("/api/session").json()["csrf_token"]
    path = tmp_path / "queue.txt"
    path.write_text("第一章 山\n😀林间风声\n第二章 水\n河畔水声", encoding="utf-8")
    source = wb.source(wb.import_file(path, txt_layout="lines")["source_id"])
    draft = wb.assemble(wb.create_book("批注")["id"], [
        {"source_id":source["id"],"block_id":b["id"]} for b in source["blocks"]])
    branch, base = draft["branch_id"], draft["revision_id"]
    h1, forest, h2, river = draft["revision"]["blocks"]
    def add(block, start, end, body):
        response = client.post(f"/api/branches/{branch}/reading-notes",
            json={"expected_revision_id":base, "block_id":block["id"],"start":start,"end":end,"body":body})
        assert response.is_success, response.text
        return response.json()["id"]

    last = add(river, 0, 2, "核对水名")
    sound = add(forest, 3, 5, "核对风声")
    tree = add(forest, 1, 3, "核对树林")
    def queue(revision_id=base, branch_id=branch, **params):
        response = client.get(f"/api/revisions/{revision_id}/editorial-records",
            params={"branch_id":branch_id,"note_state":"open",**params})
        assert response.is_success, response.text
        return response.json()

    page = queue(limit=2)
    assert page["total"] == page["open_count"] == 3
    assert [(n["id"],n["number"],n["chapter"],n["excerpt"]) for n in page["notes"]] == [
        (tree,2,h1["id"],"林间"),(sound,2,h1["id"],"风声")]
    assert [n["id"] for n in queue(limit=2, offset=2)["notes"]] == [last]
    assert queue(scope=h2["id"], search="水名")["notes"][0]["excerpt"] == "河畔"
    assert queue(search="%")["total"] == 0
    other = fork_revision(wb, base, "旁支")
    assert queue(branch_id=other["id"])["total"] == 0
    revised = wb.edit(branch, base, [{"block_id":forest["id"],"start":2,"end":3,"text":"中"}])["revision_id"]
    historical = queue(revised, scope="historical")
    assert historical["total"] == 2
    assert [n["excerpt"] for n in historical["notes"]] == ["林间", "风声"]
    assert all(n["number"] is None and n["revision_id"] == base for n in historical["notes"])
    resolved = client.post(f"/api/branches/{branch}/reading-notes/{last}",
                           json={"expected_revision_id":revised,"state":"resolved"})
    assert resolved.is_success
    assert queue(revised, limit=2, offset=2)["offset"] == 0
    assert queue(revised, note_state="resolved")["notes"][0]["id"] == last
    invalid = client.get(f"/api/revisions/{base}/editorial-records",
                         params={"branch_id":branch,"note_state":"open","scope":"missing"})
    assert invalid.status_code == 400

    # Empty current drafts retain the notes from removed blocks as historical anchors.
    empty = revised
    for block in wb.revision(revised)["blocks"]:
        empty = wb.edit_structure(branch, empty, {"type":"remove_block","block_id":block["id"]})["revision_id"]
    empty_page = queue(empty, note_state="all")
    assert empty_page["chapters"] == [] and empty_page["total"] == 3
    assert all(n["number"] is None and n["excerpt"] for n in empty_page["notes"])
    assert queue(empty, scope="historical", search="水名", note_state="resolved")["notes"][0]["id"] == last


def test_cached_preflight_rechecks_resource_presence_and_frozen_text(tmp_path, monkeypatch):
    from yuecang.application.editorial_checks import quality_report
    from yuecang.storage.project import DomainError
    import pytest
    from PIL import Image
    wb = create_app(tmp_path / "library", start_worker=False).state.workbench
    path = tmp_path / "figure.png"
    Image.new("RGB", (4, 5), "white").save(path)
    source = wb.source(wb.import_file(path)["source_id"])
    draft = wb.assemble(wb.create_book("图")["id"], [{"source_id":source["id"],"block_id":source["blocks"][0]["id"]}])
    revision = draft["revision"]
    resource = wb.project.object_path(revision["blocks"][0]["resources"][0]["sha256"])
    content = resource.read_bytes()
    assert "resource" not in quality_report(wb, revision["id"], "txt")["counts"]
    original = wb.project.read_json
    reads = []
    def track(sha):
        reads.append(sha)
        return original(sha)
    monkeypatch.setattr(wb.project, "read_json", track)
    resource.unlink()
    assert quality_report(wb, revision["id"], "txt", category="resource")["total"] == 1
    resource.write_bytes(content)
    assert quality_report(wb, revision["id"], "txt", category="resource")["total"] == 0
    assert not reads
    wb.project.object_path(revision["document_sha"]).write_bytes(b"[]")
    with pytest.raises(DomainError, match="哈希"):
        quality_report(wb, revision["id"], "txt")
