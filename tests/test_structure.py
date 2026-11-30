import copy
from pathlib import Path
from zipfile import ZipFile

import pytest

from yuecang.ai import ReviewService
from yuecang.application.merge import fork_revision, merge_branch
from yuecang.application.service import Workbench
from yuecang.storage.project import DomainError


def add_source(wb, path, text):
    path.write_bytes(text.encode())
    return wb.source(wb.import_file(path)["source_id"])


def assemble(wb, source, indexes=None):
    book = wb.create_book("合成整理稿")
    selected = [source["blocks"][i] for i in indexes] if indexes is not None else source["blocks"]
    return wb.assemble(book["id"], [{"source_id": source["id"], "block_id": b["id"]} for b in selected])


def change(wb, draft, action, **fields):
    return wb.edit_structure(draft["branch_id"], draft["revision_id"], {"type": action, **fields})


def texts(draft):
    return [b["text"] for b in draft["revision"]["blocks"]]


@pytest.mark.parametrize("separator", ["", " "])
def test_join_split_two_origins_export_and_restore(tmp_path, separator):
    wb = Workbench(tmp_path / "project")
    a = add_source(wb, tmp_path / "left.txt", "汉😀字\r\n")
    b = add_source(wb, tmp_path / "right.txt", "接起来。")
    book = wb.create_book("断行整理")
    base = wb.assemble(book["id"], [{"source_id": s["id"], "block_id": s["blocks"][0]["id"]} for s in (a, b)])
    lblock, rblock = base["revision"]["blocks"]
    result = change(wb, base, "join_blocks", block_id=lblock["id"], next_block_id=rblock["id"], separator=separator)
    block, = result["revision"]["blocks"]
    assert block["text"] == "汉😀字" + separator + "接起来。"
    edges = [p for p in block["provenance"] if p["kind"] == "copy"]
    assert [(p["block_id"], p["start"], p["end"]) for p in edges] == [(lblock["id"], 0, 3), (rblock["id"], 0, 4)]
    assert all(p["revision_id"] == base["revision_id"] for p in edges)
    assert wb.source(a["id"])["blocks"][0]["text"] == "汉😀字\r\n"
    assert texts(base) == ["汉😀字\r\n", "接起来。"]
    request = ReviewService(wb).create(result["revision_id"])
    assert {s["id"] for s in request["payload"]["sources"]} == {a["id"], b["id"]}

    wb.finalize(result["revision_id"])
    for fmt in ("txt", "markdown", "epub"):
        path = Path(wb.export(result["revision_id"], fmt)["report"]["output_path"])
        if fmt == "epub":
            with ZipFile(path) as z:
                assert block["text"] in z.read("OEBPS/content.xhtml").decode()
        else:
            assert block["text"] in path.read_text()
    divided = change(wb, result, "split_block", block_id=block["id"], offset=2)
    assert texts(divided) == ["汉😀", "字" + separator + "接起来。"]
    wb.validate_revision(divided["revision"])
    wb.select_revision(base["branch_id"], divided["revision_id"], base["revision_id"])
    assert wb.project.row("branches", base["branch_id"])["head_revision_id"] == base["revision_id"]
    assert wb.revision(divided["revision_id"])["parent_id"] == result["revision_id"]


