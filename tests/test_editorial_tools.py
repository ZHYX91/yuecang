import pytest
from fastapi.testclient import TestClient

from yuecang.api import create_app
from yuecang.application.find_replace import replace_matches
from yuecang.application.merge import fork_revision, merge_branch
from yuecang.formats.txt_layout import preview
from yuecang.jobs import JobQueue
from yuecang.storage.project import DomainError


def test_preview_import_and_preserve_coordinates(tmp_path):
    app = create_app(tmp_path / "library", start_worker=False)
    client = TestClient(app)
    headers = {"X-Yuecang-CSRF": client.get("/api/session").json()["csrf_token"]}
    text = "第一章 开头\r\n风从窗\r\n外吹来。\r\n\r\n" + "\n".join(f"诗行{i}" for i in range(12))
    files = {"files": ("合成.txt", text.encode("gb18030"), "text/plain")}
    form = {"encoding": "gb18030", "txt_layout": "lines", "block_index": 10}
    result = client.post("/api/imports/txt-preview", headers=headers, data=form, files=files).json()
    assert result["count"] == 15
    assert [item["index"] for item in result["items"]] == [0,1,10,11,12,13]
    assert result["original"].startswith("诗行7")
    token = result["preview_id"]
    section = client.post("/api/imports/txt-preview/" + token, headers=headers,
                          json={"txt_layout": "inspect_breaks", "block_index": 0})
    assert section.json()["items"][1]["breaks"] == [{"start":3, "end":5}]
    other = TestClient(app)
    other_headers = {"X-Yuecang-CSRF":other.get("/api/session").json()["csrf_token"]}
    assert other.post("/api/imports/txt-preview/" + token, headers=other_headers,
                      json={"txt_layout":"lines","block_index":0}).status_code == 410
    assert not app.state.workbench.state()["sources"]
    bad = client.post("/api/imports/txt-preview", headers=headers, data={**form, "block_index": 99}, files=files)
    assert bad.status_code == 400
    uploaded = client.post("/api/imports", headers=headers, data=form, files=files).json()["jobs"][0]
    queue = JobQueue(app.state.workbench.project)
    queue.run_one()
    result = queue.get(uploaded["id"])
    source = app.state.workbench.source(result["result"]["source_id"])
    assert source["metadata"]["txt_layout"] == "lines"
    assert len(source["blocks"]) == 15
    assert all(b["text"] == text[b["locator"]["start"]:b["locator"]["end"]] for b in source["blocks"])
    assert source["blocks"][1]["text"] == "风从窗"
    assert not app.state.workbench.text_preview(source["id"], encoding="gb18030")["changed"]
    suggestions = preview(text, "inspect_breaks", 0)["items"][1]
    assert suggestions["breaks"] == [{"start":3,"end":5}]
    assert suggestions["text"].startswith("风从窗\r\n外吹来")
    fallback = client.post("/api/imports", headers=headers, files=files, data={"encoding":"gb18030"}).json()["jobs"][0]
    queue.run_one()
    assert queue.get(fallback["id"])["result"]["source_id"] != source["id"]


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_checked_replacements_keep_intervening_source_and_branch_history(tmp_path, newline):
    app = create_app(tmp_path / "project", start_worker=False)
    wb = app.state.workbench
    path = tmp_path / "稿.txt"
    # Keep source bytes independent of the host's text-mode newline translation.
    path.write_bytes(("😀己甲己乙己。" + newline * 2 + "末尾己。").encode("utf-8"))
    src = wb.source(wb.import_file(path)["source_id"])
    book = wb.create_book("稿")
    draft = wb.assemble(book["id"], [{"source_id":src["id"],"block_id":b["id"]} for b in src["blocks"]])
    first, second = draft["revision"]["blocks"]
    selected = [{"block_id":first["id"],"start":1},{"block_id":first["id"],"start":5},{"block_id":second["id"],"start":2}]
    branch = draft["branch_id"]
    base = draft["revision_id"]
    other = fork_revision(wb,base,"另一支")
    updated = replace_matches(wb,branch,base,"己","自己",selected)
    blocks = updated["revision"]["blocks"]
    assert blocks[0]["text"] == "😀自己甲己乙自己。" + newline * 2
    assert blocks[1]["text"] == "末尾自己。"
    assert any(e["kind"] == "copy" and e["start"] == 2 and e["end"] == 5 for e in blocks[0]["provenance"])
    wb.validate_revision(updated["revision"])
    expected = wb.export(updated["revision_id"],"txt",allow_draft=True)
    assert expected["export_id"]
    merged = merge_branch(wb,other["id"],base,updated["revision_id"])
    assert merged.get("revision_id")
    with pytest.raises(DomainError,match="重新查找"):
        replace_matches(wb,branch,base,"己","已",selected)
    with pytest.raises(DomainError,match="重复或重叠"):
        match = {"block_id":blocks[0]["id"],"start":4}
        replace_matches(wb,branch,updated["revision_id"],"己","",[match,match])
    assert wb.project.row("branches",branch)["head_revision_id"] == updated["revision_id"]


