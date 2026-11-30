from fastapi.testclient import TestClient

from yuecang.api import create_app
from yuecang.application.service import Workbench
from yuecang.application.source_witnesses import source_witnesses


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
