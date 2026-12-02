"""Book terminology, branch-bound reading notes and read-only export checks."""
import json
import time
from collections import Counter, OrderedDict, defaultdict
from threading import Lock

from .review_scope import chapters
from .structure import has_manuscript_content

from yuecang.storage.project import DomainError, canonical, uid

LINEAGE = """WITH RECURSIVE lineage(id) AS (
    VALUES (?) UNION ALL SELECT r.parent_id FROM revisions r JOIN lineage l
    ON r.id=l.id WHERE r.parent_id IS NOT NULL) """


def current_head(wb, db, branch_id, revision_id):
    branch = wb.project.row("branches", branch_id, db)
    if branch["head_revision_id"] != revision_id:
        raise DomainError("revision_conflict", "分支已前进，请打开最新修订后再操作", 409)
    return branch


def reading_notes(db, revision_id, branch_id=None):
    records = db.execute(LINEAGE + """
        SELECT n.* FROM reading_notes n JOIN lineage l ON l.id=n.revision_id
        WHERE (? IS NULL OR n.branch_id=?) ORDER BY n.created DESC,n.id""", (revision_id, branch_id, branch_id))
    return [dict(row) | {"anchors": json.loads(row["anchors"])} for row in records]


def _queue_page(db, wb, revision, branch_id, state, scope, search, offset, limit):
    if state not in {"open", "resolved", "all"} or not 0 <= offset < 2**63 or not 1 <= limit <= 100:
        raise DomainError("note_filter", "批注状态或分页范围无效")
    sections = chapters(revision["blocks"])
    if scope not in {"all", "historical"} and not any(chapter["id"] == scope for chapter in sections):
        raise DomainError("note_filter", "当前修订没有所选章节")
    # Temporary index on this connection only. Sort by the current manuscript,
    # not the insertion date, while retaining notes whose block has gone away.
    db.execute("CREATE TEMP TABLE note_positions(block_id TEXT PRIMARY KEY,number INTEGER,chapter TEXT)")
    positions = ((bid, chapter["id"]) for chapter in sections for bid in chapter["block_ids"])
    db.executemany("INSERT INTO note_positions VALUES(?,?,?)",
                   ((bid, number, chapter_id) for number, (bid, chapter_id) in enumerate(positions, 1)))
    where = """ FROM reading_notes n JOIN lineage l ON l.id=n.revision_id
        LEFT JOIN note_positions p ON p.block_id=n.block_id WHERE n.branch_id=?"""
    params = [revision["id"], branch_id]
    if scope == "historical":
        where += " AND p.block_id IS NULL"
    elif scope != "all":
        where += " AND p.chapter=?"
        params.append(scope)
    if search.strip():
        where += " AND instr(lower(n.body),lower(?))>0"
        params.append(search.strip())
    counts = dict(db.execute(LINEAGE + "SELECT n.state,count(*)" + where + " GROUP BY n.state", params))
    total = sum(counts.values()) if state == "all" else counts.get(state, 0)
    if state != "all":
        where += " AND n.state=?"
        params.append(state)
    offset = min(offset, (max(total, 1) - 1) // limit * limit)
    rows = db.execute(LINEAGE + "SELECT n.*,p.number,p.chapter" + where + """
        ORDER BY p.number IS NULL,p.number,n.start,n.created,n.id LIMIT ? OFFSET ?""", (*params, limit, offset))
    items = [dict(row) | {"anchors": json.loads(row["anchors"])} for row in rows]
    excerpts_by_revision = defaultdict(list)
    for note in items:
        excerpts_by_revision[revision["id"] if note["number"] else note["revision_id"]].append(note)
    # Only read frozen documents for historical notes visible on this page.
    for revision_id, notes in excerpts_by_revision.items():
        document = revision if revision_id == revision["id"] else wb.revision(revision_id)
        by_id = {b["id"]: b["text"] for b in document["blocks"]}
        for note in notes:
            a, z = note["start"], note["end"]
            note["excerpt"] = by_id[note["block_id"]][a:min(z, a + 140)] + ("…" if z - a > 140 else "")
    return {"notes": items, "total": total, "offset": offset, "open_count": counts.get("open", 0),
            "chapters": [{"id": c["id"], "title": c["title"]} for c in sections]}


def editorial_records(wb, revision_id, branch_id, note_state=None, scope="all", search="", offset=0, limit=20):
    revision = wb.revision(revision_id, summary=note_state is None)
    with wb.project.connect() as db:
        db.execute("BEGIN")
        if wb.project.row("branches", branch_id, db)["book_id"] != revision["book_id"]:
            raise DomainError("wrong_book", "分支与修订不属于同一本图书")
        terms = db.execute("SELECT * FROM book_terms WHERE book_id=? ORDER BY spelling", (revision["book_id"],))
        result = {"terms": [dict(r) for r in terms]}
        if note_state is None:
            result["notes"] = reading_notes(db, revision_id, branch_id)
        else:
            result.update(_queue_page(db, wb, revision, branch_id, note_state, scope, search, offset, limit))
        return result

def add_note(wb, branch_id, expected_revision_id, block_id, start, end, body):
    from .source_witnesses import source_anchors
    if not isinstance(body, str) or not 1 <= len(body.strip()) <= 4000:
        raise DomainError("note_body", "请输入 1–4000 字的批注")
    revision = wb.revision(expected_revision_id)
    block = next((b for b in revision["blocks"] if b["id"] == block_id), None)
    if (not block or type(start) is not int or type(end) is not int
            or not 0 <= start <= end <= len(block["text"])):
        raise DomainError("note_range", "批注范围超出原修订")
    anchors = source_anchors(wb, expected_revision_id, block_id, start, end)
    note_id = uid()
    with wb.project.transaction() as db:
        current_head(wb, db, branch_id, expected_revision_id)
        db.execute("INSERT INTO reading_notes VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (note_id, branch_id, expected_revision_id, block_id, start, end, body.strip(),
                    canonical(anchors), "open", time.time()))
        wb.project.event(db, "note.created", note_id)
    return {"id": note_id}


