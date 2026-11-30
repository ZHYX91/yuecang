"""Book terminology, branch-bound reading notes and read-only export checks."""
import json
import time
from collections import Counter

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


def editorial_records(wb, revision_id, branch_id):
    revision = wb.revision(revision_id, summary=True)
    with wb.project.connect() as db:
        if wb.project.row("branches", branch_id, db)["book_id"] != revision["book_id"]:
            raise DomainError("wrong_book", "分支与修订不属于同一本图书")
        terms = db.execute("SELECT * FROM book_terms WHERE book_id=? ORDER BY spelling", (revision["book_id"],))
        return {"notes": reading_notes(db, revision_id, branch_id), "terms": [dict(r) for r in terms]}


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


def terminology_hits(blocks, terms):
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
            if hit["preferred"]:
                yield (number, pos, hit)
            pos += len(hit["spelling"])


def quality_report(wb, revision_id, format, offset=0):
    if format not in ("markdown", "txt", "epub") or offset < 0:
        raise DomainError("check_options", "导出格式或页码有误")
    revision = wb.revision(revision_id)
    counts, items = Counter(), []
    total = 0

    def report(code, message, number=None, **location):
        nonlocal total
        counts[code] += 1
        if offset <= total < offset + 50:
            items.append({"code": code, "message": message, "number": number, **location})
        total += 1

    blocks = revision["blocks"]
    if not blocks:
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
                report("duplicate", f"正文与第 {seen[text]} 块相同，请核对是否有意重复", number)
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
            if not sha or not wb.project.object_path(sha).is_file():
                report("resource", "找不到此块关联的资源文件", number)
    while headings:
        close_heading()
    for issue in revision.get("issues", []):
        report("revision_issue", issue.get("message") or issue.get("code") or "修订有待核事项")
    with wb.project.connect() as db:
        pending = db.execute(LINEAGE + """SELECT count(*) FROM proposals p JOIN branches b ON b.id=p.branch_id
            WHERE p.risk='high' AND p.state='pending' AND p.revision_id IN (SELECT id FROM lineage)
            AND (p.revision_id=? OR b.head_revision_id=?)""", (revision_id, revision_id, revision_id)).fetchone()[0]
        if pending:
            report("pending", f"有 {pending} 条高风险 AI 提案待处理")
        notes = db.execute(LINEAGE + """, branch_history(branch_id,id) AS (
            SELECT id,head_revision_id FROM branches WHERE book_id=?
            UNION ALL SELECT h.branch_id,r.parent_id FROM branch_history h JOIN revisions r
            ON r.id=h.id WHERE r.parent_id IS NOT NULL)
            SELECT n.body FROM reading_notes n JOIN lineage l ON l.id=n.revision_id
            WHERE n.state='open' AND (n.revision_id=? OR n.branch_id IN
            (SELECT branch_id FROM branch_history WHERE id=?)) ORDER BY n.created,n.id""",
            (revision_id, revision["book_id"], revision_id, revision_id))
        for note in notes:
            report("note", "未解决批注：" + note["body"][:120])
        terms = db.execute("SELECT * FROM book_terms WHERE book_id=?", (revision["book_id"],))
        for number, start, term in terminology_hits(blocks, terms):
            report("term", f'“{term["spelling"]}”的本书推荐写法为“{term["preferred"]}”', number, start=start)
    return {"revision_id": revision_id, "format": format, "items": items, "counts": dict(counts),
            "total": total, "offset": offset}
