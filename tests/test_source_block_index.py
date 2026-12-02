import hashlib
import io

import pytest

from yuecang.application.revision_pages import DocumentIndex
from yuecang.application.service import Workbench
from yuecang.application.source_block_index import freeze_source_blocks
from yuecang.storage.project import DomainError, canonical


def imported_source(tmp_path):
    wb = Workbench(tmp_path / "library")
    path = tmp_path / "source.txt"
    path.write_text("\n".join(f"校对第 {n} 段 😀。" for n in range(80)), encoding="utf-8")
    sid = wb.import_file(path, txt_layout="lines")["source_id"]
    sha = wb.project.row("sources", sid)["blocks_sha"]
    return wb, sha, wb.project.read_json(sha)


def test_import_freezes_one_seek_index_without_rereading_extraction(tmp_path, monkeypatch):
    def unexpected_scan(*args, **kwargs):
        pytest.fail("The persisted extraction index should cover this request")

    monkeypatch.setattr(DocumentIndex, "build", unexpected_scan)
    wb, sha, expected = imported_source(tmp_path)
    assert wb.project.object_path(sha).read_bytes() == canonical(expected).encode()

    reopened = Workbench(wb.project.root)
    with reopened.sources.indexes.open(sha) as (file, index):
        text = "\n".join(block["text"] for block in expected)
        assert index.text_sha == hashlib.sha256(text.encode()).hexdigest()
        assert index.text_length == len(text)
        number = index.positions[expected[-1]["id"]]
        assert index.block(file, number) == expected[-1]
        assert index.text_hash(number) == hashlib.sha256(expected[-1]["text"].encode()).digest()
        assert text[index.text_offsets[number]:] == expected[-1]["text"]


def test_existing_sources_rebuild_once_and_reject_external_object_changes(tmp_path, monkeypatch):
    wb, sha, expected = imported_source(tmp_path)
    with wb.project.transaction() as db:
        db.execute("DROP TABLE source_block_indexes")
    scans = []
    build = DocumentIndex.build

    def record_scan(file, checksum, **kwargs):
        scans.append(checksum)
        return build(file, checksum, **kwargs)

    monkeypatch.setattr(DocumentIndex, "build", record_scan)
    for _ in range(2):
        reopened = Workbench(wb.project.root)
        with reopened.sources.indexes.open(sha) as (file, index):
            assert index.block(file, 0) == expected[0]
    assert scans == [sha]

    with wb.project.transaction() as db:
        db.execute("UPDATE source_block_indexes SET payload=? WHERE blocks_sha=?", (b"bad index", sha))
    with Workbench(wb.project.root).sources.indexes.open(sha) as (file, index):
        assert index.block(file, 0) == expected[0]
    assert scans == [sha, sha]

    path = wb.project.object_path(sha)
    original = path.read_bytes()
    tail = expected[-1]["text"]
    corrupt = original.replace(tail.encode(), tail.replace("79", "xx").encode())
    assert corrupt != original and len(corrupt) == len(original)
    path.write_bytes(corrupt)
    with pytest.raises(DomainError, match="哈希"):
        with Workbench(wb.project.root).sources.indexes.open(sha):
            pytest.fail("Data changed outside the preview page must be rejected")


def test_text_windows_bound_physical_reads_and_check_escaped_unicode(tmp_path):
    class MeasuredFile(io.BytesIO):
        bytes_read = 0

        def read(self, size=-1):
            chunk = super().read(size)
            self.bytes_read += len(chunk)
            return chunk

    text = '甲😀\\\n"\t\x01é' * 80_000
    block = {"id": "source-block", "type": "code", "text": text, "locator": {"page": 1},
             "attributes": {"text": 'a nested text key may precede the actual text'}}
    payload, prepared = freeze_source_blocks([block])
    index = Workbench(tmp_path / "library").sources.indexes
    sha = index.project.put_bytes(payload, "extraction")
    with index.project.transaction() as db:
        index.publish(db, sha, prepared)
        # A deployed v1 cache must rebuild in place on first access.
        db.execute("UPDATE source_block_indexes SET version=1 WHERE blocks_sha=?", (sha,))
    with index.open(sha) as (_, blocks):
        reader = MeasuredFile(payload)
        ranges = ((8190, 8195), (len(text) - 9, len(text)))
        fields, spans = blocks.excerpts(reader, 0, *ranges)
        assert fields == {"id": "source-block", "type": "code", "locator": {"page": 1}}
        assert spans == [text[a:z] for a, z in ranges]
        assert reader.bytes_read < len(payload) // 10
        reader.seek(blocks.document.starts[0] + blocks.windows[0].offsets[1])
        reader.write(b"!")
        with pytest.raises(DomainError, match="哈希"):
            blocks.excerpts(reader, 0, (8192, 8193))
    with index.project.connect() as db:
        assert db.execute("SELECT version FROM source_block_indexes WHERE blocks_sha=?", (sha,)).fetchone()[0] == 2