def set_note_state(wb, branch_id, expected_revision_id, note_id, state):
    if state not in ("open", "resolved"):
        raise DomainError("note_state", "未知批注状态")
    with wb.project.transaction() as db:
        current_head(wb, db, branch_id, expected_revision_id)
        row = db.execute(LINEAGE + """SELECT n.id FROM reading_notes n JOIN lineage l ON l.id=n.revision_id
            WHERE n.id=? AND n.branch_id=?""", (expected_revision_id, note_id, branch_id)).fetchone()
        if not row:
            raise DomainError("note_anchor", "此批注不属于当前分支历史", 404)
        db.execute("UPDATE reading_notes SET state=? WHERE id=?", (state, note_id))
        wb.project.event(db, "note.updated", note_id)
    return {"id": note_id, "state": state}


def add_term(wb, branch_id, expected_revision_id, spelling, preferred=""):
    if not all(isinstance(s, str) and len(s) <= 80 and not any(c in s for c in "\r\n") for s in (spelling, preferred)):
        raise DomainError("term", "词条应在同一行，每项最多 80 字")
    spelling, preferred = spelling.strip(), preferred.strip()
    if not spelling or spelling == preferred:
        raise DomainError("term", "请填写词形；推荐写法须和待核词形不同")
    with wb.project.transaction() as db:
        book_id = current_head(wb, db, branch_id, expected_revision_id)["book_id"]
        existing = db.execute("SELECT id FROM book_terms WHERE book_id=? AND spelling=?", (book_id, spelling)).fetchone()
        if existing:
            raise DomainError("term_duplicate", "本书已有此词形", 409)
        term_id = uid()
        db.execute("INSERT INTO book_terms VALUES(?,?,?,?)", (term_id, book_id, spelling, preferred))
        wb.project.event(db, "term.created", term_id)
    return {"id": term_id}


def remove_term(wb, branch_id, expected_revision_id, term_id):
    with wb.project.transaction() as db:
        book = current_head(wb, db, branch_id, expected_revision_id)["book_id"]
        removed = db.execute("DELETE FROM book_terms WHERE id=? AND book_id=?", (term_id, book))
        if not removed.rowcount:
            raise DomainError("term_missing", "本书找不到此词条", 404)
        wb.project.event(db, "term.removed", term_id)
    return {"id": term_id}


