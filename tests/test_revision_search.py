from threading import Event

import pytest
from fastapi.testclient import TestClient

from yuecang.api import create_app
from yuecang.application import revision_search
from yuecang.application.revision_pages import DocumentIndex
from yuecang.storage.project import DomainError


@pytest.fixture
def manuscript(tmp_path):
    app = create_app(tmp_path / "library", start_worker=False)
    wb = app.state.workbench
    path = tmp_path / "校样.txt"
    lines = ["😀风景12甲 风景3 foo FOOD FoO", "第一章 春日", "风景4 foo",
             "第二章 林间", "😀风景5 foo", "a" * 50 + "! 末句"]
    path.write_text("\n".join(lines), encoding="utf-8")
    source_id = wb.import_file(path, txt_layout="lines")["source_id"]
    source = wb.source(source_id)
    draft = wb.assemble(wb.create_book("校样")["id"], [
        {"source_id": source_id, "block_id": b["id"]} for b in source["blocks"]
    ])
    with TestClient(app) as client:
        client.headers["X-Yuecang-CSRF"] = client.get("/api/session").json()["csrf_token"]
        yield wb, draft, client, f"/api/revisions/{draft['revision_id']}"


def test_search_pages_seek_frozen_blocks_and_keep_regexp_captures(manuscript, monkeypatch):
    wb, _, client, endpoint = manuscript

    def read_whole_snapshot(*args):
        pytest.fail("search decoded the whole revision at once")

    read_ordinals = []
    original_block = DocumentIndex.block

    def block(index, file, ordinal):
        read_ordinals.append(ordinal)
        return original_block(index, file, ordinal)

    monkeypatch.setattr(wb.project, "read_json", read_whole_snapshot)
    monkeypatch.setattr(DocumentIndex, "block", block)

    payload = {"query": r"风景(?<编号>[0-9]+)(甲)?", "regex": True, "limit": 2}
    first = client.post(endpoint + "/search", json=payload)
    assert first.is_success, first.text
    assert read_ordinals == list(range(6))
    assert first.json()["count"] == 4
    one, two = first.json()["matches"]
    assert (one["number"], one["start"], one["end"], one["before"]) == (1, 1, 6, "😀")
    assert one["old_text"] == "风景12甲" and one["after"] == " 风景3 foo FOOD FoO"
    assert one["captures"] == ["12", "甲"] and one["named"] == {"编号": "12"}
    assert two["captures"] == ["3", None] and two["named"] == {"编号": "3"}

    read_ordinals.clear()
    second = client.post(endpoint + "/search", json={**payload, "offset": 2})
    assert second.is_success and second.json()["count"] == 4
    assert [hit["number"] for hit in second.json()["matches"]] == [3, 5]
    assert read_ordinals == [2, 4]

    read_ordinals.clear()
    past_end = client.post(endpoint + "/search", json={**payload, "offset": 4})
    assert past_end.json() == {"count": 4, "matches": []} and not read_ordinals
    assert client.get(endpoint + "/search-text").status_code == 404


def test_chapters_and_selected_blocks_bound_literal_search(manuscript):
    _, draft, client, endpoint = manuscript
    blocks = draft["revision"]["blocks"]
    request = {"query": "foo", "case_sensitive": False, "whole_word": True}

    chapters = client.get(endpoint + "/search-chapters", params={"limit": 2}).json()
    assert chapters == {"items": [
        {"id": blocks[0]["id"], "index": 0, "title": "正文"},
        {"id": blocks[1]["id"], "index": 1, "title": "第一章 春日"},
    ], "total": 3, "next_offset": 2}
    last = client.get(endpoint + "/search-chapters", params={"offset": 2, "limit": 2}).json()
    assert last == {"items": [{"id": blocks[3]["id"], "index": 3, "title": "第二章 林间"}],
                    "total": 3, "next_offset": None}
    chapter = client.post(endpoint + "/search", json={**request, "chapter_id": blocks[1]["id"]}).json()
    assert chapter["count"] == 1 and chapter["matches"][0]["number"] == 3
    selected = client.post(endpoint + "/search", json={
        **request, "block_ids": [blocks[4]["id"], blocks[0]["id"], blocks[4]["id"]],
    }).json()
    assert selected["count"] == 3
    assert [(hit["number"], hit["old_text"]) for hit in selected["matches"]] == [(1, "foo"), (1, "FoO"), (5, "foo")]
    assert client.post(endpoint + "/search", json={**request, "chapter_id": blocks[2]["id"]}).status_code == 404
    assert client.post(endpoint + "/search", json={**request, "block_ids": ["missing"]}).status_code == 404


def test_search_offsets_are_valid_for_exact_replacement_and_old_revision(manuscript):
    wb, draft, client, endpoint = manuscript
    payload = {"query": r"风景(?<编号>12)(甲)?", "regex": True}
    hit, = client.post(endpoint + "/search", json=payload).json()["matches"]
    match = {key: hit[key] for key in ("block_id", "start", "end", "old_text")}
    replacement = f'{hit["named"]["编号"]}乙'
    replaced = client.post(f"/api/branches/{draft['branch_id']}/replace-matches", json={
        "expected_revision_id": draft["revision_id"],
        "matches": [{**match, "replacement": replacement}],
    })
    assert replaced.is_success, replaced.text
    updated = replaced.json()["revision"]
    assert updated["blocks"][0]["text"].startswith("😀12乙 风景3")
    wb.validate_revision(updated)
    assert client.post(endpoint + "/search", json=payload).json()["matches"] == [hit]
    path = f"/api/revisions/{updated['id']}/search"
    assert client.post(path, json=payload).json() == {"count": 0, "matches": []}


def test_search_rejects_invalid_requests_aborts_and_times_out(manuscript, monkeypatch):
    wb, draft, client, endpoint = manuscript
    path = endpoint + "/search"
    for payload in ({"query": "", "regex": False}, {"query": "foo", "limit": 41},
                    {"query": "foo", "offset": True}, {"query": "foo", "case_sensitive": "false"},
                    {"query": "foo", "block_ids": [], "chapter_id": "any"}):
        assert client.post(path, json=payload).status_code == 400
    assert client.post(path, content=b"x" * (128 * 1024 + 1)).status_code == 413
    for query, error in [("(", "search_regex"), ("(?=末)", "search_empty_match")]:
        response = client.post(path, json={"query": query, "regex": True})
        assert response.status_code == 400 and response.json()["error"]["code"] == error

    monkeypatch.setattr(revision_search, "REGEX_TIMEOUT", 0.01)
    # A small native time budget expires even when a single match attempt backtracks.
    timeout = client.post(path, json={"query": r"^(a|aa)+$", "regex": True})
    assert timeout.status_code == 400 and timeout.json()["error"]["code"] == "search_timeout"
    assert client.post(path, json={"query": "末句"}).json()["count"] == 1

    cancelled = Event()
    cancelled.set()
    with pytest.raises(DomainError) as error:
        revision_search.RevisionSearch(wb).search(draft["revision_id"], cancelled, query="末句")
    assert error.value.code == "search_cancelled"
