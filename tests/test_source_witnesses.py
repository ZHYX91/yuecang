from fastapi.testclient import TestClient

from yuecang.api import create_app
from yuecang.application.service import Workbench
from yuecang.application.source_witnesses import manuscript_locations, source_witnesses


def test_compared_selection_tracks_join_replacement_and_authored_text(tmp_path):
    root = tmp_path / "library"
    wb = Workbench(root)
    spans = []
    for name, text in (("第一页", "序😀文"), ("第二页", "后段")):
        path = tmp_path / (name + ".txt")
        path.write_bytes(text.encode())
        sid = wb.import_file(path)["source_id"]
        spans.append({"source_id": sid, "block_id": wb.source(sid)["blocks"][0]["id"]})
    draft = wb.assemble(wb.create_book("合成本")["id"], spans)
    first, second = draft["revision"]["blocks"]
    joined = wb.edit_structure(draft["branch_id"], draft["revision_id"], {
        "type": "join_blocks", "block_id": first["id"], "next_block_id": second["id"], "separator": " "})
    joined_block, = joined["revision"]["blocks"]
    client = TestClient(create_app(root, start_worker=False))
    client.get("/api/session")
    route = f"/api/revisions/{joined['revision_id']}/blocks/{joined_block['id']}/sources"
    result = client.get(route, params={"start": 1, "end": 5}).json()
    assert [(r["text"], r["role"], r["start"], r["end"]) for r in result["items"]] == [
        ("😀文", "copy", 1, 3), ("后", "copy", 0, 1)]
    assert result["items"][0]["before"] == "序" and not result["items"][0]["page_preview"]
    assert client.get(route, params={"start": 3, "end": 4}).json()["items"] == []
    assert client.get(route, params={"start": -1, "end": 1}).status_code == 400
    assert client.get(route.replace(joined_block["id"], "absent")).status_code == 404
    edited = wb.edit(draft["branch_id"], joined["revision_id"], [
        {"block_id": joined_block["id"], "start": 1, "end": 3, "text": "改写一整句"}])
    block, = edited["revision"]["blocks"]
    excerpt, = source_witnesses(wb, edited["revision_id"], block["id"], 2, 3)["items"]
    assert (excerpt["text"], excerpt["role"], excerpt["start"], excerpt["end"]) == ("😀文", "original", 1, 3)
    inserted = wb.edit(draft["branch_id"], edited["revision_id"], [
        {"block_id": block["id"], "start": 0, "end": 0, "text": "自撰"}])
    block, = inserted["revision"]["blocks"]
    assert source_witnesses(wb, inserted["revision_id"], block["id"], 0, 2)["items"] == []


def test_source_excerpts_paginate_and_bound_large_text(tmp_path):
    wb = Workbench(tmp_path / "p")
    path = tmp_path / "原件.txt"
    path.write_text("\n\n".join(["甲" * 4000] + ["乙" + str(i) for i in range(9)]), encoding="utf-8")
    sid = wb.import_file(path)["source_id"]
    blocks = wb.source(sid)["blocks"]
    draft = wb.assemble(wb.create_book("合成摘录")["id"], [
        {"source_id": sid, "block_id": b["id"]} for b in blocks])
    for _ in range(len(blocks) - 1):
        left, right, *_ = draft["revision"]["blocks"]
        draft = wb.edit_structure(draft["branch_id"], draft["revision_id"], {
            "type": "join_blocks", "block_id": left["id"], "next_block_id": right["id"]})
    arguments = wb, draft["revision_id"], draft["revision"]["blocks"][0]["id"]
    page = source_witnesses(*arguments)
    assert page["total"] == 10 and page["next_offset"] == 8
    first = page["items"][0]
    assert len(first["text"]) == 3000 and first["truncated"] and first["end"] == 4000
    second = source_witnesses(*arguments, offset=page["next_offset"])
    assert second["next_offset"] is None and second["items"][-1]["text"] == "乙8"