def test_insert_move_remove_edit_review_and_empty_draft(tmp_path):
    wb = Workbench(tmp_path / "p")
    source = add_source(wb, tmp_path / "source.txt", "原有的来源句。")
    base = assemble(wb, source)
    origin = base["revision"]["blocks"][0]["id"]
    inserted = change(wb, base, "insert_block", before_block_id=origin, text="编者写的😀")
    assert texts(inserted) == ["编者写的😀", "原有的来源句。"]
    new = inserted["revision"]["blocks"][0]
    assert new["provenance"][0]["kind"] == "authored"
    wb.validate_revision(inserted["revision"])
    moved = change(wb, inserted, "move_block", block_id=new["id"], before_block_id=None)
    assert texts(moved) == list(reversed(texts(inserted)))
    assert [b["id"] for b in moved["revision"]["blocks"]] == [origin, new["id"]]
    wb.validate_revision(moved["revision"])
    edited = wb.edit(moved["branch_id"], moved["revision_id"], [{"block_id": new["id"], "start": 0, "end": 2, "text": "作者"}])
    wb.validate_revision(edited["revision"])
    ReviewService(wb).create(edited["revision_id"])
    other = fork_revision(wb, base["revision_id"], "旧修订分支")
    outcome = merge_branch(wb, other["id"], base["revision_id"], edited["revision_id"])
    assert outcome["unresolved"] == [{"code": "unsupported_structure_change"}]
    assert wb.project.row("branches", other["id"])["head_revision_id"] == base["revision_id"]

    removed = change(wb, edited, "remove_block", block_id=origin)
    empty = change(wb, removed, "remove_block", block_id=removed["revision"]["blocks"][0]["id"])
    assert texts(empty) == []
    with pytest.raises(DomainError, match="没有内容"):
        wb.finalize(empty["revision_id"])
    rebuilt = change(wb, empty, "insert_block", before_block_id=None, text="空稿重建")
    wb.finalize(rebuilt["revision_id"])
    assert texts(rebuilt) == ["空稿重建"]


def test_insert_source_requires_complete_current_edition_coverage_and_freezes_span(tmp_path):
    wb = Workbench(tmp_path / "p")
    original = add_source(wb, tmp_path / "orig.txt", "原有。")
    base = assemble(wb, original)
    extra = add_source(wb, tmp_path / "additional.txt", "〇甲乙丙丁〇")
    span = {"source_id": extra["id"], "block_id": extra["blocks"][0]["id"], "start": 1, "end": 5}
    book, edition = base["revision"]["book_id"], base["revision"]["edition_id"]
    other = wb.create_edition(book, "其他版")
    wb.assign(book, edition, [{**span, "end": 3}])
    with pytest.raises(DomainError, match="完整归属"):
        change(wb, base, "insert_source", source=span, before_block_id=None)
    assert wb.project.row("branches", base["branch_id"])["head_revision_id"] == base["revision_id"]
    wb.assign(book, edition, [{**span, "start": 3}])
    result = change(wb, base, "insert_source", source=span, before_block_id=None)
    new = result["revision"]["blocks"][-1]
    assert new["text"] == "甲乙丙丁"
    assert new["provenance"][0]["source"] == span
    assert set(result["revision"]["metadata"]["source_ids"]) == {extra["id"], original["id"]}
    wb.finalize(result["revision_id"])
    wb.assign(book, other["id"], [span])
    with pytest.raises(DomainError) as err:
        change(wb, result, "insert_source", source=span, before_block_id=None)
    assert err.value.code == "edition_conflict"
    assert wb.project.row("branches", base["branch_id"])["head_revision_id"] == result["revision_id"]
    composite = wb.assemble(book, [{"source_id": original["id"], "block_id": original["blocks"][0]["id"]}],
                            edition_id=edition, allow_composite=True)
    result = change(wb, composite, "insert_source", source=span, before_block_id=None)
    issue, = [i for i in result["revision"]["issues"] if i["code"] == "edition_conflict"]
    assert issue["severity"] == "warning" and issue["other_edition_ids"] == [other["id"]]
    wb.finalize(result["revision_id"])



def test_stale_or_invalid_actions_cannot_change_head(tmp_path):
    wb = Workbench(tmp_path / "p")
    source = add_source(wb, tmp_path / "three.md", "# 题名\n\n同一\r\n段落\n\n末段")
    base = assemble(wb, source)
    blocks = base["revision"]["blocks"]
    para = next(b for b in blocks if "同一" in b["text"])
    with pytest.raises(DomainError, match="普通正文"):
        change(wb, base, "split_block", block_id=blocks[0]["id"], offset=1)
    for offset in (True, 0, len(para["text"]), para["text"].index("\r") + 1):
        with pytest.raises(DomainError, match="拆分"):
            change(wb, base, "split_block", block_id=para["id"], offset=offset)
    with pytest.raises(DomainError, match="相邻"):
        change(wb, base, "join_blocks", block_id=blocks[0]["id"], next_block_id=blocks[-1]["id"])
    with pytest.raises(DomainError, match="锚点"):
        change(wb, base, "insert_block", before_block_id="unseen", text="x")
    with pytest.raises(DomainError, match="字段"):
        change(wb, base, "insert_block", text="x")
    ok = change(wb, base, "insert_block", before_block_id=None, text="有效")
    with pytest.raises(DomainError) as stale:
        change(wb, base, "remove_block", block_id=para["id"])
    assert stale.value.status == 409
    assert wb.project.row("branches", base["branch_id"])["head_revision_id"] == ok["revision_id"]


