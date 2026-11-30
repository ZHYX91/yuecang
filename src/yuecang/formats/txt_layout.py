"""TXT layout decisions in decoded Unicode coordinates, shared by preview and import."""
from __future__ import annotations

import re

from yuecang.core.parsing import chapter_heading_ordinal

MODES = {"paragraphs", "lines", "inspect_breaks"}
LINE_ENDINGS = "\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029"
LINE = re.compile(r".*?(?:\r\n|[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]|$)", re.DOTALL)


def _heading(text):
    return bool(text and len(text) <= 120 and (
        re.fullmatch(r"《[^》\r\n]+》", text) or chapter_heading_ordinal(text) is not None or
        re.match(r"^(?:chapter|part|book)\s+(?:\d+|[IVXLCDM]+)\b", text, re.I)))


def blocks(text, mode):
    if not isinstance(mode, str) or mode not in MODES:
        raise ValueError("未知的 TXT 分段方式")
    start = 0

    def emit(left, right, kind="paragraph"):
        for a in range(left, right, 4096):
            yield kind, a, min(right, a + 4096)

    for match in LINE.finditer(text):
        if match.start() == match.end():
            break
        line = match[0]
        stripped = line.strip()
        heading = _heading(stripped)
        if mode == "lines":
            if stripped:
                stop = match.start() + len(line.rstrip(LINE_ENDINGS))
                yield from emit(match.start(), stop, "heading" if heading else "paragraph")
        elif heading:
            yield from emit(start, match.start())
            yield from emit(match.start(), match.end(), "heading")
            start = match.end()
        elif not stripped:
            yield from emit(start, match.end())
            start = match.end()
    if mode != "lines":
        yield from emit(start, len(text))


def suspect_breaks(text):
    """Locate line endings between unfinished text and an unindented continuation."""
    return [{"start": m.start(), "end": m.end()} for m in re.finditer(
        r"(?<=[\w，、,])(?:\r\n|\r|\n)(?=[^\W_])", text)]


def preview(text, mode, index):
    if index < 0:
        raise ValueError("预览起始块不能小于零")
    items, count = [], 0
    for kind, start, end in blocks(text, mode):
        number = count
        count += 1
        if number < 2 or index <= number < index + 4:
            value = text[start:end]
            items.append({"index": number, "type": kind, "text": value, "start": start, "end": end,
                          "breaks": suspect_breaks(value) if mode == "inspect_breaks" and kind == "paragraph" else []})
    if count and index >= count:
        raise ValueError(f"此方式共 {count} 块，请选择有效编号")
    if not items:
        return {"count": count, "items": [], "original": ""}
    first = next((b["start"] for b in items if b["index"] == index), 0)
    return {"count": count, "items": items, "original": text[first:first + 2000]}