def terminology_hits(blocks, terms, *, retained=False):
    # Longest literal spelling wins at each position, so an approved compound
    # can contain a shorter variant without reporting it as a misspelling.
    root = {}
    for term in terms:
        node = root
        for ch in term["spelling"]:
            node = node.setdefault(ch, {})
        node[None] = term
    if not root:
        return
    for number, block in enumerate(blocks, 1):
        if block["type"] not in ("heading", "paragraph", "footnote", "list"):
            continue
        text, pos = block["text"], 0
        while pos < len(text):
            node, end, hit = root, pos, None
            while end < len(text) and text[end] in node:
                node = node[text[end]]
                end += 1
                if None in node:
                    hit = node[None]
            if hit is None:
                pos += 1
                continue
            if (not hit["preferred"]) == retained:
                yield (number, pos, hit)
            pos += len(hit["spelling"])


def protected_spellings(project, book_id, block, start, old, new):
    """Flag glossary entries covered by the model's changed span, using frozen code points."""
    left = 0
    shared = min(len(old), len(new))
    while left < shared and old[left] == new[left]:
        left += 1
    if left == len(old) == len(new):
        return []
    right = 0
    while right < shared - left and old[-1 - right] == new[-1 - right]:
        right += 1
    a, b = start + left, start + len(old) - right
    covered = {}
    with project.connect() as db:
        terms = db.execute("SELECT spelling,preferred FROM book_terms WHERE book_id=?", (book_id,))
        for _, pos, term in terminology_hits([block], terms, retained=True):
            if pos >= b:
                break
            spelling = term["spelling"]
            if pos + len(spelling) > a:
                covered[spelling] = None
    return list(covered)


QUALITY_CATEGORIES = ("empty", "empty_chapter", "empty_heading", "duplicate", "structure", "format",
                      "resource", "revision_issue", "pending", "note", "term")


def _scan_blocks(blocks, format, report):
    if not has_manuscript_content(blocks):
        report("empty", "整理稿没有内容")
    headings = []  # (level, block number, had body)
    seen = {}
    def close_heading():
        level, number, has_body = headings.pop()
        if not has_body:
            report("empty_chapter", "标题下没有正文", number)
        elif headings:
            headings[-1][2] = True

    for number, block in enumerate(blocks, 1):
        kind, text, attrs = block["type"], block["text"].strip(), block.get("attributes") or {}
        resources = block.get("resources", [])
        if kind == "heading":
            level = block.get("level") or 1
            while headings and headings[-1][0] >= level:
                close_heading()
            if not text:
                report("empty_heading", "标题文字为空", number)
            headings.append([level, number, False])
        elif headings and (text or resources):
            headings[-1][2] = True
        if kind == "paragraph" and text:
            if text in seen:
                report("duplicate", f"正文与第 {seen[text]} 块相同，请核对是否有意重复", number,
                       related_block_id=blocks[seen[text] - 1]["id"], related_number=seen[text])
            else:
                seen[text] = number
        if attrs.get("structure_stale"):
            report("structure", "结构块已编辑，导出使用当前文字，原结构可回到整理稿核对", number)
        if (format == "txt" and (kind not in ("paragraph", "heading", "code") or resources or attrs.get("raw_markdown"))
                or not attrs.get("raw_markdown") and format in ("markdown", "epub") and kind in ("unknown", "footnote", "formula", "table")
                or format == "epub" and attrs.get("raw_markdown")):
            report("format", "此块的排版或结构将在所选格式中简化", number)
        for resource in resources:
            sha = resource.get("sha256")
            report("resource", "找不到此块关联的资源文件", number, resource_sha=sha)
    while headings:
        close_heading()


