from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, Response

from yuecang.storage.project import DomainError, digest, uid

from .requests import fields


def library_router(wb):
    project = wb.project
    router = APIRouter(prefix="/api")

    @router.get("/sources/{source_id}")
    def source(source_id: str, summary: bool = False):
        return wb.sources.preview.summary(source_id) if summary else wb.source(source_id)

    @router.get("/sources/{source_id}/blocks")
    def source_blocks(source_id: str, offset: int = 0, limit: int = 15, search: str = "",
                      block_id: str | None = None, segment: int | None = None, preview_limit: int = 8000):
        return wb.sources.preview.page(source_id, offset=offset, limit=limit, search=search, block_id=block_id,
                                       segment=segment, preview_limit=preview_limit)

    @router.post("/source-spans/preview")
    def source_spans_preview(payload: dict):
        return wb.sources.preview.spans(**fields(payload, {"spans", "preview_limit"}, {"spans"}))

    @router.post("/sources/{source_id}/text-preview")
    def text_preview(source_id: str, payload: dict):
        return wb.text_preview(source_id, **fields(payload, {"encoding", "repair"}))

    @router.post("/sources/{source_id}/text-apply")
    def text_apply(source_id: str, payload: dict):
        from yuecang.jobs import JobQueue
        fields(payload, {"encoding", "repair", "expected_blocks_sha"}, {"encoding", "repair", "expected_blocks_sha"})
        preview = wb.text_preview(source_id, encoding=payload["encoding"], repair=payload["repair"])
        if payload["expected_blocks_sha"] != preview["expected_blocks_sha"]:
            raise DomainError("source_changed", "来源与预览不一致，请重新预览", 409)
        source = wb.sources.preview.summary(source_id)
        parameters = {"asset_sha": source["asset_sha"], "name": source["name"], "encoding": preview["encoding"],
                      "repair": payload["repair"], "derived_from": source_id, "expected_blocks_sha": preview["expected_blocks_sha"]}
        if source["metadata"].get("txt_layout"):
            parameters["txt_layout"] = source["metadata"]["txt_layout"]
        return {"job": JobQueue(project).enqueue("import", parameters, input_key=digest(["text-recovery", parameters]))}

    @router.post("/sources/{source_id}/inspect")
    def source_inspect(source_id: str):
        from yuecang.application.source_analysis import SourceAnalysis
        return SourceAnalysis(wb).inspect(source_id)

    @router.post("/sources/{source_id}/boundaries/{boundary_id}/decision")
    def boundary_decision(source_id: str, boundary_id: str, payload: dict):
        from yuecang.application.source_analysis import SourceAnalysis
        return SourceAnalysis(wb).set_review_state(source_id, boundary_id, **fields(payload, {"state"}, {"state"}))

    @router.post("/sources/{source_id}/boundary-reviews")
    def boundary_review(source_id: str, payload: dict):
        from yuecang.application.source_analysis import SourceAnalysis
        return SourceAnalysis(wb).create_review(source_id, **fields(payload, {"boundary_ids"}))

    @router.get("/sources/{source_id}/boundary-reviews")
    def boundary_review_list(source_id: str):
        from yuecang.application.source_analysis import SourceAnalysis
        project.row("sources", source_id)
        with project.connect() as db:
            rows = db.execute("SELECT id FROM candidates WHERE source_id=? AND kind='source_review' ORDER BY created DESC LIMIT 100", (source_id,)).fetchall()
        return {"items": [SourceAnalysis(wb).get_review(row[0]) for row in rows]}

    @router.get("/boundary-reviews/{request_id}")
    def get_boundary_review(request_id: str):
        from yuecang.application.source_analysis import SourceAnalysis
        return SourceAnalysis(wb).get_review(request_id)

    @router.post("/boundary-reviews/{request_id}/receive")
    def receive_boundary_review(request_id: str, payload: dict):
        from yuecang.application.source_analysis import SourceAnalysis
        # Frozen requests/strict response schemas are validated by the service.
        return SourceAnalysis(wb).receive_review(request_id, payload)

    @router.post("/alignment")
    def source_alignment(payload: dict):
        from yuecang.application.source_analysis import SourceAnalysis
        return SourceAnalysis(wb).align(**fields(payload, {"book_id", "edition_id", "left_source_id", "right_source_id"},
                                                {"book_id", "edition_id", "left_source_id", "right_source_id"}))

    @router.get("/sources/{source_id}/blocks/{block_id}/page-preview")
    def source_page_preview(source_id: str, block_id: str):
        from yuecang.formats.page_preview import source_page_png
        return Response(source_page_png(wb, source_id, block_id), media_type="image/png")

    @router.get("/sources/{source_id}/resources/{sha}")
    def source_resource(source_id: str, sha: str):
        import mimetypes
        resource = wb.sources.preview.resource(source_id, sha)
        name = resource.get("name") or "resource.bin"
        path = project.object_path(sha)
        if project.hash_file(path) != sha:
            raise DomainError("corrupt_object", "资源校验失败")
        mime = resource.get("mime") or mimetypes.guess_type(name)[0]
        inline = mime in {"image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp"}
        return FileResponse(path, filename=Path(name).name, media_type=mime if inline else "application/octet-stream", content_disposition_type="inline" if inline else "attachment")

    @router.post("/sources/{source_id}/analyze")
    def source_analyze(source_id: str):
        return wb.analyze(source_id=source_id)

    @router.post("/books")
    def book(payload: dict):
        return wb.create_book(**fields(payload, {"title", "author", "language", "edition"}, {"title"}))

    @router.post("/originals")
    def original(payload: dict):
        return wb.create_original(**fields(payload, {"title", "author", "language"}, {"title"}))

    @router.post("/books/{book_id}/originals")
    def original_for_book(book_id: str, payload: dict):
        return wb.create_original(book_id=book_id, **fields(payload, {"edition_id"}))

    @router.get("/books/{book_id}")
    def get_book(book_id: str):
        return project.row("books", book_id)

    @router.get("/editions/{edition_id}")
    def get_edition(edition_id: str):
        return project.row("editions", edition_id)

    @router.get("/sources/{source_id}/assignments")
    def source_assignments(source_id: str, offset: int = 0, limit: int = 100):
        from yuecang.application.organization import Organization
        return Organization(wb).assignments(source_id, offset=offset, limit=limit)

    @router.patch("/assignments/{assignment_id}")
    def change_assignment(assignment_id: str, payload: dict):
        from yuecang.application.organization import Organization
        if not isinstance(payload.get("target"), dict):
            raise DomainError("assignment_target", "更正归属需要明确的图书和版本")
        return Organization(wb).change_assignment(assignment_id, **fields(payload, {"expected", "target"}, {"expected", "target"}))

    @router.delete("/assignments/{assignment_id}")
    def remove_assignment(assignment_id: str, payload: dict):
        from yuecang.application.organization import Organization
        return Organization(wb).change_assignment(assignment_id, **fields(payload, {"expected"}, {"expected"}))

    @router.post("/assignment-plans")
    def assignment_plan(payload: dict):
        from yuecang.jobs import JobQueue
        fields(payload, {"source_ids"}, {"source_ids"})
        ids = payload["source_ids"]
        if not isinstance(ids, list) or not 1 <= len(ids) <= 20 or any(not isinstance(item, str) or not item for item in ids) or len(set(ids)) != len(ids):
            raise DomainError("assignment_plan_scope", "请选择 1 至 20 份不同来源")
        for source_id in ids:
            project.row("sources", source_id)
        return {"job": JobQueue(project).enqueue("assignment_plan", payload, input_key="assignment-plan:" + uid())}

    @router.get("/assignment-plans/{plan_id}")
    def get_assignment_plan(plan_id: str):
        from yuecang.application.organization import Organization
        return Organization(wb).get(plan_id)

    @router.post("/assignment-plans/{plan_id}/apply")
    def apply_assignment_plan(plan_id: str, payload: dict):
        from yuecang.application.organization import Organization
        return Organization(wb).apply(plan_id, **fields(payload, {"decisions"}, {"decisions"}))

    @router.post("/books/{book_id}/curation-plans")
    def curation_plan(book_id: str, payload: dict):
        from yuecang.jobs import JobQueue
        fields(payload, {"edition_id", "base_source_id", "donor_source_ids", "allow_composite"}, {"edition_id", "base_source_id", "donor_source_ids"})
        if type(payload.get("allow_composite", False)) is not bool:
            raise DomainError("curation_scope", "跨版本整理须明确选择是否允许")
        if any(not isinstance(payload[field], str) or not payload[field] for field in ("edition_id", "base_source_id")):
            raise DomainError("curation_scope", "版本和底本标识不能为空")
        wb._edition(book_id, payload["edition_id"])
        ids = payload["donor_source_ids"]
        if not isinstance(ids, list) or not 1 <= len(ids) <= 4 or any(not isinstance(item, str) or not item for item in ids) or len(set(ids)) != len(ids) or payload["base_source_id"] in ids:
            raise DomainError("curation_scope", "请选择底本及 1 至 4 份不同补充来源")
        for source_id in [payload["base_source_id"], *ids]:
            project.row("sources", source_id)
        return {"job": JobQueue(project).enqueue("curation_plan", {"book_id": book_id, **payload}, input_key="curation-plan:" + uid())}

    @router.get("/curation-plans/{plan_id}")
    def get_curation_plan(plan_id: str):
        from yuecang.application.curation import Curation
        return Curation(wb).get(plan_id)

    @router.post("/curation-plans/{plan_id}/assemble")
    def assemble_curation(plan_id: str, payload: dict):
        from yuecang.application.curation import Curation
        return Curation(wb).assemble(plan_id, **fields(payload, {"snapshot_sha", "choices", "title"}, {"snapshot_sha", "choices"}))

    @router.post("/books/{book_id}/editions")
    def edition(book_id: str, payload: dict):
        return wb.create_edition(book_id, **fields(payload, {"label", "language", "translator"}, {"label"}))

    @router.post("/books/{book_id}/analyze")
    def analyze(book_id: str):
        return wb.analyze(book_id=book_id)

    @router.post("/assignments")
    def assign(payload: dict):
        return wb.assign(**fields(payload, {"book_id", "edition_id", "spans"}, {"book_id", "spans"}))

    @router.post("/dispositions")
    def dispose(payload: dict):
        return wb.dispose(**fields(payload, {"source_id", "block_id", "start", "end", "kind", "reason"}, {"source_id", "block_id", "start", "end", "kind"}))

    @router.post("/books/{book_id}/assemble")
    def assemble(book_id: str, payload: dict):
        return wb.assemble(book_id, **fields(payload, {"selections", "edition_id", "title", "allow_composite"}, {"selections"}))

    @router.get("/sources/{source_id}/blocks/{block_id}/excerpt")
    def original_excerpt(source_id: str, block_id: str):
        from yuecang.application.source_witnesses import original_excerpt
        return original_excerpt(wb, source_id, block_id)

    @router.post("/compare")
    def compare(payload: dict):
        scope = {"left_source_id", "right_source_id"}
        return wb.compare(**fields(payload, scope | {"offset", "limit"}, scope))

    @router.post("/compare/excerpt")
    def compare_excerpt(payload: dict):
        scope = {"left_source_id", "right_source_id", "index"}
        return wb.source_comparison.excerpt(**fields(payload, scope | {"left_offset", "right_offset", "limit"}, scope))

    return router
