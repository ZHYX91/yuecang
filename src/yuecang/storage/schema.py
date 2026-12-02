"""Book-library schema creation, version checks and transactional upgrades."""
from __future__ import annotations

from contextlib import closing
import os
import sqlite3

from .project import DomainError, canonical, linked, uid

SCHEMA_VERSION = 2
SUPPORTED_VERSIONS = (1, 2)
CREATION_MARKER = "project.creating.json"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS objects(sha TEXT PRIMARY KEY,size INTEGER NOT NULL,kind TEXT NOT NULL,created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS object_refs(owner TEXT NOT NULL,owner_id TEXT NOT NULL,sha TEXT NOT NULL REFERENCES objects(sha),role TEXT NOT NULL,PRIMARY KEY(owner,owner_id,sha,role));
CREATE TABLE IF NOT EXISTS sources(id TEXT PRIMARY KEY,asset_sha TEXT NOT NULL REFERENCES objects(sha),name TEXT NOT NULL,status TEXT NOT NULL,blocks_sha TEXT REFERENCES objects(sha),block_count INTEGER NOT NULL DEFAULT 0,metadata TEXT NOT NULL DEFAULT '{}',issues TEXT NOT NULL DEFAULT '[]',parser TEXT NOT NULL DEFAULT '',created REAL NOT NULL,UNIQUE(asset_sha,parser));
CREATE TABLE IF NOT EXISTS imports(id TEXT PRIMARY KEY,source_id TEXT NOT NULL REFERENCES sources(id),name TEXT NOT NULL,created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS fingerprints(source_id TEXT NOT NULL REFERENCES sources(id),token TEXT NOT NULL,PRIMARY KEY(source_id,token));
CREATE INDEX IF NOT EXISTS fingerprints_token ON fingerprints(token);
CREATE TABLE IF NOT EXISTS books(id TEXT PRIMARY KEY,title TEXT NOT NULL,author TEXT NOT NULL,language TEXT NOT NULL DEFAULT 'zh',default_revision_id TEXT,version INTEGER NOT NULL DEFAULT 0,created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS editions(id TEXT PRIMARY KEY,book_id TEXT NOT NULL REFERENCES books(id),label TEXT NOT NULL,language TEXT NOT NULL,translator TEXT NOT NULL DEFAULT '',metadata TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS assignments(id TEXT PRIMARY KEY,source_id TEXT NOT NULL REFERENCES sources(id),block_id TEXT NOT NULL,start INTEGER NOT NULL,end INTEGER NOT NULL,book_id TEXT NOT NULL REFERENCES books(id),edition_id TEXT NOT NULL REFERENCES editions(id),created REAL NOT NULL,UNIQUE(source_id,block_id,start,end,book_id,edition_id));
CREATE TABLE IF NOT EXISTS dispositions(id TEXT PRIMARY KEY,source_id TEXT NOT NULL REFERENCES sources(id),block_id TEXT NOT NULL,start INTEGER NOT NULL,end INTEGER NOT NULL,kind TEXT NOT NULL,reason TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS revisions(id TEXT PRIMARY KEY,book_id TEXT NOT NULL REFERENCES books(id),edition_id TEXT NOT NULL REFERENCES editions(id),parent_id TEXT REFERENCES revisions(id),document_sha TEXT NOT NULL REFERENCES objects(sha),metadata TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'draft',issues TEXT NOT NULL DEFAULT '[]',created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS branches(id TEXT PRIMARY KEY,book_id TEXT NOT NULL REFERENCES books(id),name TEXT NOT NULL,head_revision_id TEXT REFERENCES revisions(id),version INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS operations(id TEXT PRIMARY KEY,input_revision TEXT REFERENCES revisions(id),output_revision TEXT NOT NULL REFERENCES revisions(id),actor TEXT NOT NULL,request_id TEXT,payload TEXT NOT NULL,created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS operations_output_revision ON operations(output_revision);
CREATE TABLE IF NOT EXISTS revision_checkpoints(id TEXT PRIMARY KEY,branch_id TEXT NOT NULL REFERENCES branches(id),revision_id TEXT NOT NULL REFERENCES revisions(id),name TEXT NOT NULL,created REAL NOT NULL,UNIQUE(branch_id,name));
CREATE INDEX IF NOT EXISTS checkpoints_branch_created ON revision_checkpoints(branch_id,created DESC,id);
CREATE TABLE IF NOT EXISTS review_requests(id TEXT PRIMARY KEY,revision_id TEXT NOT NULL REFERENCES revisions(id),branch_id TEXT NOT NULL REFERENCES branches(id),payload_sha TEXT NOT NULL REFERENCES objects(sha),response_sha TEXT REFERENCES objects(sha),status TEXT NOT NULL,provider TEXT NOT NULL,created REAL NOT NULL,UNIQUE(revision_id,branch_id,payload_sha,provider));
CREATE TABLE IF NOT EXISTS proposals(id TEXT PRIMARY KEY,request_id TEXT NOT NULL REFERENCES review_requests(id),revision_id TEXT NOT NULL REFERENCES revisions(id),branch_id TEXT NOT NULL REFERENCES branches(id),operations TEXT NOT NULL,reason TEXT NOT NULL,risk TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'pending',created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,kind TEXT NOT NULL,payload TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'queued',progress REAL NOT NULL DEFAULT 0,attempt INTEGER NOT NULL DEFAULT 0,token TEXT,lease_until REAL,checkpoint TEXT NOT NULL DEFAULT '{}',result TEXT,error TEXT,input_key TEXT NOT NULL,created REAL NOT NULL,updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state,created);
CREATE TABLE IF NOT EXISTS exports(id TEXT PRIMARY KEY,revision_id TEXT NOT NULL REFERENCES revisions(id),format TEXT NOT NULL,path TEXT NOT NULL,report TEXT NOT NULL,created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS candidates(id TEXT PRIMARY KEY,source_id TEXT NOT NULL REFERENCES sources(id),other_source_id TEXT,kind TEXT NOT NULL,evidence TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'pending',created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS reading_notes(id TEXT PRIMARY KEY,branch_id TEXT NOT NULL REFERENCES branches(id),revision_id TEXT NOT NULL REFERENCES revisions(id),block_id TEXT NOT NULL,start INTEGER NOT NULL,end INTEGER NOT NULL,body TEXT NOT NULL,anchors TEXT NOT NULL,state TEXT NOT NULL CHECK(state IN ('open','resolved')),created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS reading_notes_origin ON reading_notes(branch_id,revision_id);
CREATE TABLE IF NOT EXISTS book_terms(id TEXT PRIMARY KEY,book_id TEXT NOT NULL REFERENCES books(id),spelling TEXT NOT NULL,preferred TEXT NOT NULL,UNIQUE(book_id,spelling));
CREATE TABLE IF NOT EXISTS reservations(id TEXT PRIMARY KEY,kind TEXT NOT NULL,bytes INTEGER NOT NULL CHECK(bytes>=0),owner TEXT NOT NULL,created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,kind TEXT NOT NULL,object_id TEXT NOT NULL,payload TEXT NOT NULL,created REAL NOT NULL);
INSERT OR IGNORE INTO meta VALUES('term_generation','0');
CREATE TRIGGER IF NOT EXISTS book_terms_insert_generation AFTER INSERT ON book_terms BEGIN UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='term_generation'; END;
CREATE TRIGGER IF NOT EXISTS book_terms_delete_generation AFTER DELETE ON book_terms BEGIN UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='term_generation'; END;
INSERT OR IGNORE INTO meta VALUES('assignment_generation','0');
INSERT OR IGNORE INTO meta VALUES('disposition_generation','0');
CREATE TRIGGER IF NOT EXISTS assignments_insert_generation AFTER INSERT ON assignments BEGIN UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='assignment_generation'; END;
CREATE TRIGGER IF NOT EXISTS assignments_update_generation AFTER UPDATE ON assignments BEGIN UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='assignment_generation'; END;
CREATE TRIGGER IF NOT EXISTS assignments_delete_generation AFTER DELETE ON assignments BEGIN UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='assignment_generation'; END;
CREATE TRIGGER IF NOT EXISTS dispositions_insert_generation AFTER INSERT ON dispositions BEGIN UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='disposition_generation'; END;
CREATE TRIGGER IF NOT EXISTS dispositions_update_generation AFTER UPDATE ON dispositions BEGIN UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='disposition_generation'; END;
CREATE TRIGGER IF NOT EXISTS dispositions_delete_generation AFTER DELETE ON dispositions BEGIN UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='disposition_generation'; END;
"""

# The v1 schema gained additive tables while its version was still 1. Replay
# its idempotent definitions before applying the explicit versioned upgrade.
CATALOG_INDEXES = """
CREATE INDEX revisions_book_edition ON revisions(book_id,edition_id);
CREATE INDEX editions_book ON editions(book_id);
CREATE INDEX branches_book ON branches(book_id);
CREATE INDEX branches_head ON branches(head_revision_id);
CREATE INDEX assignments_book_edition_source ON assignments(book_id,edition_id,source_id);
CREATE INDEX proposals_request_state ON proposals(request_id,state);
CREATE INDEX proposals_state_revision_branch ON proposals(state,revision_id,branch_id);
CREATE INDEX candidates_source_kind_created ON candidates(source_id,kind,created DESC);
"""

QUERY_INDEXES = {
    "object_refs_sha": "CREATE INDEX IF NOT EXISTS object_refs_sha ON object_refs(sha)",
    "jobs_input_key": "CREATE INDEX IF NOT EXISTS jobs_input_key ON jobs(kind,input_key,created DESC)",
    "jobs_review_request": """CREATE INDEX IF NOT EXISTS jobs_review_request
                              ON jobs(json_extract(payload,'$.request_id'),created DESC,id DESC) WHERE kind='review'""",
    "dispositions_source_block": "CREATE INDEX IF NOT EXISTS dispositions_source_block ON dispositions(source_id,block_id,start)",
}

ADDITIVE_SCHEMA = {
    **QUERY_INDEXES,
    "source_block_indexes": """CREATE TABLE IF NOT EXISTS source_block_indexes(
        blocks_sha TEXT PRIMARY KEY REFERENCES objects(sha) ON DELETE CASCADE,
        version INTEGER NOT NULL, file_identity TEXT NOT NULL, payload BLOB NOT NULL, checksum BLOB NOT NULL)""",
}


def _missing_additions(db):
    return ADDITIVE_SCHEMA.keys() - {row[0] for row in db.execute("SELECT name FROM sqlite_schema")}


def _ensure_additions(project, missing):
    # Optional query structures leave the v2 backup format intact.
    if missing:
        with project.transaction() as db:
            for name in sorted(missing):
                db.execute(ADDITIVE_SCHEMA[name])


def _statements(db, script):
    # executescript implicitly commits an existing transaction.
    statement = ""
    for line in script.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            db.execute(statement)
            statement = ""
    if statement.strip():
        raise RuntimeError("Incomplete schema statement")


def _ensure_directories(root):
    for name in ("objects", "tmp", "exports", "backups", "logs"):
        target = root / name
        if linked(target):
            raise DomainError("linked_directory", "项目子目录不能是链接")
        target.mkdir(exist_ok=True)


def _replace_marker(root, marker):
    from .maintenance import _sync_directory, _write_json
    temporary = root / ("project-" + uid() + ".tmp")
    try:
        _write_json(temporary, marker)
        os.replace(temporary, root / "project.json")
        _sync_directory(root)
    finally:
        temporary.unlink(missing_ok=True)


def _check_pending_creation(db, marker):
    """An unpublished create must have matching independent records and no user rows."""
    from .maintenance import _db_identity
    row = db.execute("SELECT value FROM meta WHERE key='pending_creation'").fetchone()
    if not row or row[0] != canonical(marker) or marker.get("schema_version") != SCHEMA_VERSION:
        raise DomainError("unknown_database", "数据库不属于未完成的新书库初始化")
    _db_identity(db, marker)
    tables = db.execute("""SELECT name FROM sqlite_schema WHERE type='table'
        AND name!='meta' AND name NOT GLOB 'sqlite_*'""")
    for (table,) in tables:
        quoted = '"' + table.replace('"', '""') + '"'
        if db.execute("SELECT 1 FROM " + quoted + " LIMIT 1").fetchone():
            raise DomainError("unknown_database", "没有项目标记的数据库已包含内容，不可重新初始化")


def _finish_creation(project, marker):
    from .maintenance import _sync_directory
    with project.transaction() as db:
        if not (project.root / "project.json").is_file():
            _check_pending_creation(db, marker)
            _replace_marker(project.root, marker)
        db.execute("DELETE FROM meta WHERE key='pending_creation' AND value=?", (canonical(marker),))
    (project.root / CREATION_MARKER).unlink()
    _sync_directory(project.root)


def _inspect(project):
    from .maintenance import _json, _readonly_db, _require_live_root
    _require_live_root(project.root)
    manifest = project.root / "project.json"
    if linked(project.db_path) or linked(manifest):
        raise DomainError("linked_database", "数据库路径不能是链接")
    if not project.db_path.exists():
        if manifest.exists():
            raise DomainError("unknown_database", "书库标记存在但数据库缺失")
        return None
    if not manifest.is_file():
        intent = project.root / CREATION_MARKER
        if not intent.is_file() or linked(intent):
            raise DomainError("unknown_database", "目录已有未识别的数据库；请选择新的书库目录")
        marker = _json(intent)
        try:
            with closing(_readonly_db(project.db_path)) as check:
                _check_pending_creation(check, marker)
                missing = _missing_additions(check)
        except sqlite3.DatabaseError as exc:
            raise DomainError("unknown_database", "数据库不是可识别的阅藏书库") from exc
        return marker, SCHEMA_VERSION, missing
    marker = _json(manifest)
    marked = marker.get("schema_version")
    if marker.get("kind") != "yuecang-project" or type(marked) is not int or marked not in SUPPORTED_VERSIONS:
        raise DomainError("schema_version", "不支持此项目格式或版本")
    try:
        with closing(_readonly_db(project.db_path)) as check:
            meta = dict(check.execute("SELECT key,value FROM meta WHERE key IN ('schema_version','project_id','migration_previous_marker')"))
            missing = _missing_additions(check)
    except sqlite3.DatabaseError as exc:
        raise DomainError("unknown_database", "数据库不是可识别的阅藏书库") from exc
    if not meta.get("project_id") or marker.get("id") != meta["project_id"]:
        raise DomainError("schema_version", "数据库与项目标记不一致")
    if meta.get("schema_version") == str(marked):
        return marker, marked, missing
    if (marked == 1 and meta.get("schema_version") == str(SCHEMA_VERSION)
            and meta.get("migration_previous_marker") == canonical(marker)):
        # SQLite committed, then the process stopped before replacing project.json.
        return marker, SCHEMA_VERSION, missing
    raise DomainError("schema_version", "数据库与项目标记不一致")


def _create(project):
    from .maintenance import _sync_directory, _write_json
    marker = {"kind": "yuecang-project", "schema_version": SCHEMA_VERSION, "id": uid()}
    settings = {"ai": {"endpoint": "", "model": "", "token_budget": 20000, "max_output_tokens": 3000},
                "storage": {"temporary_bytes": 2 * 1024**3, "minimum_free_bytes": 256 * 1024**2}}
    with project.transaction() as db:
        _statements(db, SCHEMA)
        _statements(db, CATALOG_INDEXES)
        for statement in ADDITIVE_SCHEMA.values():
            db.execute(statement)
        db.executemany("INSERT INTO meta(key,value) VALUES(?,?)", (
            ("schema_version", str(SCHEMA_VERSION)), ("project_id", marker["id"]), ("settings", canonical(settings)),
            ("pending_creation", canonical(marker))))
        _write_json(project.root / CREATION_MARKER, marker)
        _sync_directory(project.root)
    _finish_creation(project, marker)


def _upgrade_v1(project, marker):
    from .maintenance import (_backup_space_errors, _db_identity, _staging_directory, _snapshot_contents, _publish_directory,
                              _sync_directories, _sync_directory, _write_json, verify_snapshot)
    # Block changes from other workers between the backup's read snapshot and
    # the schema commit. The backup API uses a separate read-only connection.
    with project.transaction() as db:
        _db_identity(db, marker)
        target = project.root / "backups" / ("before-v2-" + uid())
        with _backup_space_errors(), _staging_directory(target, "snapshot") as staging:
            snapshot = _snapshot_contents(project, staging, marker)
            _write_json(staging / "manifest.json", snapshot)
            verify_snapshot(staging)
            _sync_directories(staging)
            _publish_directory(staging, target)
            _sync_directory(project.root)
        upgrade_database(db, marker)


def upgrade_database(db, marker):
    """Apply v1 DDL inside the caller's write transaction and verified backup boundary."""
    from .maintenance import _db_identity
    if not db.in_transaction or marker["schema_version"] != 1:
        raise RuntimeError("Expected a v1 database in a write transaction")
    _statements(db, SCHEMA)
    _statements(db, CATALOG_INDEXES)
    for statement in ADDITIVE_SCHEMA.values():
        db.execute(statement)
    db.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(SCHEMA_VERSION),))
    db.execute("INSERT INTO meta(key,value) VALUES('migration_previous_marker',?)", (canonical(marker),))
    _db_identity(db, dict(marker, schema_version=SCHEMA_VERSION))


def open_schema(project):
    from .maintenance import _is_staging_root, _json, _maintenance_lock
    if _is_staging_root(project.root):
        raise DomainError("maintenance_directory", "维护临时目录不能作为活动书库打开")
    intent = project.root / CREATION_MARKER
    state = None if intent.exists() else _inspect(project)
    if state and state[0]["schema_version"] == state[1] == SCHEMA_VERSION:
        _ensure_directories(project.root)
        _ensure_additions(project, state[2])
        return
    with _maintenance_lock(project.root):
        # Another opener may have completed the upgrade since the initial read.
        state = _inspect(project)
        _ensure_directories(project.root)
        if state is None:
            _create(project)
            return
        marker, version, missing = state
        if intent.exists():
            if _json(intent) != marker or version != SCHEMA_VERSION:
                raise DomainError("unknown_database", "新书库初始化凭据与数据库不符")
            _finish_creation(project, marker)
            _ensure_additions(project, missing)
            return
        if version == 1:
            _upgrade_v1(project, marker)
        else:
            _ensure_additions(project, missing)
        if marker["schema_version"] != SCHEMA_VERSION:
            _replace_marker(project.root, dict(marker, schema_version=SCHEMA_VERSION))