def _live_checks(db, revision, report):
    revision_id = revision["id"]
    pending = db.execute(LINEAGE + """SELECT p.request_id,count(*) AS amount FROM proposals p JOIN branches b ON b.id=p.branch_id
        WHERE p.risk='high' AND p.state='pending' AND p.revision_id IN (SELECT id FROM lineage)
        AND (p.revision_id=? OR b.head_revision_id=?) GROUP BY p.request_id ORDER BY min(p.created),p.request_id""",
        (revision_id, revision_id, revision_id))
    for request in pending:
        report("pending", f"此审阅有 {request['amount']} 条高风险 AI 提案待处理", request_id=request["request_id"])
    notes = db.execute(LINEAGE + """, branch_history(branch_id,id) AS (
        SELECT id,head_revision_id FROM branches WHERE book_id=?
        UNION ALL SELECT h.branch_id,r.parent_id FROM branch_history h JOIN revisions r
        ON r.id=h.id WHERE r.parent_id IS NOT NULL)
        SELECT n.body,n.block_id,n.start,n.end,n.revision_id FROM reading_notes n JOIN lineage l ON l.id=n.revision_id
        WHERE n.state='open' AND (n.revision_id=? OR n.branch_id IN
        (SELECT branch_id FROM branch_history WHERE id=?)) ORDER BY n.created,n.id""",
        (revision_id, revision["book_id"], revision_id, revision_id))
    for note in notes:
        report("note", "未解决批注：" + note["body"][:120], block_id=note["block_id"],
               target_revision_id=note["revision_id"], start=note["start"], end=note["end"])


class ExportChecks:
    """Cache bounded findings about immutable text. Notes, proposals and file presence stay live."""
    def __init__(self):
        self.entries = OrderedDict()
        self.lock = Lock()

    def report(self, wb, revision_id, format, offset, category):
        if format not in ("markdown", "txt", "epub") or offset < 0 or (category and category not in QUALITY_CATEGORIES):
            raise DomainError("check_options", "导出格式或页码有误")
        revision = wb.revision(revision_id, summary=True)
        sha = revision["document_sha"]
        stat = wb.project.object_path(sha).stat()
        counts, items = Counter(), []
        total = 0

        def report(code, message, number=None, **location):
            nonlocal total
            if code == "resource":
                resource = location.pop("resource_sha")
                if resource and wb.project.object_path(resource).is_file():
                    return
            counts[code] += 1
            if category and category != code:
                return
            if offset <= total < offset + 50:
                items.append({"code": code, "message": message, "number": number, **location})
            total += 1

        with wb.project.connect() as db:
            db.execute("BEGIN")
            generation = db.execute("SELECT value FROM meta WHERE key='term_generation'").fetchone()[0]
            key = (sha, revision["book_id"], format, generation, stat.st_dev, stat.st_ino, stat.st_size,
                   stat.st_mtime_ns, stat.st_ctime_ns)
            with self.lock:
                cached = self.entries.get(key)
                if cached is not None:
                    self.entries.move_to_end(key)
            if cached is None:
                blocks = wb.project.read_json(sha)
                findings, words = [], []
                def collect(bucket, code, message, number=None, **location):
                    if number:
                        location["block_id"] = blocks[number - 1]["id"]
                    if len(bucket) <= 4096:
                        bucket.append((code, message, number, location))
                    report(code, message, number, **location)
                _scan_blocks(blocks, format, lambda *args, **kwargs: collect(findings, *args, **kwargs))
            else:
                for code, message, number, location in cached[0]:
                    report(code, message, number, **location)
            for issue in revision.get("issues", []):
                report("revision_issue", issue.get("message") or issue.get("code") or "修订有待核事项")
            _live_checks(db, revision, report)
            if cached is None:
                terms = db.execute("SELECT * FROM book_terms WHERE book_id=?", (revision["book_id"],))
                for number, start, term in terminology_hits(blocks, terms):
                    collect(words, "term", f'“{term["spelling"]}”的本书推荐写法为“{term["preferred"]}”',
                            number, start=start, end=start + len(term["spelling"]))
                if len(findings) + len(words) <= 4096:
                    with self.lock:
                        self.entries[key] = findings, words
                        self.entries.move_to_end(key)
                        while len(self.entries) > 4:
                            self.entries.popitem(last=False)
            else:
                for code, message, number, location in cached[1]:
                    report(code, message, number, **location)
        return {"revision_id": revision_id, "format": format, "items": items, "counts": dict(counts),
                "total": total, "offset": offset}


def quality_report(wb, revision_id, format, offset=0, category=""):
    return wb.export_checks.report(wb, revision_id, format, offset, category)
