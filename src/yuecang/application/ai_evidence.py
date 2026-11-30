"""Book- and edition-scoped evidence for human-reviewed AI edits."""
from __future__ import annotations

import re
from collections import Counter, OrderedDict
from functools import cached_property
from threading import Lock

from yuecang.application.service import unpack
from yuecang.storage.project import DomainError

# Bounds are independent of provider context size: a large budget must not make
# every target carry an entire book of evidence.
MAX_TARGET_CHARS = 2400
MAX_EVIDENCE_CHARS = 6000
MAX_EVIDENCE_SPANS = 12
EVIDENCE_CONTEXT = 64


def _merge_windows(windows):
    merged = []
    for source, block, start, end in sorted(set(windows)):
        if merged and merged[-1][:2] == (source, block) and start <= merged[-1][3]:
            previous = merged.pop()
            merged.append((source, block, previous[2], max(end, previous[3])))
        else:
            merged.append((source, block, start, end))
    return merged


class EditionEvidence:
    def __init__(self, project, sources, assigned):
        self.allowed, self.blocks = {}, {}
        for sid, bid, start, end in _merge_windows(assigned):
            self.allowed.setdefault((sid, bid), []).append((start, end))
        self.characters = 0
        self.window_count = 0
        for sid, sha in sources:
            for block in project.read_json(sha):
                key = sid, block["id"]
                if key in self.allowed:
                    # Retain only authorized spans, including for a partially assigned block.
                    ranges = [(a, z, block["text"][a:z]) for a, z in self.allowed[key]]
                    self.blocks[key] = block["type"], ranges
                    for _, _, text in ranges:
                        self.characters += len(text)
                        if text:
                            self.window_count += 1 + (max(0, len(text) - 900) + 719) // 720

    @cached_property
    def similarity_index(self):
        postings, segments = {}, []
        for key, (_, ranges) in sorted(self.blocks.items()):
            for start, end, text in ranges:
                for left in range(start, end, 720):
                    right = min(end, left + 900)
                    tokens = self.tokens(text[left-start:right-start])
                    number = len(segments)
                    segments.append(((*key, left, right), tokens))
                    for token in tokens:
                        matches = postings.setdefault(token, [])
                        if len(matches) <= 512:
                            matches.append(number)
                    if right == end:
                        break
        return postings, segments

    @staticmethod
    def tokens(text):
        normalized = "".join(re.findall(r"\w", text.casefold()))
        if len(normalized) < 3:
            return {normalized} if normalized else set()
        # Stable selection keeps index memory bounded per source window while
        # retaining common shingles when the target/window boundaries differ.
        return set(sorted({normalized[i:i+3] for i in range(len(normalized)-2)})[:256])

    def similar(self, text, ancestors):
        tokens = self.tokens(text)
        if not tokens or self.blocks.keys() <= ancestors:
            return []
        postings, segments = self.similarity_index
        counts = Counter()
        informative = sorted((t for t in tokens if t in postings), key=lambda t: (len(postings[t]), t))[:32]
        for token in informative:
            # Repeated boilerplate alone should not flood a target with distant
            # candidates. Ancestral evidence still works for repetitive books.
            if len(postings[token]) <= 512:
                counts.update(postings[token])
        ranked = []
        for number, count in counts.items():
            window, other_tokens = segments[number]
            overlap = len(tokens & other_tokens)
            score = overlap / max(1, min(len(tokens), len(other_tokens)))
            if window[:2] not in ancestors and overlap >= min(2, len(tokens)) and score >= 0.12:
                ranked.append((-score, -count, window))
        selected, seen = [], set()
        for _, _, window in sorted(ranked):
            if window[:2] not in seen:
                selected.append(window)
                seen.add(window[:2])
                if len(selected) == 3:
                    break
        return selected

    def payload(self, windows):
        sources = {}
        for source_id, block_id, start, end in _merge_windows(windows):
            source = sources.setdefault(source_id, {})
            kind, ranges = self.blocks[source_id, block_id]
            # Windows are the intersection with one merged assignment span.
            text = next(value[start-a:end-a] for a, z, value in ranges if a <= start <= end <= z)
            block = source.setdefault(block_id, {"id": block_id, "type": kind, "spans": []})
            block["spans"].append({"start": start, "end": end, "text": text})
        return [{"id": source, "blocks": list(blocks.values())} for source, blocks in sources.items()]


