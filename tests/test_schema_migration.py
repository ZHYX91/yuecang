"""Exercise real v1 files (including the earlier, smaller v1 schema) on disk."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3

import pytest

from yuecang.storage import DomainError, Project, maintenance, schema


def legacy_project(root):
    root.mkdir()
    identity = "test-v1-library"
    marker = {"kind": "yuecang-project", "schema_version": 1, "id": identity}
    (root / "project.json").write_text(json.dumps(marker), encoding="utf-8")
    payload = b"Synthetic archived manuscript"
    sha = hashlib.sha256(payload).hexdigest()
    directory = root / "objects" / sha[:2]
    directory.mkdir(parents=True)
    (directory / sha).write_bytes(payload)
    (root / "provider-key").write_text("test-only", encoding="utf-8")
    with closing(sqlite3.connect(root / "library.sqlite3")) as db:
        db.executescript(schema.SCHEMA)
        # These features arrived after the first release with a v1 marker.
        db.executescript("DROP TABLE revision_checkpoints; DROP TABLE reading_notes; DROP TABLE book_terms;"
                         "DELETE FROM meta WHERE key='term_generation'; DROP INDEX operations_output_revision;")
        db.executemany("INSERT INTO meta VALUES(?,?)", [
            ("schema_version", "1"), ("project_id", identity), ("settings", '{"ai":{},"storage":{}}'),
        ])
        db.execute("INSERT INTO objects VALUES(?,?,?,0)", (sha, len(payload), "asset"))
        db.execute("INSERT INTO sources(id,name,asset_sha,status,created) VALUES('source','demo.txt',?,'ready',0)", (sha,))
        db.execute("INSERT INTO object_refs VALUES('source','source',?,'asset')", (sha,))
        db.execute("INSERT INTO books(id,title,author,created) VALUES('book','合成稿','测试',0)")
        db.commit()
    return marker, sha


def marker_at(root):
    return json.loads((root / "project.json").read_text(encoding="utf-8"))


def database_schema(root):
    with closing(maintenance._readonly_db(root / "library.sqlite3")) as db:
        return (db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0],
                set(row[0] for row in db.execute("SELECT name FROM sqlite_master")))


def test_existing_v2_gains_query_indexes_without_changing_its_data(tmp_path):
    root = tmp_path / "existing-v2"
    project = Project(root)
    with project.transaction() as db:
        for name in schema.QUERY_INDEXES:
            db.execute(f"DROP INDEX {name}")
        db.execute("INSERT INTO jobs(id,kind,payload,input_key,created,updated) VALUES('job','analyze','{}','key',0,0)")
    project = Project(root)
    version, names = database_schema(root)
    assert version == "2" and schema.QUERY_INDEXES.keys() <= names
    assert project.row("jobs", "job")["input_key"] == "key"
    assert not list((root / "backups").iterdir())


def test_dangling_book_library_link_is_rejected(tmp_path):
    root, target = tmp_path / "linked-library", tmp_path / "missing-library"
    try:
        root.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("Host lacks symlink permission")
    with pytest.raises(DomainError) as failure:
        Project(root)
    assert failure.value.code == "linked_project"
    assert not target.exists()


def test_hardlinked_database_is_rejected_before_opening(tmp_path):
    project = Project(tmp_path / "library")
    alias = tmp_path / "alias"
    alias.mkdir()
    (alias / "project.json").write_bytes((project.root / "project.json").read_bytes())
    try:
        os.link(project.db_path, alias / project.db_path.name)
    except OSError:
        pytest.skip("Host lacks hardlink support")
    with pytest.raises(DomainError) as failure:
        Project(alias)
    assert failure.value.code == "database_path"
    assert not (alias / "tmp").exists()


def test_upgrade_backups_can_restore_earliest_v1_schema_and_its_content(tmp_path):
    # Exercise SQLite URI escaping with characters valid on both platforms.
    # A literal query marker is only a valid filename character on POSIX.
    root = tmp_path / ("旧版 #1%25" + ("?" if os.name != "nt" else ""))
    marker, sha = legacy_project(root)
    project = Project(root)
    assert project.meta("schema_version") == "2" and marker_at(root)["id"] == marker["id"]
    version, names = database_schema(root)
    assert version == "2" and {"revision_checkpoints", "reading_notes", "book_terms", "operations_output_revision"} <= names
    assert maintenance.verify_project(project)["objects"] == 1
    [backup] = list((root / "backups").iterdir())
    assert marker_at(backup) == marker
    assert maintenance.verify_snapshot(backup)["schema_version"] == 1
    assert "book_terms" not in database_schema(backup)[1]
    assert not (backup / "provider-key").exists()
    assert Project(root).meta("project_id") == marker["id"]
    assert list((root / "backups").iterdir()) == [backup]
    restored = tmp_path / "restored"
    assert maintenance.restore_project(backup, restored)["ok"]
    assert marker_at(restored) == marker_at(root)
    assert not list((restored / "backups").iterdir())
    assert Project(restored).object_path(sha).read_bytes() == project.object_path(sha).read_bytes()
    with Project(restored).connect() as db:
        assert db.execute("SELECT title FROM books WHERE id='book'").fetchone()[0] == "合成稿"
    assert database_schema(backup)[0] == "1"
    assert maintenance.verify_snapshot(backup)["schema_version"] == 1


def test_cli_verify_checks_v1_in_place_without_migrating(tmp_path, monkeypatch):
    from yuecang.cli import main
    root = tmp_path / "library"
    marker, _ = legacy_project(root)
    with monkeypatch.context() as patch:
        patch.setattr("sys.argv", ["yuecang", "--project", str(root), "verify"])
        assert main() == 0
    assert marker_at(root) == marker
    assert database_schema(root)[0] == "1"
    assert not (root / "backups").exists()


def test_error_halfway_through_ddl_leaves_v1_schema_and_restorable_backup(tmp_path, monkeypatch):
    root = tmp_path / "library"
    marker, _ = legacy_project(root)
    before = database_schema(root)
    with monkeypatch.context() as patch:
        patch.setattr(schema, "CATALOG_INDEXES", schema.CATALOG_INDEXES + "CREATE INDEX bad ON missing_table(id);\n")
        with pytest.raises(sqlite3.OperationalError, match="missing_table"):
            Project(root)
    assert database_schema(root) == before and marker_at(root) == marker
    [backup] = list((root / "backups").iterdir())
    assert maintenance.verify_snapshot(backup)["project_id"] == marker["id"]
    assert Project(root).meta("schema_version") == "2"


def test_failed_backup_preserves_original_schema(tmp_path, monkeypatch):
    root = tmp_path / "library"
    marker, _ = legacy_project(root)
    before = database_schema(root)

    def disk_full(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(maintenance, "_copy_verified", disk_full)
    with pytest.raises(OSError, match="disk full"):
        Project(root)
    assert database_schema(root) == before and marker_at(root) == marker
    assert not list((root / "backups").iterdir())


def test_restart_completes_committed_upgrade_after_marker_replace_failure(tmp_path, monkeypatch):
    root = tmp_path / "library"
    marker, _ = legacy_project(root)

    def interrupted(*args):
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(schema, "_replace_marker", interrupted)
        with pytest.raises(OSError, match="interrupted"):
            Project(root)
    [backup] = list((root / "backups").iterdir())
    assert marker_at(root) == marker
    assert database_schema(root)[0] == "2"
    Project(root)
    assert marker_at(root) == dict(marker, schema_version=2)
    assert list((root / "backups").iterdir()) == [backup]


@pytest.mark.parametrize("marker_version,db_version", [(1, 2), (2, 1), (3, 3), (True, 1)])
def test_mismatched_or_unknown_versions_are_left_intact(tmp_path, marker_version, db_version):
    root = tmp_path / "library"
    marker, _ = legacy_project(root)
    with closing(sqlite3.connect(root / "library.sqlite3")) as db:
        db.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(db_version),))
        db.commit()
    (root / "project.json").write_text(json.dumps(dict(marker, schema_version=marker_version)), encoding="utf-8")
    before = database_schema(root)
    with pytest.raises(DomainError) as error:
        Project(root)
    assert error.value.code == "schema_version"
    assert database_schema(root) == before
    assert not (root / "backups").exists()


def test_concurrent_maintenance_cannot_migrate(tmp_path):
    root = tmp_path / "library"
    marker, _ = legacy_project(root)
    with maintenance._maintenance_lock(root), pytest.raises(DomainError) as error:
        Project(root)
    assert error.value.code == "maintenance_busy"
    assert marker_at(root) == marker and database_schema(root)[0] == "1"
    assert Project(root).meta("schema_version") == "2"


def test_existing_query_shapes_use_indexes_after_upgrade(tmp_path):
    root = tmp_path / "library"
    legacy_project(root)
    queries = {
        "revisions_book_edition": "SELECT * FROM revisions WHERE book_id=? AND edition_id=? ORDER BY rowid DESC LIMIT 12",
        "editions_book": "SELECT * FROM editions WHERE book_id=? ORDER BY rowid LIMIT 1",
        "branches_book": "SELECT * FROM branches WHERE book_id=? ORDER BY rowid DESC LIMIT 15",
        "branches_head": "SELECT id FROM branches WHERE head_revision_id=?",
        "assignments_book_edition_source": "SELECT source_id,block_id,start,end FROM assignments WHERE book_id=? AND edition_id=?",
        "proposals_request_state": "SELECT id FROM proposals WHERE request_id=? AND state=?",
        "proposals_state_revision_branch": "SELECT request_id FROM proposals WHERE state='pending' AND revision_id=? AND branch_id=?",
        "candidates_source_kind_created": "SELECT id FROM candidates WHERE source_id=? AND kind='source_review' ORDER BY created DESC LIMIT 100",
    }

    def plans():
        with closing(maintenance._readonly_db(root / "library.sqlite3")) as db:
            return {name: [r[3] for r in db.execute("EXPLAIN QUERY PLAN " + sql, ("id",) * sql.count("?"))]
                    for name, sql in queries.items()}

    before = plans()
    Project(root)
    after = plans()
    for name in queries:
        assert all("SEARCH " not in item for item in before[name]), before[name]
        assert any("SEARCH " in item and name in item for item in after[name]), after[name]


def test_rejected_snapshot_does_not_commit_an_unrestorable_upgrade(tmp_path, monkeypatch):
    root = tmp_path / "v1"
    marker, _ = legacy_project(root)
    # Exercise the same directory-entry ceiling as restore on a small fixture.
    monkeypatch.setattr(maintenance, "MAX_TREE_FILES", 3)
    with pytest.raises(DomainError) as failure:
        Project(root)
    assert failure.value.code == "maintenance_limit"
    assert marker_at(root) == marker and database_schema(root)[0] == "1"


def test_opening_snapshot_as_a_library_preserves_original_backup(tmp_path):
    root = tmp_path / "v1"
    legacy_project(root)
    upgraded = Project(root)
    backup = next((root / "backups").iterdir())
    latest = maintenance.backup_project(upgraded)["path"]
    for snapshot in (backup, Path(latest)):
        before = maintenance.verify_snapshot(snapshot)
        for command in (Project, maintenance.verify_project):
            with pytest.raises(DomainError) as failure:
                command(snapshot)
            assert failure.value.code == "snapshot_directory"
        assert maintenance.verify_snapshot(snapshot) == before


def test_restore_preserves_a_book_committed_by_a_concurrent_opener(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from yuecang.application.service import Workbench

    root, destination = tmp_path / "v1", tmp_path / "restored"
    legacy_project(root)
    Project(root)
    snapshot = next((root / "backups").iterdir())
    copying, resume = Event(), Event()
    copy = maintenance._copy_verified

    def first_copy(*args, **kwargs):
        copying.set()
        assert resume.wait(10)
        return copy(*args, **kwargs)

    monkeypatch.setattr(maintenance, "_copy_verified", first_copy)
    with ThreadPoolExecutor() as executor:
        future = executor.submit(maintenance.restore_project, snapshot, destination)
        try:
            assert copying.wait(10)
            writer = Workbench(destination)
            book = writer.create_book("恢复期间由其他进程保存的图书")
        finally:
            resume.set()
        with pytest.raises(DomainError) as failure:
            future.result(10)
    assert failure.value.code == "destination_exists"
    assert Project(destination).row("books", book["id"])["title"] == "恢复期间由其他进程保存的图书"
    assert not list(tmp_path.glob(".yuecang-restore-*"))
    assert maintenance.verify_snapshot(snapshot)["schema_version"] == 1


def interrupted_new_library(root, monkeypatch):
    with monkeypatch.context() as patch:
        def stop_before_publication(*args):
            raise OSError("interrupted")
        patch.setattr(schema, "_replace_marker", stop_before_publication)
        with pytest.raises(OSError, match="interrupted"):
            Project(root)
    assert not (root / "project.json").exists()
    return maintenance._json(root / schema.CREATION_MARKER)


def test_restart_publishes_only_the_committed_new_library(tmp_path, monkeypatch):
    root = tmp_path / "new"
    marker = interrupted_new_library(root, monkeypatch)
    project = Project(root)
    assert project.meta("project_id") == marker["id"] and marker_at(root) == marker
    assert not (root / schema.CREATION_MARKER).exists()
    assert project.meta("pending_creation") is None
    assert maintenance.verify_project(project)["objects"] == 0


@pytest.mark.parametrize("change", ["wrong_intent", "missing_intent", "no_db_proof", "contains_book"])
def test_markerless_database_is_not_published_without_both_proofs_and_empty_content(tmp_path, monkeypatch, change):
    root = tmp_path / "new"
    marker = interrupted_new_library(root, monkeypatch)
    intent = root / schema.CREATION_MARKER
    if change == "wrong_intent":
        intent.write_text(json.dumps(dict(marker, id="another")), encoding="utf-8")
    elif change == "missing_intent":
        intent.unlink()
    else:
        with closing(sqlite3.connect(root / "library.sqlite3")) as db:
            if change == "no_db_proof":
                db.execute("DELETE FROM meta WHERE key='pending_creation'")
            else:
                db.execute("INSERT INTO books(id,title,author,created) VALUES('other','已保存','',0)")
            db.commit()
    with pytest.raises(DomainError):
        Project(root)
    assert not (root / "project.json").exists()
    if change == "contains_book":
        with closing(maintenance._readonly_db(root / "library.sqlite3")) as db:
            assert db.execute("SELECT title FROM books WHERE id='other'").fetchone()[0] == "已保存"


@pytest.mark.parametrize("upgrade", [False, True])
def test_backup_cannot_replace_a_library_created_before_publication(tmp_path, monkeypatch, upgrade):
    from yuecang.application.service import Workbench

    root = tmp_path / "source"
    if upgrade:
        legacy_project(root)
    else:
        project = Project(root)
    publish = maintenance._publish_directory
    written = []

    def other_opener(staged, destination):
        # New public names are still absent during copying. Private preparation
        # paths, even when enumerated, cannot become an editable library.
        assert not destination.exists()
        with pytest.raises(DomainError) as blocked:
            Workbench(staged)
        assert blocked.value.code == "maintenance_directory"
        writer = Workbench(destination)
        book = writer.create_book("其他打开者的新书")
        written.append((destination, book["id"]))
        return publish(staged, destination)

    monkeypatch.setattr(maintenance, "_publish_directory", other_opener)
    with pytest.raises(DomainError) as conflict:
        if upgrade:
            Project(root)
        else:
            maintenance.backup_project(project, tmp_path / "backup")
    assert conflict.value.code == "destination_exists"
    [(destination, book_id)] = written
    assert Project(destination).row("books", book_id)["title"] == "其他打开者的新书"
    assert database_schema(root)[0] == ("1" if upgrade else "2")
    assert not list(destination.parent.glob(".yuecang-snapshot-*"))
