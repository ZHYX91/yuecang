"""Incremental state for the local browser. Durable events and rows share a read snapshot."""
from yuecang.storage.project import DomainError, digest

from .catalog import SOURCE_LIST_COLUMNS
from .rows import unpack

# Collections with independent pagers need a change token. Only the lookup
# lists actually used across screens also need rows in the shared snapshot.
LOOKUPS = {"books", "editions", "branches", "revisions", "sources", "candidates"}
SCOPES = LOOKUPS | {"jobs", "exports", "review_requests", "proposals", "assignments",
                    "checkpoints", "timeline", "notes", "terms", "storage", "resources", "settings"}
EVENT_SCOPES = {
    "source.imported": {"sources", "storage", "resources"},
    "source.assigned": {"assignments"},
    "source.disposed": set(),  # disposition_generation is returned independently
    "source.analyzed": {"candidates"},
    "source.boundary_reviewed": {"candidates"},
    "source.review_created": {"candidates", "storage"},
    "source.review_received": {"candidates", "storage"},
    "import.duplicate": set(),
    "assignment.plan_created": {"candidates", "storage"},
    "assignment.plan_applied": {"candidates", "assignments", "books", "editions", "storage"},
    "assignment.corrected": {"assignments"},
    "assignment.removed": {"assignments"},
    "book.created": {"books", "editions"},
    "edition.created": {"editions"},
    "curation.created": {"candidates", "storage"},
    "curation.applied": {"candidates", "storage"},
    "revision.created": {"revisions", "branches", "assignments", "storage", "timeline"},
    "revision.edited": {"revisions", "branches", "proposals", "storage", "timeline"},
    "revision.metadata_edited": {"revisions", "branches", "storage", "timeline"},
    "revision.finalized": {"revisions", "books", "timeline"},
    "branch.selected": {"branches", "timeline"},
    "branch.forked": {"branches"},
    "review.created": {"review_requests", "storage"},
    "review.completed": {"review_requests", "proposals", "storage"},
    "review.status": {"review_requests"},
    "review.retry_authorized": {"review_requests"},
    "proposal.rejected": {"proposals"},
    "note.created": {"notes"},
    "note.updated": {"notes"},
    "term.created": {"terms"},
    "term.removed": {"terms"},
    "checkpoint.created": {"checkpoints", "timeline"},
    "export.completed": {"exports", "storage"},
    "cache.cleaned": {"storage", "resources"},
    "project.backup": {"storage"},
    "settings.updated": {"settings", "storage"},
}


def workspace_state(project, after=None):
    if after is not None and not 0 <= after < 2**63:
        raise DomainError("event_cursor", "工作区事件游标无效")
    with project.connect() as db:
        db.execute("BEGIN")
        latest = db.execute("SELECT coalesce(max(id),0) FROM events").fetchone()[0]
        scopes = set()
        if after is None or latest < after or latest - after > 512:
            scopes.update(SCOPES)
        elif latest > after:
            for kind, job_kind in db.execute("""SELECT DISTINCT e.kind,j.kind
                FROM events e LEFT JOIN jobs j ON e.kind GLOB 'job.*' AND j.id=e.object_id
                WHERE e.id>?""", (after,)):
                if kind.startswith("job."):
                    scopes.add("jobs")
                    if kind not in ("job.running", "job.progress"):
                        scopes.add("storage")
                    if job_kind == "review" and kind not in ("job.progress", "job.inputs_released"):
                        scopes.add("review_requests")
                else:
                    scopes.update(EVENT_SCOPES.get(kind, SCOPES))
        result = {"event_id": latest, "versions": dict.fromkeys(scopes, latest)}
        project_id = db.execute("SELECT value FROM meta WHERE key='project_id'").fetchone()[0]
        project_path = str(project.root)
        result["project"] = {
            "id": project_id, "key": digest([project_id, project_path]),
            "name": project.root.name or project_path, "path": project_path,
        }
        for table in sorted(scopes & LOOKUPS):
            # Plans can contain a whole book. The source list uses similarity candidates only.
            where = " WHERE kind IN ('related_content','exact_text')" if table == "candidates" else ""
            columns = SOURCE_LIST_COLUMNS if table == "sources" else "*"
            result[table] = [unpack(row) for row in db.execute(
                f"SELECT {columns} FROM {table}{where} ORDER BY rowid DESC LIMIT 1000")]
        result["totals"] = {name: db.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                            for name in scopes & {"books", "sources"}}
        result["state_counts"] = {name: dict(db.execute(f"SELECT state,count(*) FROM {name} GROUP BY state"))
                                  for name in scopes & {"jobs", "proposals"}}
        for key, value in db.execute("SELECT key,value FROM meta WHERE key IN "
                                     "('assignment_generation','disposition_generation','term_generation')"):
            result[key] = int(value)
    if "settings" in scopes:
        result["settings"] = project.settings()
    if "storage" in scopes:
        result["storage"] = project.storage_status()
    return result