def test_exact_match_api_verifies_snapshot_ranges_and_preserves_literal_replacements(tmp_path):
    app = create_app(tmp_path / "project", start_worker=False)
    wb = app.state.workbench
    path = tmp_path / "合成.txt"
    path.write_text("😀CAT cat 两处", encoding="utf-8")
    src = wb.source(wb.import_file(path)["source_id"])
    book = wb.create_book("大小写")
    draft = wb.assemble(book["id"], [{"source_id": src["id"], "block_id": src["blocks"][0]["id"]}])
    block = draft["revision"]["blocks"][0]["id"]
    first = {"block_id": block, "start": 1, "end": 4, "old_text": "CAT"}
    second = {"block_id": block, "start": 5, "end": 8, "old_text": "cat"}
    payload = {"expected_revision_id": draft["revision_id"], "replacement": "$1"}
    client = TestClient(app)
    headers = {"X-Yuecang-CSRF": client.get("/api/session").json()["csrf_token"]}
    def submit(matches):
        return client.post(f"/api/branches/{draft['branch_id']}/replace-matches",
                           headers=headers, json={**payload, "matches": matches})

    for wrong in ({**second, "old_text": "CAT"}, {**second, "end": 9},
                  {**second, "end": True}, {**second, "start": 8, "end": 8, "old_text": ""}, first):
        assert submit([first, wrong]).status_code == 400
        assert wb.project.row("branches", draft["branch_id"])["head_revision_id"] == draft["revision_id"]
    updated = submit([second, first])
    assert updated.status_code == 200, updated.text
    revision = updated.json()["revision"]
    assert revision["blocks"][0]["text"] == "😀$1 $1 两处"
    assert {row["payload"]["old_text"] for row in revision["changes"]} == {"CAT", "cat"}
    wb.validate_revision(revision)
    assert submit([second]).status_code == 409


def test_individual_replacements_are_atomic_and_retain_the_source_between_hits(tmp_path):
    app = create_app(tmp_path / "p", start_worker=False)
    wb = app.state.workbench
    path = tmp_path / "分组.txt"
    path.write_text("😀甲12、乙3。", encoding="utf-8")
    source = wb.source(wb.import_file(path)["source_id"])
    draft = wb.assemble(wb.create_book("分组")["id"], [{"source_id":source["id"],"block_id":source["blocks"][0]["id"]}])
    base, branch = draft["revision_id"], draft["branch_id"]
    bid = draft["revision"]["blocks"][0]["id"]
    client = TestClient(app)
    client.headers["X-Yuecang-CSRF"] = client.get("/api/session").json()["csrf_token"]
    hits = [{"block_id":bid,"start":1,"end":4,"old_text":"甲12","replacement":"12甲"},
            {"block_id":bid,"start":5,"end":7,"old_text":"乙3","replacement":"3乙"}]
    def post(matches, **extra):
        return client.post(f"/api/branches/{branch}/replace-matches", json={"expected_revision_id":base, "matches":matches, **extra})
    assert post([hits[0], {**hits[1], "old_text":"乙4"}]).status_code == 400
    assert post(hits, replacement="混用").status_code == 400
    assert wb.project.row("branches",branch)["head_revision_id"] == base
    saved = post(hits).json()["revision"]
    assert saved["blocks"][0]["text"] == "😀12甲、3乙。"
    assert len(saved["changes"]) == 2
    wb.validate_revision(saved)
    assert post(hits).status_code == 409
