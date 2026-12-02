from collections import Counter
import json
from zipfile import ZipFile

import pytest

from test_workbench import library
from yuecang.application.editorial_checks import quality_report
from yuecang.application.find_replace import replace_matches
from yuecang.storage.project import DomainError


def test_manual_text_edits_cannot_record_unverified_evidence(library):
    wb, source, _, draft = library
    branch, revision = draft["branch_id"], draft["revision_id"]
    block = draft["revision"]["blocks"][0]
    edit = {"block_id": block["id"], "text": "修改后的文字"}
    span = {"source_id": source["id"], "block_id": source["blocks"][0]["id"], "start": 0, "end": 1}

    for operation, code in (
        (None, "edit_operation"),
        ({**edit, "text": "\ud800"}, "edit_span"),
        ({**edit, "evidence": None}, "edit_evidence"),
        ({**edit, "evidence": [span]}, "edit_evidence"),
        ({**edit, "manuscript_basis": {"revision_id": revision}}, "edit_evidence"),
    ):
        with pytest.raises(DomainError) as error:
            wb.edit(branch, revision, [operation])
        assert error.value.code == code
        assert wb.project.row("branches", branch)["head_revision_id"] == revision

    saved = wb.edit(branch, revision, [edit])["revision"]
    assert saved["changes"][0]["payload"]["evidence"] == []
    wb.validate_revision(saved)


def test_resource_bearing_paragraph_can_enter_a_manuscript_only_as_a_whole(library, tmp_path):
    wb, _, book, draft = library
    file = tmp_path / "illustrated.docx"
    with ZipFile(file, "w") as archive:
        archive.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
                         ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                         '<w:body><w:p><w:r><w:t>甲乙</w:t><w:drawing><blip r:embed="rId1"/></w:drawing>'
                         '<w:t>丙丁</w:t></w:r></w:p></w:body></w:document>')
        archive.writestr("word/_rels/document.xml.rels", '<Relationships><Relationship Id="rId1" '
                         'Target="media/picture.png"/></Relationships>')
        archive.writestr("word/media/picture.png", b"synthetic image bytes for extraction")
    source = wb.source(wb.import_file(file)["source_id"])
    block, = source["blocks"]
    assert block["type"] == "paragraph" and block["text"] == "甲乙丙丁" and block["resources"]
    whole = {"source_id": source["id"], "block_id": block["id"]}
    partial = {**whole, "start": 0, "end": 2}
    wb.assign(book["id"], spans=[partial])
    with pytest.raises(DomainError, match="整块选入"):
        wb.assemble(book["id"], [partial])

    branch, revision = draft["branch_id"], draft["revision_id"]
    with pytest.raises(DomainError, match="整块选入"):
        wb.edit_structure(branch, revision, {"type": "insert_source", "source": partial, "before_block_id": None})
    assert wb.project.row("branches", branch)["head_revision_id"] == revision

    assembled = wb.assemble(book["id"], [whole])["revision"]
    inserted = wb.edit_structure(branch, revision, {"type": "insert_source", "source": whole, "before_block_id": None})["revision"]
    for frozen in (assembled, inserted):
        assert frozen["blocks"][-1]["resources"] == block["resources"]
        wb.validate_revision(frozen)


@pytest.mark.parametrize("text", ["", " \t\n　"])
def test_empty_or_blank_manuscript_cannot_be_finalized_or_exported(library, text):
    wb, _, _, _ = library
    draft = wb.create_original(title="合成写作")
    branch, root = draft["branch_id"], draft["revision_id"]
    first = wb.edit_structure(branch, root, {"type": "insert_block", "before_block_id": None, "text": "正文"})
    block, = first["revision"]["blocks"]
    revision = wb.edit(branch, first["revision_id"], [{"block_id": block["id"], "text": text}])["revision_id"]

    assert quality_report(wb, revision, "markdown")["counts"]["empty"] == 1
    with pytest.raises(DomainError, match="整理稿没有内容"):
        wb.finalize(revision)
    with pytest.raises(DomainError, match="整理稿没有内容"):
        wb.export(revision, "markdown", allow_draft=True)
    assert wb.revision(revision, summary=True)["status"] == "draft"


