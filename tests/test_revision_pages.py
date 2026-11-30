from fastapi.testclient import TestClient

from yuecang.api import create_app
from yuecang.application import revision_pages


def test_manuscript_pages_seek_by_block_and_return_local_capabilities(tmp_path, monkeypatch):
    app = create_app(tmp_path / "library", start_worker=False)
    wb = app.state.workbench
    path = tmp_path / "分块.txt"
    lines = ["第一章 校样", *(f'段落{i} 😀，引号"和反斜杠\\' for i in range(13)), "第二章 续篇", "末行"]
    path.write_bytes("\r\n".join(lines).encode())
    source = wb.source(wb.import_file(path, txt_layout="lines")["source_id"])
    book = wb.create_book("分块校样")
    draft = wb.assemble(book["id"], [{"source_id": source["id"], "block_id": b["id"]} for b in source["blocks"]])
    frozen = draft["revision"]["blocks"]
    client = TestClient(app)
    headers = {"X-Yuecang-CSRF": client.get("/api/session").json()["csrf_token"]}
    path = f"/api/revisions/{draft['revision_id']}/blocks"
    classified = []
    original = revision_pages.is_plain_paragraph

    def count(block):
        classified.append(block["id"])
        return original(block)

    monkeypatch.setattr(revision_pages, "is_plain_paragraph", count)
    page = client.get(path, params={"limit": 3, "offset": 9}).json()
    assert len(classified) == 6
    assert page["offset"] == 9 and page["total"] == len(frozen)
    assert "blocks" not in page["revision"] and "changes" not in page["revision"]
    assert [b["text"] for b in page["blocks"]] == lines[9:12]
    assert [page["neighbors"][str(i)]["id"] for i in (8, 12, 13)] == [frozen[i]["id"] for i in (8, 12, 13)]
    assert all(b["previous_chapter"] == 0 and b["next_chapter"] == 14 for b in page["blocks"])

    def fail_build(*_args):
        raise AssertionError("turning pages reread the whole snapshot")

    with monkeypatch.context() as mp:
        mp.setattr(revision_pages.DocumentIndex, "build", fail_build)
        located = client.get(path, params={"block_id": frozen[-1]["id"], "limit": 3}).json()
        assert located["offset"] == 15 and located["blocks"][0]["text"] == lines[15]
        targets = client.get(path.removesuffix("blocks") + "block-targets",
                             params={"number": 14, "query": "段落", "exclude": frozen[2]["id"]}).json()
        assert targets["selected"]["id"] == frozen[13]["id"] and targets["selected"]["next_id"] == frozen[14]["id"]
        assert len(targets["matches"]) == 12 and all(t["id"] != frozen[2]["id"] for t in targets["matches"])
        assert client.get(path, params={"block_id": "unknown"}).status_code == 404
        assert client.get(path, params={"offset": 500}).json()["blocks"] == []
        assert client.get(path, params={"limit": 500}).status_code == 400

    edits = [{"block_id": frozen[i]["id"], "text": lines[i] + "校"} for i in (1, 15)]
    response = client.post(f"/api/branches/{draft['branch_id']}/edits?compact=true", headers=headers,
                           json={"expected_revision_id": draft["revision_id"], "operations": edits})
    assert response.is_success
    updated = response.json()
    assert set(updated) == {"revision_id", "branch_id"}
    updated_path = f"/api/revisions/{updated['revision_id']}/blocks"
    for offset, text in [(1, lines[1]), (15, lines[15])]:
        page = client.get(updated_path, params={"offset": offset, "limit": 1}).json()
        assert page["blocks"][0]["text"] == text + "校"
        assert [op["payload"]["input_block"] for op in page["changes"]] == [frozen[offset]["id"]]

    # An out-of-band corrupt rewrite must never be served from a warm index.
    obj = wb.project.object_path(draft["revision"]["document_sha"])
    obj.write_bytes(obj.read_bytes().replace("末行".encode(), "坏字".encode()))
    invalid = client.get(path)
    assert invalid.status_code == 400 and invalid.json()["error"]["code"] == "corrupt_object"


def test_page_index_reads_large_unicode_blocks_without_an_unbounded_read():
    import hashlib
    import io
    import json

    class Chunked(io.BytesIO):
        def read(self, size=-1):
            assert size >= 0
            return super().read(size)

    blocks = [{"id": str(i), "type": "paragraph", "text": text} for i, text in enumerate(
        ["长\\引号\"😀" * 60_000, "短段", "第二个长段😀" * 30_000])]
    raw = json.dumps(blocks, ensure_ascii=False, indent=1).encode()
    file = Chunked(raw)
    index = revision_pages.DocumentIndex.build(file, hashlib.sha256(raw).hexdigest())
    assert [index.block(file, i) for i in range(len(blocks))] == blocks
    # Detect an in-place change even between acquiring an index and reading a page.
    file.seek(index.starts[1] + 1)
    file.write(b"x")
    import pytest
    from yuecang.storage.project import DomainError
    with pytest.raises(DomainError, match="内容块哈希不匹配"):
        index.block(file, 1)


def test_simultaneous_page_reads_share_a_cold_index(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from yuecang.application.service import Workbench

    wb = Workbench(tmp_path / "library")
    sha = wb.project.put_json([{"id": "block", "text": "合成资料", "type": "paragraph"}])
    original = revision_pages.DocumentIndex.build
    started, waiting, release = Event(), Event(), Event()
    builds = []

    class WaitingFuture(revision_pages.Future):
        def result(self, timeout=None):
            waiting.set()
            return super().result(timeout)

    monkeypatch.setattr(revision_pages, "Future", WaitingFuture)

    def delayed(file, digest):
        builds.append(digest)
        started.set()
        assert release.wait(timeout=5)
        return original(file, digest)

    def read():
        with wb.project.object_path(sha).open("rb") as stream:
            index = wb.document_pages.index(stream, sha)
            return index.block(stream, 0)["text"]

    monkeypatch.setattr(revision_pages.DocumentIndex, "build", delayed)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(read)
        assert started.wait(timeout=5)
        second = pool.submit(read)
        assert waiting.wait(timeout=5)
        release.set()
        assert first.result() == second.result() == "合成资料"
    assert builds == [sha]
