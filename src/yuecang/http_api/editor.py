from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from threading import Event

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from yuecang.ai import ReviewService
from yuecang.application.revision_search import RevisionSearch
from yuecang.storage.project import DomainError

from .requests import fields


def editor_router(wb):
    project = wb.project
    review = ReviewService(wb)
    pages = wb.document_pages
    searcher = RevisionSearch(wb)
    router = APIRouter(prefix="/api")

    @router.get("/revisions/{revision_id}")
    def revision(revision_id: str, summary: bool = False, capabilities: bool = False):
        result = wb.revision(revision_id, summary=summary)
        if capabilities and not summary:
            from yuecang.application.structure import with_structure_capabilities
            return with_structure_capabilities(result)
        return result

    @router.get("/revisions/{revision_id}/blocks/{block_id}/sources")
    def revision_block_sources(revision_id: str, block_id: str, start: int | None = None,
                               end: int | None = None, offset: int = 0):
        from yuecang.application.source_witnesses import source_witnesses
        return source_witnesses(wb, revision_id, block_id, start, end, offset=offset)

    @router.get("/revisions/{revision_id}/source-locations/{source_id}/{block_id}")
    def reverse_source_locations(revision_id: str, source_id: str, block_id: str, start: int | None = None,
                                 end: int | None = None, page: bool = False, cursor: int = 0, skip: int = 0):
        from yuecang.application.source_witnesses import manuscript_locations
        return manuscript_locations(wb, revision_id, source_id, block_id, start, end,
                                    page=page, cursor=cursor, skip=skip)

    @router.get("/branches/{branch_id}")
    def get_branch(branch_id: str):
        return project.row("branches", branch_id)

    @router.post("/branches/{branch_id}/edits")
    def edit(branch_id: str, payload: dict, compact: bool = False):
        fields(payload, {"expected_revision_id", "operations", "auto_polish"}, {"expected_revision_id", "operations"})
        operations = payload["operations"]
        if not isinstance(operations, list) or any(not isinstance(item, dict) for item in operations):
            raise DomainError("edit_operation", "每项正文修改必须包含内容块和替换文字")
        for item in operations:
            fields(item, {"block_id", "start", "end", "text", "new_text", "old_text", "expected_sha256"}, {"block_id"})
        return wb.edit(branch_id, compact=compact, **payload)

    @router.post("/branches/{branch_id}/replace-matches")
    def checked_replacements(branch_id: str, payload: dict, compact: bool = False):
        from yuecang.application.find_replace import replace_matches
        keys = {"expected_revision_id", "query", "replacement", "matches"}
        fields(payload, keys, {"expected_revision_id", "matches"})
        if "replacement" in payload and not isinstance(payload["replacement"], str):
            raise DomainError("replace_text", "替换结果必须为文字")
        return replace_matches(wb, branch_id, compact=compact, **payload)

    @router.post("/branches/{branch_id}/structure")
    def structure(branch_id: str, payload: dict, compact: bool = False):
        fields(payload, {"expected_revision_id", "operation", "auto_polish"}, {"expected_revision_id", "operation"})
        return wb.edit_structure(branch_id, payload["expected_revision_id"], payload["operation"], compact=compact, auto_polish=payload.get("auto_polish"))

    @router.post("/branches/{branch_id}/select")
    def select(branch_id: str, payload: dict):
        return wb.select_revision(branch_id, **fields(payload, {"expected_revision_id", "revision_id"}, {"expected_revision_id", "revision_id"}))

    @router.get("/branches/{branch_id}/timeline")
    def timeline(branch_id: str, offset: int = 0, limit: int = 20):
        from yuecang.application.history import revision_timeline
        return revision_timeline(wb, branch_id, offset, limit)

    @router.get("/revisions/{revision_id}/ancestors")
    def ancestors(revision_id: str, branch_id: str, offset: int = 0, limit: int = 30):
        from yuecang.application.history import list_ancestors
        return list_ancestors(wb, revision_id, branch_id, offset, limit)

    @router.get("/branches/{branch_id}/checkpoints")
    def checkpoints(branch_id: str, offset: int = 0, limit: int = 30):
        from yuecang.application.history import list_checkpoints
        return list_checkpoints(wb, branch_id, offset, limit)

    @router.post("/branches/{branch_id}/checkpoints")
    def save_checkpoint(branch_id: str, payload: dict):
        from yuecang.application.history import create_checkpoint
        keys = {"expected_revision_id", "name"}
        return create_checkpoint(wb, branch_id, **fields(payload, keys, keys))

    @router.get("/revisions/{revision_id}/removed-blocks")
    def removed_history_blocks(revision_id: str, offset: int = 0, limit: int = 20):
        from yuecang.application.history import removed_blocks
        return removed_blocks(wb, revision_id, offset, limit)

    @router.get("/revisions/{revision_id}/removed-blocks/{removal_id}")
    def preview_removed_history_block(revision_id: str, removal_id: str):
        from yuecang.application.history import removed_block_preview
        return removed_block_preview(wb, revision_id, removal_id)

    @router.post("/branches/{branch_id}/reinsert-block")
    def reinsert_removed_block(branch_id: str, payload: dict):
        from yuecang.application.history import reinsert_block
        keys = {"expected_revision_id", "removal_id", "before_block_id"}
        return reinsert_block(wb, branch_id, **fields(payload, keys, keys))

    @router.get("/revisions/{revision_id}/changed-blocks")
    def changed_history_blocks(revision_id: str, ancestor_revision_id: str, offset: int = 0, limit: int = 20):
        from yuecang.application.history import changed_blocks
        return changed_blocks(wb, revision_id, ancestor_revision_id, offset, limit)

    @router.get("/revisions/{revision_id}/blocks/{block_id}/history")
    def history_block(revision_id: str, block_id: str, ancestor_revision_id: str, include_current: bool = False):
        from yuecang.application.history import compare_block
        return compare_block(wb, revision_id, block_id, ancestor_revision_id, include_current=include_current)

    @router.post("/branches/{branch_id}/restore-block")
    def restore_history_block(branch_id: str, payload: dict):
        from yuecang.application.history import restore_block
        keys = {"expected_revision_id", "block_id", "ancestor_revision_id"}
        return restore_block(wb, branch_id, **fields(payload, keys, keys))

    @router.post("/revisions/{revision_id}/finalize")
    def finalize(revision_id: str):
        return wb.finalize(revision_id)

    @router.post("/revisions/{revision_id}/fork")
    def fork(revision_id: str, payload: dict):
        from yuecang.application.merge import fork_revision
        fields(payload, {"name"}, {"name"})
        return fork_revision(wb, revision_id, payload["name"])

    @router.post("/branches/{branch_id}/merge")
    def merge(branch_id: str, payload: dict):
        from yuecang.application.merge import merge_branch
        return merge_branch(wb, branch_id, **fields(payload, {"expected_revision_id", "other_revision_id", "resolutions"}, {"expected_revision_id", "other_revision_id"}))

    @router.post("/branches/{branch_id}/metadata")
    def metadata(branch_id: str, payload: dict):
        from yuecang.application.merge import edit_metadata
        fields(payload, {"expected_revision_id", "metadata"}, {"expected_revision_id", "metadata"})
        return edit_metadata(wb, branch_id, payload["expected_revision_id"], payload["metadata"])

    @router.post("/revisions/{revision_id}/review")
    def review_create(revision_id: str, payload: dict):
        fields(payload, {"provider", "instruction", "branch_id", "mode", "ranges", "chapter_id", "expected_provider"})
        for key in ("provider", "instruction", "branch_id", "mode", "chapter_id"):
            value = payload.get(key)
            if value is not None and not isinstance(value, str):
                raise DomainError("review_input", "审阅服务、要求和范围标识须为文字")
        return review.create(revision_id, enqueue_http=True, **payload)

    @router.get("/revisions/{revision_id}/review-progress")
    def editorial_progress(revision_id: str, branch_id: str | None = None, mode: str | None = None):
        from yuecang.application.review_progress import review_progress
        return review_progress(wb, revision_id, branch_id, mode)

    @router.get("/proposals/{proposal_id}/detail")
    def proposal_detail(proposal_id: str):
        return review.detail(proposal_id)

    @router.get("/review-requests/{request_id}")
    def review_get(request_id: str):
        from yuecang.application.review_lifecycle import request_detail
        return request_detail(review, request_id)

    @router.post("/review-requests/{request_id}/response")
    def review_receive(request_id: str, payload: dict):
        return review.receive(request_id, payload.get("response", payload), manual=True)

    @router.get("/revisions/{revision_id}/writing-suggestions")
    def paragraph_suggestions(revision_id: str, branch_id: str, block_ids: str, offset: int = 0, limit: int = 40):
        from yuecang.application.proposal_positions import writing_suggestions
        return writing_suggestions(wb, branch_id, revision_id, block_ids.split(","), offset, limit)

    @router.post("/proposals/{proposal_id}/decide")
    def decide(proposal_id: str, payload: dict, compact: bool = False):
        return review.decide(proposal_id, compact=compact, **fields(payload, {"decision", "replacement", "separator", "expected_revision_id"}, {"decision"}))

    @router.get("/revisions/{revision_id}/editorial-records")
    def editorial_records(revision_id: str, branch_id: str, note_state: str | None = None, scope: str = "all",
                          search: str = "", offset: int = 0, limit: int = 20):
        from yuecang.application.editorial_checks import editorial_records
        return editorial_records(wb, revision_id, branch_id, note_state, scope, search, offset, limit)

    @router.post("/branches/{branch_id}/reading-notes")
    def create_note(branch_id: str, payload: dict):
        from yuecang.application.editorial_checks import add_note
        keys = {"expected_revision_id", "block_id", "start", "end", "body"}
        return add_note(wb, branch_id, **fields(payload, keys, keys))

    @router.post("/branches/{branch_id}/reading-notes/{note_id}")
    def update_note(branch_id: str, note_id: str, payload: dict):
        from yuecang.application.editorial_checks import set_note_state
        keys = {"expected_revision_id", "state"}
        return set_note_state(wb, branch_id, note_id=note_id, **fields(payload, keys, keys))

    @router.post("/branches/{branch_id}/terms")
    def create_term(branch_id: str, payload: dict):
        from yuecang.application.editorial_checks import add_term
        return add_term(wb, branch_id, **fields(payload, {"expected_revision_id", "spelling", "preferred"}, {"expected_revision_id", "spelling"}))

    @router.post("/branches/{branch_id}/terms/{term_id}/remove")
    def remove_term(branch_id: str, term_id: str, payload: dict):
        from yuecang.application.editorial_checks import remove_term
        return remove_term(wb, branch_id, term_id=term_id, **fields(payload, {"expected_revision_id"}, {"expected_revision_id"}))

    @router.get("/revisions/{revision_id}/blocks")
    def blocks(revision_id: str, offset: int = 0, limit: int = 12, block_id: str | None = None):
        return pages.page(revision_id, offset, limit, block_id)

    @router.get("/revisions/{revision_id}/block-targets")
    def targets(revision_id: str, number: int = 0, query: str = "", exclude: str = ""):
        return pages.targets(revision_id, number, query, exclude)

    @router.get("/revisions/{revision_id}/search-chapters")
    def search_chapters(revision_id: str, offset: int = 0, limit: int = 40):
        return searcher.chapters(revision_id, offset, limit)

    @router.post("/revisions/{revision_id}/search")
    async def search(revision_id: str, request: Request):
        keys = {"query", "regex", "case_sensitive", "whole_word", "chapter_id", "block_ids", "offset", "limit"}
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 128 * 1024:
                raise DomainError("search_request", "查找请求超出大小上限", 413)
            body.extend(chunk)
        try:
            payload = json.loads(body)
        except (ValueError, RecursionError) as exc:
            raise DomainError("search_request", "查找参数格式无效") from exc
        if not isinstance(payload, dict):
            raise DomainError("search_request", "查找参数格式无效")
        fields(payload, keys, {"query"})

        cancelled = Event()

        async def watch_disconnect():
            while (await request.receive())["type"] != "http.disconnect":
                pass
            cancelled.set()

        watcher = asyncio.create_task(watch_disconnect())
        try:
            return await run_in_threadpool(searcher.search, revision_id, cancelled, **payload)
        finally:
            cancelled.set()
            watcher.cancel()
            with suppress(asyncio.CancelledError):
                await watcher

    return router
