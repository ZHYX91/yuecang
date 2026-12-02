"""Read snapshots and paginated collections for the workbench."""
from yuecang.storage.project import DomainError

from .rows import unpack


SOURCE_LIST_COLUMNS = """id, asset_sha, name, status, blocks_sha, block_count,
    json_remove(metadata, '$.suggested_segments') AS metadata, issues, parser, created"""


def state(project):
    out = {}
    with project.connect() as db:
        db.execute("BEGIN")
        for name in ("sources", "books", "editions", "branches", "revisions", "proposals", "jobs", "exports", "candidates", "assignments", "review_requests"):
            rows = db.execute(f"SELECT * FROM {name} ORDER BY rowid DESC LIMIT 1000").fetchall()
            out[name] = [unpack(row) for row in rows]
            out.setdefault("totals", {})[name] = db.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
        for job in out["jobs"]:
            job.pop("token", None)
            job.pop("payload", None)
            job.pop("checkpoint", None)
        out["state_counts"] = {
            table: dict(db.execute(f"SELECT state,count(*) FROM {table} GROUP BY state"))
            for table in ("jobs", "proposals")
        }
        out["event_id"] = db.execute("SELECT coalesce(max(id),0) FROM events").fetchone()[0]
        for generation in ("assignment_generation", "disposition_generation", "term_generation"):
            out[generation] = int(db.execute("SELECT value FROM meta WHERE key=?", (generation,)).fetchone()[0])
    out["settings"], out["storage"] = project.settings(), project.storage_status()
    return out


def list_page(project, table, *, offset=0, limit=100, search="", source_id=None, book_id=None,
              edition_id=None, kind=None, state=None, request_id=None):
    if table not in {"sources", "books", "jobs", "revisions", "exports", "proposals", "review_requests", "editions", "branches", "candidates", "assignments"}:
        raise DomainError("collection", "未知列表")
    limit, offset = min(max(int(limit), 1), 500), max(0, int(offset))
    if offset >= 2**63:
        raise DomainError("collection_page", "分页偏移量超出支持范围")
    conditions, args = [], []
    searchable = {
        "sources": ["name", "json_extract(metadata,'$.title')"], "books": ["title", "author"],
        "editions": ["label", "translator"], "branches": ["name"],
        "revisions": ["id", "json_extract(metadata,'$.title')"], "jobs": ["id", "kind"],
        "exports": ["id", "revision_id", "(SELECT json_extract(metadata,'$.title') FROM revisions WHERE id=exports.revision_id)"],
        "proposals": ["id", "revision_id"], "review_requests": ["id", "revision_id"],
    }.get(table, [])
    if search and searchable:
        conditions.append("(" + " OR ".join(f"{field} LIKE ? ESCAPE '\\'" for field in searchable) + ")")
        escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        args.extend([f"%{escaped}%"] * len(searchable))
    available = {
        "sources": set(), "books": set(), "jobs": {"kind", "state"}, "revisions": {"book_id", "edition_id"},
        "exports": set(), "proposals": {"state", "request_id"}, "review_requests": set(), "editions": {"book_id"},
        "branches": {"book_id"}, "candidates": {"source_id", "kind", "state"},
        "assignments": {"source_id", "book_id", "edition_id"},
    }
    requested = {"source_id": source_id, "book_id": book_id, "edition_id": edition_id, "kind": kind, "state": state, "request_id": request_id}
    if table == "sources" and (book_id or edition_id):
        scope = ["a.source_id=sources.id"]
        for field in ("book_id", "edition_id"):
            if requested[field]:
                scope.append(f"a.{field}=?")
                args.append(requested[field])
                requested[field] = None
        conditions.append("EXISTS(SELECT 1 FROM assignments a WHERE " + " AND ".join(scope) + ")")
    for field, value in requested.items():
        if value is None:
            continue
        if field not in available[table]:
            raise DomainError("collection_filter", "该列表不支持此筛选条件")
        if table == "jobs" and field == "state":
            from yuecang.jobs import ACTIVE, TERMINAL
            valid_states = ACTIVE | TERMINAL
            states = value.split(",", maxsplit=len(valid_states))
            if len(states) > len(valid_states) or not set(states) <= valid_states:
                raise DomainError("collection_filter", "任务状态筛选包含无效值")
            conditions.append("state IN (" + ",".join("?" for _ in states) + ")")
            args.extend(states)
        else:
            conditions.append(f"{field}=?")
            args.append(value)
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    columns = SOURCE_LIST_COLUMNS if table == "sources" else "*"
    with project.connect() as db:
        db.execute("BEGIN")
        total = db.execute(f"SELECT count(*) FROM {table}{where}", args).fetchone()[0]
        rows = db.execute(f"SELECT {columns} FROM {table}{where} ORDER BY rowid DESC LIMIT ? OFFSET ?", [*args, limit, offset]).fetchall()
    items = [unpack(r) for r in rows]
    for r in items:
        r.pop("token", None)
        if table == "jobs":
            r.pop("payload", None)
            r.pop("checkpoint", None)
    return {"items": items, "total": total, "offset": offset, "next_offset": offset + limit if offset + limit < total else None}
