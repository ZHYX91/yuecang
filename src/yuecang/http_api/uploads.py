from __future__ import annotations

import tempfile
from contextlib import ExitStack, asynccontextmanager
from functools import partial
from pathlib import Path

from anyio import CancelScope, to_thread
from fastapi import APIRouter, Request
from python_multipart.exceptions import MultipartParseError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from yuecang import formats
from yuecang.application.txt_preview import TxtPreviews
from yuecang.core import encoding
from yuecang.formats import common, txt_layout
from yuecang.jobs import JobQueue, process_reservation_owner
from yuecang.storage.project import DomainError, canonical, digest, linked, uid

from .requests import fields


class ProjectMultipartParser(MultiPartParser):
    def __init__(self, headers, body, directory, *, preview):
        super().__init__(headers, body, max_files=1 if preview else 100, max_fields=10, max_part_size=64 * 1024)
        self.directory = directory
        self.preview = preview
        self.spools = ExitStack()
        self.part_bytes = 0
        self.complete = False

    def on_part_begin(self):
        super().on_part_begin()
        self.part_bytes = 0

    def on_headers_finished(self):
        super().on_headers_finished()
        upload = self._current_part.file
        if upload is not None:
            # Replace Starlette's empty spool before it can roll to system tmp.
            upload.file.close()
            upload.file = self.spools.enter_context(tempfile.TemporaryFile(mode="w+b", dir=self.directory))

    def on_part_data(self, data, start, end):
        if self._current_part.file is not None:
            self.part_bytes += end - start
            if self.preview and self.part_bytes > encoding.MAX_RECOVERY_BYTES:
                raise DomainError("txt_preview_limit", "分段预览上限为 16 MiB，较大 TXT 请在导入选项选择分段方式。", 413)
            if self.part_bytes > common.MAX_INPUT_BYTES:
                raise DomainError("input_size", "单个来源超过格式处理上限", 413)
        super().on_part_data(data, start, end)

    def on_end(self):
        self.complete = True


def upload_length(request):
    lengths = request.headers.getlist("content-length")
    if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit() or request.headers.get("transfer-encoding"):
        raise DomainError("upload_length", "上传必须提供明确的 Content-Length", 411)
    digits = lengths[0].lstrip("0") or "0"
    # The doubled reservation must also fit a SQLite signed integer.
    length = int(digits) if len(digits) <= 19 else 0
    if not 0 < length < 2**62:
        raise DomainError("space_budget", "上传及暂存副本超过项目临时空间预算", 413)
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "multipart/form-data":
        raise DomainError("multipart", "请使用 multipart 文件上传", 415)
    return length


def reserve_upload(project, reservation, owner, size):
    if size > project.settings()["storage"]["temporary_bytes"]:
        raise DomainError("space_budget", "上传及暂存副本超过项目临时空间预算", 413)
    if linked(project.root / "tmp"):
        raise DomainError("linked_directory", "项目临时目录不能是链接")
    project.reserve(reservation, size, owner)


@asynccontextmanager
async def upload_form(request, project, *, preview=False):
    length = upload_length(request)
    reservation, owner = uid(), process_reservation_owner()
    size = 2 * length  # Spools and object-store copies can coexist.

    async def bounded_body():
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > length:
                raise DomainError("upload_length", "上传数据超过声明长度", 400)
            for offset in range(0, len(chunk), 1024 * 1024):
                part = chunk[offset:offset + 1024 * 1024]
                check = partial(project.check_reservation, reservation, size, owner, additional_bytes=len(part))
                await to_thread.run_sync(check)
                yield part
        if received != length:
            raise DomainError("upload_length", "上传数据长度不完整", 400)

    parser = ProjectMultipartParser(request.headers, bounded_body(), project.root / "tmp", preview=preview)
    with CancelScope(shield=True):
        await to_thread.run_sync(reserve_upload, project, reservation, owner, size)
    try:
        try:
            form = await parser.parse()
        except (MultiPartException, MultipartParseError):
            raise DomainError("multipart", "文件上传格式无效或字段过多", 400) from None
        if not parser.complete:
            raise DomainError("multipart", "文件上传未完整结束", 400)
        yield form, reservation, owner, length
    finally:
        with CancelScope(shield=True):
            try:
                await to_thread.run_sync(parser.spools.close)
            finally:
                await to_thread.run_sync(project.release_reservation, reservation, owner)


