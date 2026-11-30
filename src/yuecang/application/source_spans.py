"""Shared range checks for selecting and authenticating frozen source text."""
from yuecang.storage.project import DomainError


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
