"""Render the original PDF page referenced by an imported source block."""
from __future__ import annotations

import io
import math
import threading

from yuecang.storage.project import DomainError


# PDFium does not support simultaneous calls from multiple threads in this process.
_RENDER_LOCK = threading.Lock()
MAX_SIDE = 1440


def source_page_png(wb, source_id, block_id):
    preview = wb.sources.preview
    source = preview.header(source_id, metadata=True)
    if source["source_format"] != "pdf":
        raise DomainError("page_preview", "此来源没有 PDF 原页", 404)
    with preview.open(source) as (_, index):
        ordinal = index.positions.get(block_id) if index is not None else None
        number = index.pages[ordinal] if ordinal is not None else None
    if type(number) is not int or number < 1:
        raise DomainError("page_preview", "这个来源块没有原页定位", 404)
    sha = source["asset_sha"]
    path = wb.project.object_path(sha)
    if wb.project.hash_file(path) != sha:
        raise DomainError("corrupt_object", "原件校验失败")
    import pypdfium2 as pdfium
    try:
        with _RENDER_LOCK, pdfium.PdfDocument(str(path)) as document:
            if number > len(document):
                raise DomainError("page_preview", "原件中没有该页", 404)
            page = document[number - 1]
            try:
                width, height = page.get_size()
                if not all(math.isfinite(value) and value > 0 for value in (width, height)):
                    raise DomainError("page_preview", "此页尺寸无法预览")
                scale = min(2.0, (MAX_SIDE-1) / max(width, height))
                bitmap = page.render(scale=scale)
                try:
                    with bitmap.to_pil() as image, io.BytesIO() as buffer:
                        image.save(buffer, "PNG")
                        return buffer.getvalue()
                finally:
                    bitmap.close()
            finally:
                page.close()
    except DomainError:
        raise
    except (pdfium.PdfiumError, ValueError, OverflowError, OSError) as exc:
        raise DomainError("page_preview", "无法呈现此 PDF 原页，请下载原件核对") from exc
