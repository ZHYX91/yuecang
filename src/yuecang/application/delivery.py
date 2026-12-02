"""Render exports in an attempt-local directory and publish behind the job lease."""
from __future__ import annotations

import json
import shutil
import time

from yuecang.export import export_revision, verify_export
from yuecang.jobs import JobQueue
from yuecang.storage.maintenance import forget_temporary, register_temporary
from yuecang.storage.project import DomainError, canonical, linked, uid


FILENAMES = {"markdown": "book.md", "txt": "book.txt", "epub": "book.epub"}


def normalize_export_format(format):
    if not isinstance(format, str):
        raise DomainError("export_format", "不支持的导出格式")
    format = format.lower()
    format = {"md": "markdown", "text": "txt"}.get(format, format)
    if format not in FILENAMES:
        raise DomainError("export_format", "不支持的导出格式")
    return format


def deliver_export(wb, revision_id, format="markdown", allow_draft=False, job=None):
    format = normalize_export_format(format)
    if type(allow_draft) is not bool:
        raise DomainError("draft_export", "草稿导出须明确选择是否允许")

    project = wb.project
    revision = wb.revision(revision_id)
    if revision["status"] != "final" and not allow_draft:
        raise DomainError("draft_export", "整理稿尚未定版；请明确选择草稿导出")
    export_id = job["id"] if job else uid()
    destination = project.root / "exports" / export_id
    manifest = destination / "manifest.json"
    if linked(destination.parent) or linked(destination) or linked(manifest):
        raise DomainError("export_path", "导出目录不安全")

    with project.connect() as db:
        JobQueue.require_lease(db, job)
        saved = db.execute("SELECT * FROM exports WHERE id=?", (export_id,)).fetchone()
    if saved:
        return _reuse(saved, destination, revision_id, format)

    scratch = None
    registration = None
    try:
        if manifest.is_file():
            # An earlier attempt completed its rename just before losing its transaction.
            report = _recover(destination, revision, format)
        else:
            wb.validate_revision(revision)
            for block in revision["blocks"]:
                for resource in block.get("resources", []):
                    if resource.get("sha256"):
                        resource["path"] = str(project.object_path(resource["sha256"]))
            scratch = project.root / "tmp" / ("export-" + uid())
            scratch.mkdir()
            if job:
                registration = register_temporary(project, scratch, job["id"])
            report = export_revision(revision, scratch / "output", format)
            report["revision_status"] = revision["status"]
        report.update(destination=str(destination), manifest_path=str(destination / "manifest.json"),
                      output_path=str(destination / FILENAMES[format]))

        with project.transaction() as db:
            JobQueue.require_lease(db, job)
            saved = db.execute("SELECT * FROM exports WHERE id=?", (export_id,)).fetchone()
            if not saved:
                if scratch is not None:
                    _publish(db, scratch, destination, job)
                db.execute("INSERT INTO exports VALUES(?,?,?,?,?,?)", (
                    export_id, revision_id, format, destination.relative_to(project.root).as_posix(),
                    canonical(report), time.time(),
                ))
                project.event(db, "export.completed", export_id)
        if saved:
            return _reuse(saved, destination, revision_id, format)
        return {"export_id": export_id, "report": report}
    finally:
        if scratch is not None and scratch.exists():
            shutil.rmtree(scratch)
        if registration is not None:
            forget_temporary(project, registration)


def _recover(destination, revision, format):
    manifest = verify_export(destination)
    snapshot = json.loads((destination / "revision.json").read_text(encoding="utf-8"))
    if (manifest["revision_id"] != revision["id"] or manifest["format"] != format
            or snapshot.get("document_sha") != revision["document_sha"] or snapshot.get("metadata") != revision["metadata"]):
        raise DomainError("export_conflict", "已有导出件与冻结整理稿不匹配", 409)
    return {**manifest, "revision_status": snapshot["status"]}


def _reuse(saved, destination, revision_id, format):
    if saved["revision_id"] != revision_id or saved["format"] != format:
        raise DomainError("export_conflict", "此任务已经导出了另一整理稿或格式", 409)
    verify_export(destination)
    return {"export_id": saved["id"], "report": json.loads(saved["report"]), "duplicate": True}


def _publish(db, scratch, destination, job):
    if linked(destination) or linked(destination.parent):
        raise DomainError("export_path", "导出目录不安全")
    if destination.exists():
        # A partially written directory can remain from an interrupted installation's older renderer.
        if (not job or not destination.is_dir() or (destination / "manifest.json").exists()
                or any(linked(path) for path in destination.rglob("*"))):
            raise DomainError("export_incomplete", "未完成导出目录需先处理")
        destination.rename(scratch / "incomplete")
    JobQueue.require_lease(db, job)
    (scratch / "output").rename(destination)