def test_image_only_manuscript_counts_as_content(library, tmp_path):
    from PIL import Image

    wb, _, book, _ = library
    file = tmp_path / "figure.png"
    Image.new("RGB", (2, 2), "white").save(file)
    source = wb.source(wb.import_file(file)["source_id"])
    block, = source["blocks"]
    assert block["text"] == "" and block["resources"]
    revision = wb.assemble(book["id"], [{"source_id": source["id"], "block_id": block["id"]}])["revision_id"]
    assert "empty" not in quality_report(wb, revision, "epub")["counts"]
    assert wb.finalize(revision)["status"] == "final"


def test_table_only_manuscript_counts_as_content(library, tmp_path):
    wb, _, book, _ = library
    file = tmp_path / "blank-form.docx"
    with ZipFile(file, "w") as archive:
        archive.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                         '<w:body><w:tbl><w:tr><w:tc><w:p/></w:tc></w:tr></w:tbl></w:body></w:document>')
    source = wb.source(wb.import_file(file)["source_id"])
    block, = source["blocks"]
    assert block["text"] == "" and block["attributes"]["rows"] == [[""]]
    revision = wb.assemble(book["id"], [{"source_id": source["id"], "block_id": block["id"]}])["revision_id"]
    assert "empty" not in quality_report(wb, revision, "epub")["counts"]
    assert wb.finalize(revision)["status"] == "final"


def test_validate_reuses_source_and_resource_within_one_call_only(library, monkeypatch):
    wb, source, _, draft = library
    revision = draft["revision"]
    resource = wb.project.put_json({"figure": "合成插图"}, "resource")
    for block in revision["blocks"]:
        block["resources"].append({"sha256": resource})
    calls = Counter()
    connect, read, hash_file = wb.project.connect, wb.project.read_json, wb.project.hash_file

    def count_connect():
        calls["connection"] += 1
        return connect()

    def count_read(sha):
        calls[sha] += 1
        return read(sha)

    def count_hash(path):
        calls[path] += 1
        return hash_file(path)

    monkeypatch.setattr(wb.project, "connect", count_connect)
    monkeypatch.setattr(wb.project, "read_json", count_read)
    monkeypatch.setattr(wb.project, "hash_file", count_hash)
    wb.validate_revision(revision)
    resource_path = wb.project.object_path(resource)
    assert calls == {source["blocks_sha"]: 1, resource_path: 1, "connection": 1}
    resource_path.write_bytes(b"corrupted")
    with pytest.raises(DomainError, match="资源哈希"):
        wb.validate_revision(revision)


def test_unreferenced_ancestor_is_still_authenticated_without_decoding_it(library, monkeypatch):
    wb, _, _, draft = library
    base_sha = draft["revision"]["document_sha"]
    for _ in range(2):
        draft = wb.edit_structure(draft["branch_id"], draft["revision_id"], {
            "type": "remove_block", "block_id": draft["revision"]["blocks"][-1]["id"],
        })
    read = wb.project.read_json

    def read_needed(sha):
        assert sha != base_sha
        return read(sha)

    monkeypatch.setattr(wb.project, "read_json", read_needed)
    wb.validate_revision(draft["revision"])
    wb.project.object_path(base_sha).write_bytes(b"[]")
    with pytest.raises(DomainError, match="内容对象哈希"):
        wb.finalize(draft["revision_id"])


def test_removed_pure_deletion_is_replayed_in_history(library):
    wb, _, _, draft = library
    first = draft["revision"]["blocks"][0]
    deleted = replace_matches(wb, draft["branch_id"], draft["revision_id"], first["text"][:1], "",
                              [{"block_id": first["id"], "start": 0}])
    removed = wb.edit_structure(draft["branch_id"], deleted["revision_id"], {
        "type": "remove_block", "block_id": deleted["revision"]["blocks"][0]["id"],
    })
    wb.validate_revision(removed["revision"])
    op = deleted["revision"]["changes"][0]
    with wb.project.transaction() as db:
        db.execute("UPDATE operations SET payload=? WHERE id=?",
                   (json.dumps({**op["payload"], "old_text": "伪造"}), op["id"]))
    with pytest.raises(DomainError, match="查找替换"):
        wb.validate_revision(removed["revision"])