def test_image_only_block_has_original_image_without_an_invented_page(tmp_path):
    from PIL import Image
    wb = Workbench(tmp_path / "images")
    path = tmp_path / "原图.png"
    Image.new("RGB", (8, 8)).save(path)
    sid = wb.import_file(path)["source_id"]
    source = wb.source(sid)
    draft = wb.assemble(wb.create_book("图录")["id"], [{"source_id": sid, "block_id": source["blocks"][0]["id"]}])
    figure = draft["revision"]["blocks"][0]
    witness, = source_witnesses(wb, draft["revision_id"], figure["id"])["items"]
    assert witness["image_asset"] == source["asset_sha"]
    assert witness["page"] is None and not witness["page_preview"] and witness["text"] == ""


def test_reverse_copy_split_crop_rewrite_and_multiple_occurrences(tmp_path):
    wb = Workbench(tmp_path / "p")
    path = tmp_path / "底本.txt"
    path.write_text("前😀天地后", encoding="utf-8")
    sid = wb.import_file(path)["source_id"]
    bid = wb.source(sid)["blocks"][0]["id"]
    refs = [{"source_id": sid, "block_id": bid, "start": 1, "end": 4},
            {"source_id": sid, "block_id": bid, "start": 2, "end": 5}]
    draft = wb.assemble(wb.create_book("出处")["id"], refs)
    bid0, bid1 = [b["id"] for b in draft["revision"]["blocks"]]
    def hits(doc, a, z):
        rows = manuscript_locations(wb, doc["revision_id"], sid, bid, a, z)
        return [(r["number"], r["start"], r["end"], r["role"], r["text"]) for r in rows["items"]]
    assert hits(draft, 2, 3) == [(1, 1, 2, "copy", "天"), (2, 0, 1, "copy", "天")]
    assert hits(draft, 0, 1) == []
    rewritten = wb.edit(draft["branch_id"], draft["revision_id"], [
        {"block_id": bid0, "start": 1, "end": 3, "text": "改过的正文"}])
    assert hits(rewritten, 2, 3) == [(1, 1, 6, "original", "改过的正文"), (2, 0, 1, "copy", "天")]
    joined = wb.edit_structure(draft["branch_id"], rewritten["revision_id"], {"type": "join_blocks",
        "block_id": rewritten["revision"]["blocks"][0]["id"], "next_block_id": bid1, "separator": " "})
    assert hits(joined, 2, 3) == [(1, 1, 6, "original", "改过的正文"), (1, 7, 8, "copy", "天")]
    split = wb.edit_structure(draft["branch_id"], joined["revision_id"], {"type": "split_block",
        "block_id": joined["revision"]["blocks"][0]["id"], "offset": 3})
    assert hits(split, 2, 3) == [(1, 1, 3, "original", "改过"), (2, 0, 3, "original", "的正文"), (2, 4, 5, "copy", "天")]


def test_reverse_pagination_and_api_validate_source_boundaries(tmp_path):
    root = tmp_path / "book"
    wb = Workbench(root)
    path = tmp_path / "复制.txt"
    path.write_text("词" * 31, encoding="utf-8")
    sid = wb.import_file(path)["source_id"]
    bid = wb.source(sid)["blocks"][0]["id"]
    draft = wb.assemble(wb.create_book("多处")["id"], [{"source_id":sid, "block_id":bid, "start":0, "end":i} for i in range(1, 32)])
    client = TestClient(create_app(root, start_worker=False))
    client.get("/api/session")
    route = f"/api/revisions/{draft['revision_id']}/source-locations/{sid}/{bid}"
    page = client.get(route).json()
    more = client.get(route, params=page["next"]).json()
    assert [r["number"] for r in page["items"] + more["items"]] == list(range(1,32))
    assert more["next"] is None
    assert client.get(route, params={"end":38, "start":1}).status_code == 400
    assert client.get(route, params={"page":"true"}).status_code == 400
    assert client.get(route + "bad").status_code == 404


