from collections import Counter
import json

import pytest

from test_workbench import library
from yuecang.application.find_replace import replace_matches
from yuecang.storage.project import DomainError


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
