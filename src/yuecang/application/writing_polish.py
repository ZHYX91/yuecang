"""Queue optional polishing at the same commit that freezes an author's text."""
import json

from yuecang.application.structure import is_plain_paragraph
from yuecang.storage.project import digest


def provider_key(settings):
    return digest([settings.get("endpoint"), settings.get("model")])


def configured_provider(db):
    raw = db.execute("SELECT value FROM meta WHERE key='settings'").fetchone()
    return json.loads(raw[0])["ai"]


def changed_ranges(blocks, operations):
    changed = {op["output_block"] for op in operations
               if op["type"] in {"replace", "delete", "insert_block"}
               and op.get("text") != op.get("old_text")}
    return [{"block_id": b["id"], "start": 0, "end": len(b["text"])} for b in blocks
            if b["id"] in changed and b["text"].strip() and is_plain_paragraph(b)]


def queue_saved(project, db, branch_id, revision_id, blocks, operations, choice):
    if not changed_ranges(blocks, operations):
        return {"status": "no_paragraphs"}
    settings = configured_provider(db)
    if (not isinstance(choice, dict) or not settings.get("endpoint") or not settings.get("model")
            or provider_key(choice) != provider_key(settings)):
        return {"status": "provider_changed"}
    from yuecang.jobs import JobQueue
    payload = {"branch_id": branch_id, "revision_id": revision_id, "provider_key": provider_key(settings)}
    job = JobQueue(project).enqueue("writing_polish", payload, db=db)
    return {"status": "queued", "job_id": job["id"]}


def is_ancestor(db, revision_id, head_id):
    return db.execute("""WITH RECURSIVE lineage(id) AS (
        SELECT ? UNION ALL SELECT r.parent_id FROM revisions r JOIN lineage l ON r.id=l.id
        WHERE r.parent_id IS NOT NULL)
        SELECT 1 FROM lineage WHERE id=? LIMIT 1""", (head_id, revision_id)).fetchone() is not None