def test_reverse_index_reuses_window_for_other_targets_and_checks_history(tmp_path, monkeypatch):
    import pytest
    from pathlib import Path
    from yuecang.application import source_witnesses as witnesses
    from yuecang.storage import DomainError

    wb = Workbench(tmp_path / "lookup")
    path = tmp_path / "source.txt"
    path.write_text("原来第一段\n\n第二段。", encoding="utf-8")
    sid = wb.import_file(path)["source_id"]
    bids = [b["id"] for b in wb.source(sid)["blocks"]]
    draft = wb.assemble(wb.create_book("回查")["id"], [{"source_id": sid, "block_id": bid} for bid in bids])
    first, second = draft["revision"]["blocks"]
    revised = wb.edit(draft["branch_id"], draft["revision_id"], [
        {"block_id": first["id"], "start": 0, "end": 2, "text": "改写的"}])
    rid = revised["revision_id"]
    assert manuscript_locations(wb, rid, sid, bids[0], 0, 1)["items"][0]["role"] == "original"
    old_file = wb.project.object_path(draft["revision"]["document_sha"])
    with monkeypatch.context() as patch:
        # Windows path and handle stat APIs can expose different file identities.
        # Exercise that difference even when this regression runs on POSIX.
        original_stat = Path.stat
        class PathIdentity:
            def __init__(self, stat):
                self.stat = stat
                self.st_ino = stat.st_ino + 1

            def __getattr__(self, name):
                return getattr(self.stat, name)

        def differing_path_stat(path, *args, **kwargs):
            stat = original_stat(path, *args, **kwargs)
            return PathIdentity(stat) if path == old_file else stat

        def should_hit(*args):
            raise AssertionError("repeated lookup must reuse indexed anchors")
        patch.setattr(Path, "stat", differing_path_stat)
        patch.setattr(witnesses, "_trace_reader", should_hit)
        [use] = manuscript_locations(wb, rid, sid, bids[1])["items"]
        assert (use["number"], use["text"], use["role"]) == (2, "第二段。", "copy")
    raw = old_file.read_bytes()
    old_file.write_bytes(b"!" * len(raw))
    with pytest.raises(DomainError) as failure:
        manuscript_locations(wb, rid, sid, bids[1])
    assert failure.value.code == "corrupt_object"
    old_file.write_bytes(raw)

    # Operation rows are frozen by normal writes. An offline change must still
    # be detected when reading an already-cached index.
    with wb.project.transaction() as db:
        db.execute("DELETE FROM operations WHERE output_revision=?", (rid,))
    with pytest.raises(DomainError, match="找不到对应的修订操作"):
        manuscript_locations(wb, rid, sid, bids[0])


def test_dense_windows_and_cache_eviction_preserve_cursor_and_unicode(tmp_path, monkeypatch):
    from yuecang.application import source_index as si
    wb = Workbench(tmp_path / "bounded")
    path = tmp_path / "source.txt"
    path.write_text("😀" * 70, encoding="utf-8")
    sid = wb.import_file(path)["source_id"]
    bid = wb.source(sid)["blocks"][0]["id"]
    draft = wb.assemble(wb.create_book("限额")["id"], [
        {"source_id": sid, "block_id": bid, "start": 0, "end": i} for i in range(1, 71)])

    def read():
        rows, cursor = [], {}
        while True:
            page = manuscript_locations(wb, draft["revision_id"], sid, bid, 0, 1, **cursor)
            rows.extend((i["number"], i["text"]) for i in page["items"])
            cursor = page["next"]
            if cursor is None:
                return rows
    monkeypatch.setattr(si, "MAX_WINDOWS", 1)
    expected = [(i, "😀") for i in range(1, 71)]
    assert read() == expected
    assert len(wb.source_locations.windows) == 1 and wb.source_locations.weight <= si.MAX_SPANS
    wb.source_locations = si.SourceLocationIndex()
    monkeypatch.setattr(si, "MAX_WINDOW_SPANS", 2)
    assert read() == expected and not wb.source_locations.windows
