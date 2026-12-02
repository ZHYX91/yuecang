"""Full-source comparison with bounded text reads and paged differences."""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter, OrderedDict
from contextlib import contextmanager, ExitStack
from difflib import SequenceMatcher
from threading import Lock

from yuecang.core.text_diff import CHAR_DIFF_LIMIT, MATCH_PAIR_LIMIT, compare_texts
from yuecang.storage.project import DomainError


CHARACTER_BUDGET = 200_000
BLOCK_MATCH_BUDGET = 100_000
BLOCK_RULE_VERSION = "source-block-hash-paged-v1"
REGION_BUDGET = 4096


class SourceComparison:
    def __init__(self, preview):
        self.preview = preview
        self.results = OrderedDict()
        self.lock = Lock()

    @contextmanager
    def _pair(self, lhs, rhs):
        with ExitStack() as stack:
            a, b = (self.preview.header(sid) for sid in (lhs, rhs))
            left = _Text(*stack.enter_context(self.preview.open(a)))
            right = _Text(*stack.enter_context(self.preview.open(b)))
            yield (a["blocks_sha"], b["blocks_sha"]), left, right

    def _compare(self, key, left, right):
        with self.lock:
            result = self.results.get(key)
            if result is not None:
                self.results.move_to_end(key)
                return result
        if left.length + right.length <= CHARACTER_BUDGET:
            result = compare_texts(left.slice(0, left.length), right.slice(0, right.length))
            result["comparison_mode"] = "character"
        else:
            result = _large_comparison(left, right)
        result.update(left_chars=left.length, right_chars=right.length)
        opcodes = result.get("opcodes", [])
        result["opcodes"] = opcodes
        result["difference_region_count"] = len(opcodes)
        result["unresolved_region_count"] = sum(row["tag"] == "unresolved" for row in opcodes)
        # Detailed diagnostics can grow with the number of regions; region
        # detail belongs on the requested page.
        result.pop("alignment_diagnostics", None)
        if len(opcodes) <= REGION_BUDGET:
            with self.lock:
                self.results[key] = result
                if len(self.results) > 8:
                    self.results.popitem(last=False)
        return result

    def page(self, left_source_id, right_source_id, *, offset=0, limit=10):
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 20:
            raise DomainError("comparison_page", "来源差异分页范围无效")
        with self._pair(left_source_id, right_source_id) as (key, left, right):
            result = self._compare(key, left, right)
            rows = []
            for row in result["opcodes"][offset:offset + limit]:
                a, b = row["left_span"]
                c, d = row["right_span"]
                rows.append(dict(row, left_preview=left.slice(a, min(b, a + 300)),
                                 right_preview=right.slice(c, min(d, c + 300))))
        return {**result, "opcodes": rows, "offset": offset, "difference_page_size": limit,
                "difference_page_count": (result["difference_region_count"] + limit - 1) // limit}

    def excerpt(self, left_source_id, right_source_id, *, index, left_offset=0, right_offset=0, limit=1000):
        if (type(index) is not int or index < 0 or type(limit) is not int or not 1 <= limit <= 4000 or
                any(type(offset) is not int or offset < 0 for offset in (left_offset, right_offset))):
            raise DomainError("comparison_page", "差异摘录范围无效")
        with self._pair(left_source_id, right_source_id) as (key, left, right):
            result = self._compare(key, left, right)
            if index >= len(result["opcodes"]):
                raise DomainError("comparison_region", "没有这个差异区间", 404)
            row = result["opcodes"][index]
            return {"left": _text_page(left, row["left_span"], left_offset, limit),
                    "right": _text_page(right, row["right_span"], right_offset, limit)}


class _Text:
    def __init__(self, file, index):
        self.file = file
        self.index = index
        self.length = index.text_length if index is not None else 0

    def offset(self, number):
        if number == self.count:
            return self.length
        return self.index.text_offsets[number]

    @property
    def count(self):
        return len(self.index) if self.index is not None else 0

    def slice(self, start, end):
        if start >= end:
            return ""
        index, parts = self.index, []
        first = bisect_right(index.text_offsets, start) - 1
        for number in range(first, len(index)):
            origin = index.text_offsets[number]
            if origin >= end:
                break
            term = origin + index.text_lengths[number]
            if start < term:
                _, (text,) = index.excerpts(self.file, number, (max(0, start - origin), end - origin))
                parts.append(text)
            if start <= term < end and number + 1 < len(index):
                parts.append("\n")
        return "".join(parts)

    def token(self, number):
        # A paragraph token includes its trailing delimiter when the source
        # has another block. Identical final and interior blocks differ here.
        return self.index.text_hash(number), number + 1 < self.count


def _text_page(text, scope, offset, limit):
    begin, end = scope
    total = end - begin
    if offset > total:
        raise DomainError("comparison_page", "差异摘录起点越界")
    stop = min(offset + limit, total)
    return {"text": text.slice(begin + offset, begin + stop), "offset": offset,
            "total": total, "next_offset": stop if stop < total else None}


def _positional_runs(left, right, i, j, k, l):
    """Recover exact aligned repeats when the anchor matcher excluded popular blocks."""
    if j - i != l - k:
        yield "replace", i, j, k, l
        return
    begin, previous = 0, None
    for offset in range(j - i):
        tag = "equal" if left.token(i + offset) == right.token(k + offset) else "replace"
        if previous is not None and tag != previous:
            yield previous, i + begin, i + offset, k + begin, k + offset
            begin = offset
        previous = tag
    if previous is not None:
        yield previous, i + begin, j, k + begin, l


def _block_ranges(left, right):
    prefix = suffix = 0
    size = min(left.count, right.count)
    while prefix < size and left.token(prefix) == right.token(prefix):
        prefix += 1
    while suffix < size - prefix and left.token(left.count - 1 - suffix) == right.token(right.count - 1 - suffix):
        suffix += 1
    a_end, b_end = left.count - suffix, right.count - suffix
    yield "equal", 0, prefix, 0, prefix
    if (a_end - prefix) + (b_end - prefix) <= BLOCK_MATCH_BUDGET:
        a = [left.token(number) for number in range(prefix, a_end)]
        b = [right.token(number) for number in range(prefix, b_end)]
        counts, other_counts = Counter(a), Counter(b)
        popular = len(b) // 100 + 1 if len(b) >= 200 else len(b)
        pairs = sum(counts[key] * count for key, count in other_counts.items() if count <= popular)
        if pairs <= MATCH_PAIR_LIMIT:
            for tag, i, j, k, l in SequenceMatcher(None, a, b, autojunk=True).get_opcodes():
                i, j, k, l = prefix + i, prefix + j, prefix + k, prefix + l
                if tag == "replace":
                    yield from _positional_runs(left, right, i, j, k, l)
                else:
                    yield tag, i, j, k, l
        else:
            yield from _positional_runs(left, right, prefix, a_end, prefix, b_end)
    else:
        yield from _positional_runs(left, right, prefix, a_end, prefix, b_end)
    yield "equal", a_end, left.count, b_end, right.count


def _large_comparison(left, right):
    result = {"relation": "different_text_needs_review", "automatic_equivalence": False,
              "complete_difference_coverage": True, "rule_version": BLOCK_RULE_VERSION,
              "comparison_mode": "block", "containment": None, "opcodes": []}
    if not left.length or not right.length:
        return {**result, "relation": "empty_or_uncertain", "complete_difference_coverage": False}
    if left.index.text_sha == right.index.text_sha:
        return {**result, "relation": "exact_text_equal", "automatic_equivalence": True, "equal_chars": left.length}
    rows, budget, equal = result["opcodes"], CHARACTER_BUDGET, 0
    for tag, i, j, k, l in _block_ranges(left, right):
        a, b, c, d = left.offset(i), left.offset(j), right.offset(k), right.offset(l)
        if tag == "equal":
            equal += b - a
            continue
        if a == b and c == d:
            continue
        if len(rows) >= REGION_BUDGET - 1:
            rows.append(_region("unresolved", a, left.length, c, right.length))
            break
        size = (b - a) + (d - c)
        if tag == "replace" and a < b and c < d and size <= min(budget, CHAR_DIFF_LIMIT):
            budget -= size
            detail = compare_texts(left.slice(a, b), right.slice(c, d))
            if len(rows) + len(detail["opcodes"]) < REGION_BUDGET:
                equal += detail["equal_chars"]
                for row in detail["opcodes"]:
                    x, y = row["left_span"]
                    p, q = row["right_span"]
                    rows.append(dict(row, left_span=[a + x, a + y], right_span=[c + p, c + q]))
                continue
        rows.append(_region("insert" if a == b else "delete" if c == d else "unresolved", a, b, c, d))
    result.update(equal_chars=equal, changed_chars=sum(row["left_chars"] + row["right_chars"] for row in rows),
                  large_unmatched_regions=any(row["tag"] == "unresolved" for row in rows))
    return result


def _region(tag, a, b, c, d):
    return {"tag": tag, "left_span": [a, b], "right_span": [c, d], "left_chars": b - a, "right_chars": d - c}
