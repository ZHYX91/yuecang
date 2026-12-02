"""Shared range checks for selecting and authenticating frozen source text."""
from copy import deepcopy

from yuecang.core.hashing import sha256_text
from yuecang.storage.project import DomainError, uid


AUTO_USED = "已关联图书"


def selection_ids(item):
    if not isinstance(item, dict) or any(not isinstance(item.get(key), str) or not item[key]
                                        for key in ("source_id", "block_id")):
        raise DomainError("selection", "来源片段须包含有效来源和内容块标识")
    return item["source_id"], item["block_id"]


def selection_range(item, block):
    if block is None:
        raise DomainError("source_block", "来源内容块不存在")
    start, end = item.get("start", 0), item.get("end", len(block["text"]))
    if start is None:
        start = 0
    if end is None:
        end = len(block["text"])
    if any(type(v) is not int for v in (start, end)) or not 0 <= start <= end <= len(block["text"]):
        raise DomainError("span", "来源范围越界")
    if start == end and block["type"] not in {"figure", "unknown", "formula", "table"}:
        raise DomainError("span", "文本片段不能为空")
    if block["type"] in {"figure", "unknown", "formula", "table"} and (start != 0 or end != len(block["text"])):
        raise DomainError("structured_span", "图像、公式和表格须整块选入；不能用文字范围截断其结构")
    return start, end


def copy_source_block(selection):
    """Freeze one source range as a manuscript block."""
    original = selection["block"]
    span = {key: selection[key] for key in ("source_id", "block_id", "start", "end")}
    start, end = span["start"], span["end"]
    # Embedded resources have block ownership but lack character coordinates.
    # A partial copy would incorrectly bring every resource into the manuscript.
    if original.get("resources") and (start != 0 or end != len(original["text"])):
        raise DomainError("structured_span", "此块包含图片、公式或附件，请整块选入整理稿")
    text = original["text"][start:end]
    block = deepcopy(original)
    block.update(id=uid(), text=text, source_id=span["source_id"], source_span=span, provenance=[{
        "kind": "copy", "source": span, "output_start": 0, "output_end": len(text), "text_sha256": sha256_text(text)
    }])
    return block