def test_authored_text_must_match_record_and_source_cannot_be_invented(tmp_path):
    wb = Workbench(tmp_path / "p")
    source = add_source(wb, tmp_path / "source.txt", "来源。")
    base = assemble(wb, source)
    result = change(wb, base, "insert_block", text="手写", before_block_id=None)
    saved = result["revision"]
    for field, value in (("text", "伪造"), ("actor", "伪造")):
        revision = copy.deepcopy(saved)
        if field == "text":
            revision["blocks"][-1][field] = value
        else:
            revision["blocks"][-1]["provenance"][0][field] = value
        with pytest.raises(DomainError, match="新增文字"):
            wb.validate_revision(revision)


def test_word_soft_break_edit_and_paragraph_join_export(tmp_path):
    wb = Workbench(tmp_path / "p")
    path = tmp_path / "manual-breaks.docx"
    with ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                         '<w:body><w:p><w:r><w:t>版</w:t><w:br/><w:t>面</w:t></w:r></w:p>'
                         '<w:p><w:r><w:t>分析。</w:t></w:r></w:p></w:body></w:document>')
    source = wb.source(wb.import_file(path)["source_id"])
    base = assemble(wb, source)
    assert texts(base) == ["版\n面", "分析。"]
    edit = wb.edit(base["branch_id"], base["revision_id"], [{"block_id": base["revision"]["blocks"][0]["id"],
                                                           "old_text": "\n", "start": 1, "end": 2, "text": ""}])
    left, right = edit["revision"]["blocks"]
    joined = change(wb, edit, "join_blocks", block_id=left["id"], next_block_id=right["id"])
    out = wb.export(joined["revision_id"], "txt", allow_draft=True)["report"]
    assert Path(out["output_path"]).read_text() == "版面分析。"


def test_concurrent_structural_writes_publish_only_one_child(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    wb = Workbench(tmp_path / "p")
    base = assemble(wb, add_source(wb, tmp_path / "source.txt", "旧段"))
    commit = wb._commit_edits
    ready = Barrier(2)

    def simultaneous(*args, **kwargs):
        ready.wait(timeout=5)
        return commit(*args, **kwargs)

    monkeypatch.setattr(wb, "_commit_edits", simultaneous)

    def attempt(text):
        try:
            return change(wb, base, "insert_block", before_block_id=None, text=text)["revision_id"]
        except DomainError as exc:
            assert exc.code == "revision_conflict" and exc.status == 409
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ("左", "右")))
    assert results.count(None) == 1
    winner = next(value for value in results if value)
    assert wb.project.row("branches", base["branch_id"])["head_revision_id"] == winner
    with wb.project.connect() as db:
        assert db.execute("SELECT count(*) FROM revisions WHERE parent_id=?", (base["revision_id"],)).fetchone()[0] == 1
    wb.validate_revision(wb.revision(winner))


def test_markdown_intervening_blank_block_can_be_explicitly_joined(tmp_path):
    wb = Workbench(tmp_path / "p")
    draft = assemble(wb, add_source(wb, tmp_path / "soft.md", "前半\n\n后半"))
    assert texts(draft) == ["前半\n", "\n", "后半"]
    for _ in range(2):
        left, right = draft["revision"]["blocks"][:2]
        draft = change(wb, draft, "join_blocks", block_id=left["id"], next_block_id=right["id"])
    assert texts(draft) == ["前半后半"]
    wb.finalize(draft["revision_id"])


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"])
@pytest.mark.parametrize("cursor_before", [True, False])
def test_split_consumes_exactly_one_adjacent_line_ending_and_preserves_indentation(tmp_path, ending, cursor_before):
    wb = Workbench(tmp_path / "p")
    left, right = "第😀一句。", "  第二句。"
    base = assemble(wb, add_source(wb, tmp_path / "source.txt", left + ending + right))
    original = base["revision"]["blocks"][0]
    offset = len(left) + (0 if cursor_before else len(ending))
    split = change(wb, base, "split_block", block_id=original["id"], offset=offset)
    assert texts(split) == [left, right]
    ranges = [b["provenance"][0] for b in split["revision"]["blocks"]]
    assert [(e["start"], e["end"]) for e in ranges] == [(0, len(left)), (len(left + ending), len(left + ending + right))]
    wb.finalize(split["revision_id"])
    expected = (left + "\n\n" + right).encode()
    for _ in range(2):
        assert Path(wb.export(split["revision_id"], "txt")["report"]["output_path"]).read_bytes() == expected


