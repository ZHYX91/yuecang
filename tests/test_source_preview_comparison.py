"""Regressions for bounded source inspection and whole-source differences."""
from fastapi.testclient import TestClient

from yuecang.api import create_app
from yuecang.application.source_block_index import SourceBlockIndex
from yuecang.application.sources import SourceLibrary


def _import(wb, tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return wb.import_file(path)["source_id"]


def _client(tmp_path):
    app = create_app(tmp_path / "library", start_worker=False)
    client = TestClient(app)
    client.headers["X-Yuecang-CSRF"] = client.get("/api/session").json()["csrf_token"]
    return client, app.state.workbench


def _no_full_read(*args, **kwargs):
    raise AssertionError("bounded view used whole-source read")


def test_source_summary_pages_and_exact_spans_with_oversized_unicode_block(tmp_path, monkeypatch):
    client, wb = _client(tmp_path)
    text = "😀" * 9000 + "İ章末标记"
    sid = _import(wb, tmp_path, "来源.md", "《样书》\n\n" + text + "\n\n尾段")
    summary_path = f"/api/sources/{sid}"
    page_path = summary_path + "/blocks"
    blocks = wb.source(sid)["blocks"]
    ordinal = next(i for i, block in enumerate(blocks) if "章末标记" in block["text"])
    target = blocks[ordinal]
    text = target["text"]
    monkeypatch.setattr(SourceLibrary, "source", _no_full_read)

    summary = client.get(summary_path, params={"summary": True}).json()
    assert "blocks" not in summary and "dispositions" not in summary
    assert summary["metadata"]["suggested_segments"] == [{"title": "样书", "reason": "显式书名边界候选，需确认", "block_count": len(blocks)}]
    sought = client.get(page_path, params={"block_id": target["id"], "limit": 1}).json()
    [preview] = sought["blocks"]
    assert (sought["offset"], sought["total"], preview["number"]) == (ordinal, len(blocks), ordinal + 1)
    assert preview["text"] == text[:8000] and preview["text_length"] == len(text)
    assert sought["dispositions"] == [{"block_id": target["id"], "kind": "pending"}]
    filtered = client.get(page_path, params={"search": "章末", "segment": 0, "preview_limit": 15}).json()
    [hit] = filtered["blocks"]
    assert filtered["total"] == 1 and hit["number"] == ordinal + 1 and hit["text_start"] > 8000
    assert hit["text"] == text[hit["text_start"]:] and "章末" in hit["text"]

    rows = [{"source_id": sid, "block_id": target["id"], "start": 2, "end": len(text), "preview_start": 8999}]
    result = client.post("/api/source-spans/preview", json={"spans": rows, "preview_limit": 3})
    [span] = result.json()["spans"]
    assert (span["start"], span["end"], span["preview_start"], span["preview_end"]) == (2, len(text), 8999, 9002)
    assert span["text"] == "😀İ章" and span["text_length"] == len(text)
    invalid = client.post("/api/source-spans/preview", json={"spans": rows})
    assert invalid.status_code == 400


def test_large_compare_reaches_final_difference_with_index_only_matching(tmp_path, monkeypatch):
    client, wb = _client(tmp_path)
    middle = "\n\n".join(f"段落{number:05d}。" + "常同文字😀" * 24 for number in range(1800))
    left = _import(wb, tmp_path, "左.txt", "起头甲\n\n" + middle + "\n\n末段丙😀")
    right = _import(wb, tmp_path, "右.txt", "起头乙\n\n" + middle + "\n\n末段丁😀")
    pair = {"left_source_id": left, "right_source_id": right, "limit": 1}
    block = SourceBlockIndex.block
    reads = []

    def counted(index, file, ordinal):
        reads.append(ordinal)
        return block(index, file, ordinal)

    monkeypatch.setattr(SourceLibrary, "source", _no_full_read)
    monkeypatch.setattr(SourceBlockIndex, "block", counted)
    first = client.post("/api/compare", json=pair).json()
    second = client.post("/api/compare", json={**pair, "offset": 1}).json()
    assert first["comparison_mode"] == "block"
    assert first["complete_difference_coverage"] and not first["automatic_equivalence"]
    assert first["difference_region_count"] == second["difference_region_count"] == 2
    assert first["opcodes"][0]["left_preview"] == "甲"
    last = second["opcodes"][0]
    assert last["left_span"][0] == second["left_chars"] - 2 and last["left_preview"] == "丙"
    assert last["right_span"][0] == second["right_chars"] - 2 and last["right_preview"] == "丁"
    assert set(reads) == {0, 1801}
    excerpt = client.post("/api/compare/excerpt", json={**pair, "index": 1}).json()
    assert excerpt == {side: {"text": char, "offset": 0, "total": 1, "next_offset": None}
                       for side, char in (("left", "丙"), ("right", "丁"))}
    reads.clear()
    exact = client.post("/api/compare", json={**pair, "right_source_id": left}).json()
    assert exact["automatic_equivalence"] and exact["equal_chars"] == exact["left_chars"]
    assert not reads


def test_large_unaligned_block_is_covered_and_excerpt_is_bounded(tmp_path, monkeypatch):
    client, wb = _client(tmp_path)
    lhs = "甲" * 110_000 + "😀尾"
    rhs = "乙" * 110_000 + "😀尾"
    left = _import(wb, tmp_path, "甲.md", lhs)
    right = _import(wb, tmp_path, "乙.md", rhs)
    monkeypatch.setattr(SourceBlockIndex, "block", _no_full_read)
    page = client.get(f"/api/sources/{left}/blocks", params={"limit": 1}).json()
    assert page["blocks"][0]["text"] == lhs[:8000]
    block_id = page["blocks"][0]["id"]
    witness = client.get(f"/api/sources/{left}/blocks/{block_id}/excerpt").json()
    assert witness["text"] == lhs[:3000] and witness["truncated"]
    pair = {"left_source_id": left, "right_source_id": right}
    result = client.post("/api/compare", json=pair).json()
    assert result["complete_difference_coverage"] and result["unresolved_region_count"] == 1
    [region] = result["opcodes"]
    assert region["tag"] == "unresolved" and region["left_span"] == [0, len(lhs)]
    assert len(region["left_preview"]) == len(region["right_preview"]) == 300
    excerpt = client.post("/api/compare/excerpt", json={**pair, "index": 0, "left_offset": len(lhs) - 3,
                                                         "right_offset": len(rhs) - 3, "limit": 2}).json()
    assert excerpt["left"]["text"] == "甲😀" and excerpt["right"]["text"] == "乙😀"
    assert excerpt["left"]["next_offset"] == len(lhs) - 1