class EditionEvidenceCache:
    def __init__(self, project):
        self.project = project
        self.entries = OrderedDict()
        self.lock = Lock()

    def get(self, revision):
        scope = revision["book_id"], revision["edition_id"]
        with self.project.connect() as db:
            db.execute("BEGIN")
            generation = db.execute("SELECT value FROM meta WHERE key='assignment_generation'").fetchone()[0]
            sources = [tuple(row) for row in db.execute("""
                SELECT DISTINCT a.source_id,s.blocks_sha FROM assignments a JOIN sources s ON s.id=a.source_id
                WHERE a.book_id=? AND a.edition_id=? ORDER BY a.source_id""", scope)]
            files = []
            for _, sha in sources:
                stat = self.project.object_path(sha).stat()
                files.append((sha, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
            key = (*scope, generation, tuple(files))
            with self.lock:
                if key in self.entries:
                    self.entries.move_to_end(key)
                    return self.entries[key], generation
            assigned = [tuple(row) for row in db.execute("""SELECT source_id,block_id,start,end FROM assignments
                         WHERE book_id=? AND edition_id=?""", scope)]
        evidence = EditionEvidence(self.project, sources, assigned)
        # Oversized editions use the same evidence algorithm for this request without
        # pinning the book between requests. Jobs never share another project's cache.
        if evidence.window_count <= 1024 and len(evidence.allowed) <= 2048 and evidence.characters <= 1_000_000:
            with self.lock:
                self.entries[key] = evidence
                self.entries.move_to_end(key)
                while len(self.entries) > 2:
                    self.entries.popitem(last=False)
        return evidence, generation


class EvidenceWindows:
    def __init__(self, wb, revision, edition):
        self.wb = wb
        self.edition = edition
        self.revisions = {revision["id"]: {b["id"]: b for b in revision["blocks"]}}
        self.operations = {}
        self.history = OrderedDict()

    def for_slice(self, revision_id, block_id, start, end):
        target_text = self.revisions[revision_id][block_id]["text"][start:end]
        todo, visited, ranges = [(revision_id, block_id, start, end)], set(), []
        while todo:
            rev, block_id, start, end = todo.pop()
            marker = (rev, block_id, start, end)
            if marker in visited:
                continue
            visited.add(marker)
            if len(visited) > 10000:
                raise DomainError("ai_ancestry", "来源历史过深，无法安全准备本次审阅")
            if rev in self.revisions:
                block = self.revisions[rev].get(block_id)
            else:
                if rev not in self.history:
                    if len(self.history) >= 3:
                        self.history.popitem(last=False)
                    self.history[rev] = {b["id"]: b for b in self.wb.revision(rev)["blocks"]}
                self.history.move_to_end(rev)
                block = self.history[rev].get(block_id)
            if not block:
                continue
            # Insertions retain adjacent ancestral context, never another book.
            if start == end:
                start, end = max(0, start - 1), min(len(block["text"]), end + 1)
            for p in block.get("provenance", []):
                left, right = max(start, p["output_start"]), min(end, p["output_end"])
                if left >= right:
                    continue
                if p["kind"] == "copy":
                    offset = left - p["output_start"]
                    if "source" in p:
                        source = p["source"]
                        a = source["start"] + offset
                        ranges.append((source["source_id"], source["block_id"], a, a + right - left))
                    else:
                        a = p["start"] + offset
                        todo.append((p["revision_id"], p["block_id"], a, a + right - left))
                elif p["kind"] == "edit":
                    for e in p.get("evidence", []):
                        if "source_id" in e:
                            ranges.append((e["source_id"], e["block_id"], e["start"], e["end"]))
                        elif e.get("kind") == "merge_input":
                            todo.append((e["revision_id"], e["block_id"], e["start"], e["end"]))
                    op_id = p["operation_id"]
                    if op_id not in self.operations:
                        with self.wb.project.connect() as db:
                            row = db.execute("SELECT * FROM operations WHERE id=?", (op_id,)).fetchone()
                        if row is None:
                            raise DomainError("ai_ancestry", "来源编辑记录缺失，无法安全准备审阅")
                        self.operations[op_id] = unpack(row)
                    operation = self.operations[op_id]
                    old = operation["payload"]
                    width = p["output_end"] - p["output_start"]
                    old_width = old["end"] - old["start"]
                    a = old["start"] + (left - p["output_start"]) * old_width // width
                    b = old["start"] + (right - p["output_start"]) * old_width // width
                    todo.append((operation["input_revision"], old["input_block"], a, b))
        windows, remaining = [], MAX_EVIDENCE_CHARS
        for source, block, start, end in ranges:
            for a, b in self.edition.allowed.get((source, block), []):
                # Center oversized ancestors on the corresponding local range.
                left, right = max(a, start - EVIDENCE_CONTEXT), min(b, end + EVIDENCE_CONTEXT)
                if left >= right:
                    continue
                right = min(right, left + MAX_TARGET_CHARS + 2 * EVIDENCE_CONTEXT, left + remaining)
                windows.append((source, block, left, right))
                remaining -= right - left
                if len(windows) >= 4 or remaining <= 0:
                    break
            if len(windows) >= 4 or remaining <= 0:
                break
        for source, block, start, end in self.edition.similar(target_text, {w[:2] for w in windows}):
            if remaining <= 0:
                break
            end = min(end, start + remaining)
            windows.append((source, block, start, end))
            remaining -= end - start
        return _merge_windows(windows)