def test_split_with_consecutive_breaks_and_empty_sides():
    from yuecang.application.structure import split_ranges
    assert split_ranges("甲\r\n\n乙", 3) == (1, 3)
    assert split_ranges("甲 \n 乙", 2) == (2, 3)
    for text, position in (("\n甲", 1), ("乙\r\n", 1), ("甲\r\n乙", 2)):
        with pytest.raises(DomainError, match="拆分"):
            split_ranges(text, position)


@pytest.mark.parametrize("markup", ["- 一\n- 二", "1. 一\n2. 二", "> 引用\n> 两句", "<div>HTML</div>", "[ref]: /source"])
def test_markdown_structures_are_protected_in_old_new_and_edited_drafts(tmp_path, markup):
    from yuecang.application.structure import is_plain_paragraph, with_structure_capabilities
    from yuecang.storage.project import uid

    wb = Workbench(tmp_path / "p")
    base = assemble(wb, add_source(wb, tmp_path / "fragment.md", markup))
    block = base["revision"]["blocks"][0]
    assert block["type"] == "paragraph" and block["attributes"]["raw_markdown"]
    assert with_structure_capabilities(base["revision"])["blocks"][0]["can_structure_edit"] is False
    assert "can_structure_edit" not in base["revision"]["blocks"][0]
    assert not ReviewService(wb).create(base["revision_id"], mode="repair_breaks")["payload"]["blocks"][0]["plain_paragraph"]
    with pytest.raises(DomainError, match="普通正文"):
        change(wb, base, "split_block", block_id=block["id"], offset=1)
    legacy = {**block, "id": uid(), "attributes": {"raw_markdown": True}}
    assert not is_plain_paragraph(legacy)

    edited = wb.edit(base["branch_id"], base["revision_id"], [{"block_id": block["id"], "text": "普通的纯文字。"}])
    assert is_plain_paragraph(edited["revision"]["blocks"][0])
    split = change(wb, edited, "split_block", block_id=edited["revision"]["blocks"][0]["id"], offset=3)
    assert texts(split) == ["普通的", "纯文字。"]


def test_partial_markdown_selection_classified_from_selected_text(tmp_path):
    from yuecang.application.structure import is_plain_paragraph

    wb = Workbench(tmp_path / "p")
    src = add_source(wb, tmp_path / "part.md", "这段中间有 - 列表样式字符。")
    src_block = src["blocks"][0]
    selection = {"source_id": src["id"], "block_id": src_block["id"], "start": src_block["text"].index("-")}
    draft = wb.assemble(wb.create_book("片段")["id"], [selection])
    assert draft["revision"]["blocks"][0]["text"] == "- 列表样式字符。"
    assert not is_plain_paragraph(draft["revision"]["blocks"][0])


@pytest.mark.parametrize("hint", [{"markdown_block_type": "paragraph_open"}, {"suspect_breaks": [{"start": 2, "end": 3}]}])
def test_import_hints_do_not_make_identical_old_and_new_sources_different(hint):
    from yuecang.core.curation import structured
    from yuecang.core.source_analysis import align_fragments, span

    left = {"span": span("first", "a", 0, 5), "text": "早晨\n阳光"}
    right = {**left, "span": span("second", "b", 0, 5), "attributes": hint}
    assert not structured(right)
    assert [r["kind"] for r in align_fragments([left], [right])["rows"]] == ["exact_duplicate"]