def upload_options(form):
    ocr = str(form.get("ocr", "false")).lower()
    if ocr not in {"true", "false"}:
        raise DomainError("ocr", "OCR 选项须为 true 或 false")
    selected_encoding = str(form.get("encoding", "auto"))
    try:
        encoding.validate_options(selected_encoding)
    except ValueError as exc:
        raise DomainError("text_options", str(exc)) from exc
    converter = str(form.get("doc_converter", "auto"))
    if converter not in {"auto", "libreoffice", "word", "wps"}:
        raise DomainError("doc_converter", "未知 DOC 转换器")
    layout = str(form.get("txt_layout", "paragraphs"))
    if layout not in txt_layout.MODES:
        raise DomainError("txt_layout", "未知的 TXT 分段方式")
    return ocr == "true", selected_encoding, converter, layout


def queue_imports(project, form, reservation, owner, length):
    ocr, selected_encoding, converter, layout = upload_options(form)
    jobs = []
    queue = JobQueue(project)
    for _, upload in form.multi_items():
        if not isinstance(upload, UploadFile):
            continue
        name = Path(upload.filename or "source.txt").name
        sha = project.put_stream(upload.file, "upload", owner=owner,
                                 max_bytes=min(length, common.MAX_INPUT_BYTES), reservation=reservation)
        suffix = Path(name).suffix.lower()
        payload = {"asset_sha": sha, "name": name, "ocr": ocr and suffix in formats.OCR_SUFFIXES,
                   "doc_converter": converter if suffix == ".doc" else "auto",
                   "encoding": selected_encoding if suffix in {".txt", ".md", ".markdown"} else "auto"}
        if layout != "paragraphs" and suffix == ".txt":
            payload["txt_layout"] = layout
        job = queue.enqueue("import", payload, input_key=digest(["import-v2", payload]))
        with project.connect() as db:
            latest = db.execute("""SELECT id FROM jobs WHERE kind='import' AND payload=?
                                    ORDER BY created DESC,rowid DESC LIMIT 1""", (canonical(payload),)).fetchone()
        if latest:
            job = queue.get(latest[0])
        if job["state"] == "succeeded" and job.get("result", {}).get("source_id"):
            prior = project.row("sources", job["result"]["source_id"])
            if not prior["block_count"]:
                job = queue.enqueue("import", payload, input_key=digest(["import-retry", payload, prior["id"]]))
        jobs.append(job)
    if not jobs:
        raise DomainError("files", "请选择要导入的文件")
    return {"jobs": jobs}


def uploads_router(project):
    txt_previews = TxtPreviews()
    router = APIRouter(prefix="/api")

    @router.get("/import-options")
    def import_options():
        from yuecang.formats.legacy_doc import detect_converters
        labels = {"libreoffice": "LibreOffice", "word": "Microsoft Word", "wps": "WPS 文字"}
        return {"encodings": [{"id": k, "label": v} for k, v in encoding.ENCODINGS.items()],
                "converters": [{"id": "auto", "label": "自动（仅 LibreOffice）", "available": True},
                               *[{**item, "label": labels[item["id"]]} for item in detect_converters()]]}

    @router.post("/imports/txt-preview/{token}")
    def preview_section(token: str, payload: dict, request: Request):
        fields(payload, {"txt_layout", "block_index"}, {"txt_layout", "block_index"})
        if not isinstance(payload["txt_layout"], str) or payload["txt_layout"] not in txt_layout.MODES:
            raise DomainError("txt_layout", "未知的 TXT 分段方式")
        return txt_previews.section(request.cookies.get("yuecang-session"), payload["txt_layout"],
                                    payload["block_index"], token=token)

    @router.post("/imports/txt-preview")
    async def preview_upload(request: Request):
        async with upload_form(request, project, preview=True) as (form, _, _, _):
            _, selected_encoding, _, layout = upload_options(form)
            files = [value for _, value in form.multi_items() if isinstance(value, UploadFile)]
            if len(files) != 1 or Path(files[0].filename or "").suffix.lower() != ".txt":
                raise DomainError("txt_preview", "请选择一份 TXT 预览")
            try:
                index = int(form.get("block_index", 0))
            except (TypeError, ValueError):
                raise DomainError("txt_preview", "预览位置必须是块编号") from None
            section = partial(txt_previews.section, request.cookies.get("yuecang-session"), layout, index,
                              stream=files[0].file, encoding=selected_encoding)
            return await to_thread.run_sync(section)

    @router.post("/imports")
    async def imports(request: Request):
        async with upload_form(request, project) as (form, reservation, owner, length):
            # Keep the claim and spools alive until the copy and queue operations finish.
            return await to_thread.run_sync(queue_imports, project, form, reservation, owner, length)

    return router
