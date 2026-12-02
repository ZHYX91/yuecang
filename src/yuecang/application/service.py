from __future__ import annotations

import copy
import hashlib
import time
from pathlib import Path

from yuecang.jobs import JobQueue
from yuecang.storage.project import Project, DomainError, canonical, digest, uid

from . import catalog
from .rows import unpack
from .source_spans import AUTO_USED, selection_ids, selection_range
from .sources import SourceLibrary


class Workbench:
    def __init__(self, project: Project | str | Path):
        from .editorial_checks import ExportChecks
        from .revision_pages import RevisionPages
        from .source_index import SourceLocationIndex

        self.project = project if isinstance(project, Project) else Project(project)
        self.sources = SourceLibrary(self.project)
        self.export_checks = ExportChecks()
        self.document_pages = RevisionPages(self)
        self.source_locations = SourceLocationIndex()

    def state(self):
        return catalog.state(self.project)

    def list_page(self, table, **filters):
        return catalog.list_page(self.project, table, **filters)

    def source(self, source_id):
        return self.sources.source(source_id)

    def import_file(self, path, *, name=None, ocr=False, encoding="auto", repair="none", doc_converter="auto",
                    txt_layout="paragraphs", derived_from=None, expected_blocks_sha=None, job=None):
        return self.sources.import_file(path, name=name, ocr=ocr, encoding=encoding, repair=repair,
                                        doc_converter=doc_converter, txt_layout=txt_layout, derived_from=derived_from,
                                        expected_blocks_sha=expected_blocks_sha, job=job)

    def text_preview(self, source_id, *, encoding="auto", repair="none"):
        return self.sources.text_preview(source_id, encoding=encoding, repair=repair)

    def revision(self, revision_id, *, summary=False):
        row = unpack(self.project.row("revisions", revision_id))
        if not summary:
            row["blocks"] = self.project.read_json(row["document_sha"])
        with self.project.connect() as db:
            branch = db.execute("SELECT id FROM branches WHERE head_revision_id=?", (revision_id,)).fetchone()
            row["branch_id"] = branch[0] if branch else None
            if not summary:
                row["changes"] = [unpack(r) for r in db.execute("SELECT * FROM operations WHERE output_revision=?", (revision_id,))]
        return row

    @staticmethod
    def _job_guard(db, job):
        JobQueue.require_lease(db, job)

    def _insert_book(self, db, title, author, language, edition):
        if not isinstance(title, str) or not title.strip():
            raise DomainError("book_title", "请填写图书名称")
        if not all(isinstance(field, str) for field in (author, language, edition)):
            raise DomainError("book_metadata", "作者、语言和版本必须为文字")
        try:
            for field in (title, author, language, edition):
                field.encode("utf-8")
        except UnicodeError as exc:
            raise DomainError("book_metadata", "图书信息包含无效字符") from exc
        book_id, edition_id = uid(), uid()
        db.execute("INSERT INTO books(id,title,author,language,created) VALUES(?,?,?,?,?)",
                   (book_id, title.strip(), author, language, time.time()))
        db.execute("INSERT INTO editions(id,book_id,label,language) VALUES(?,?,?,?)",
                   (edition_id, book_id, edition or "未确定版本", language))
        self.project.event(db, "book.created", book_id)
        return book_id, edition_id

    def create_book(self, title, author="", language="zh", edition="未确定版本"):
        with self.project.transaction() as db:
            book_id, edition_id = self._insert_book(db, title, author, language, edition)
        return {"book": self.project.row("books", book_id), "edition": self.project.row("editions", edition_id), "id": book_id, "edition_id": edition_id}

    def create_original(self, *, book_id=None, edition_id=None, title=None, author="", language="zh"):
        if book_id is None and edition_id is not None:
            raise DomainError("edition", "指定版本时须选择所属图书")
        if book_id is not None:
            edition_id = self._edition(book_id, edition_id)["id"]
        # Persist the content object first; a failure in the following transaction
        # cannot leave a half-created book, edition, branch or revision.
        sha = self.project.put_json([], "revision")
        with self.project.transaction() as db:
            if book_id is None:
                book_id, edition_id = self._insert_book(db, title, author, language, "原创稿")
            book = self.project.row("books", book_id, db)
            edition = self.project.row("editions", edition_id, db)
            metadata = {"title": book["title"], "author": book["author"], "language": edition["language"],
                        "edition": edition["label"], "translator": edition["translator"],
                        "writing_mode": "original", "source_ids": []}
            revision_id, branch_id = self._start_manuscript(db, book_id, edition_id, sha, [], metadata, [],
                                                            {"type": "create_original"}, "原创稿")
        return {"book_id": book_id, "edition_id": edition_id, "revision_id": revision_id, "branch_id": branch_id}

    def create_edition(self, book_id, label, language="zh", translator=""):
        self.project.row("books", book_id)
        if not isinstance(label, str) or not label.strip():
            raise DomainError("edition_label", "版本名称不能为空")
        if not isinstance(language, str) or not isinstance(translator, str):
            raise DomainError("edition_metadata", "版本语言和译者必须为文字")
        try:
            for field in (label, language, translator):
                field.encode("utf-8")
        except UnicodeError as exc:
            raise DomainError("edition_metadata", "版本信息包含无效字符") from exc
        edition_id = uid()
        with self.project.transaction() as db:
            db.execute("INSERT INTO editions(id,book_id,label,language,translator) VALUES(?,?,?,?,?)", (edition_id, book_id, label, language, translator))
            self.project.event(db, "edition.created", edition_id, {"book_id": book_id})
        return self.project.row("editions", edition_id)

    def _edition(self, book_id, edition_id=None):
        if not isinstance(book_id, str) or edition_id is not None and not isinstance(edition_id, str):
            raise DomainError("edition", "图书及版本标识必须为文字")
        if edition_id:
            ed = self.project.row("editions", edition_id)
        else:
            with self.project.connect() as db:
                row = db.execute("SELECT * FROM editions WHERE book_id=? ORDER BY rowid LIMIT 1", (book_id,)).fetchone()
                if not row:
                    raise DomainError("edition", "图书尚无版本")
                ed = dict(row)
        if ed["book_id"] != book_id:
            raise DomainError("edition", "版本不属于目标图书")
        return ed

    def _selections(self, selections):
        if not isinstance(selections, list) or not selections:
            raise DomainError("selection", "请至少选择一个来源片段")
        sources, blocks_by_source, normalized = {}, {}, []
        for item in selections:
            sid, block_id = selection_ids(item)
            if sid not in sources:
                sources[sid] = self.sources.source(sid, include_dispositions=False)
                blocks_by_source[sid] = {b["id"]: b for b in sources[sid]["blocks"]}
            block = blocks_by_source[sid].get(block_id)
            start, end = selection_range(item, block)
            normalized.append({"source_id": sid, "block_id": block["id"], "start": start, "end": end, "block": block, "source": sources[sid]})
        return normalized

    def _assign(self, db, book_id, edition_id, selections):
        for s in selections:
            inserted = db.execute("INSERT OR IGNORE INTO assignments VALUES(?,?,?,?,?,?,?,?)", (uid(), s["source_id"], s["block_id"], s["start"], s["end"], book_id, edition_id, time.time()))
            if inserted.rowcount:
                self._dispose(db, s["source_id"], s["block_id"], s["start"], s["end"], "used", AUTO_USED)

    def assign(self, book_id, edition_id=None, spans=None):
        edition = self._edition(book_id, edition_id)
        normalized = self._selections(spans)
        with self.project.transaction() as db:
            self._assign(db, book_id, edition["id"], normalized)
            self.project.event(db, "source.assigned", book_id)
        return {"assigned": len(normalized)}

    @staticmethod
    def _dispose(db, source_id, block_id, start, end, kind, reason):
        rows = db.execute("SELECT * FROM dispositions WHERE source_id=? AND block_id=? ORDER BY start", (source_id, block_id)).fetchall()
        if not rows:
            raise DomainError("disposition", "来源处置范围不存在")
        if start < rows[0]["start"] or end > rows[-1]["end"]:
            raise DomainError("disposition", "处置范围越界")
        for row in rows:
            left, right = row["start"], row["end"]
            overlaps = left < end and right > start or left == right == start == end
            if not overlaps or (row["kind"], row["reason"]) == (kind, reason):
                continue
            overlap_start, overlap_end = max(left, start), min(right, end)
            db.execute("UPDATE dispositions SET start=?,end=?,kind=?,reason=? WHERE id=?",
                       (overlap_start, overlap_end, kind, reason, row["id"]))
            for a, b in ((left, overlap_start), (overlap_end, right)):
                if a < b:
                    db.execute("INSERT INTO dispositions VALUES(?,?,?,?,?,?,?)",
                               (uid(), source_id, block_id, a, b, row["kind"], row["reason"]))

    def dispose(self, source_id, block_id, start, end, kind, reason=""):
        if not isinstance(kind, str) or kind not in {"used", "attachment", "duplicate", "ignored", "pending"}:
            raise DomainError("disposition", "未知处置类型")
        if not isinstance(reason, str):
            raise DomainError("disposition", "处置说明必须为文字")
        try:
            reason.encode("utf-8")
        except UnicodeError as exc:
            raise DomainError("disposition", "处置说明包含无效字符") from exc
        selection, = self._selections([{"source_id": source_id, "block_id": block_id, "start": start, "end": end}])
        with self.project.transaction() as db:
            self._dispose(db, source_id, block_id, selection["start"], selection["end"], kind, reason)
            self.project.event(db, "source.disposed", source_id)
        return {"ok": True}

    @staticmethod
    def _edition_conflict(db, span, edition_id, composite):
        other = db.execute("SELECT DISTINCT edition_id FROM assignments WHERE source_id=? AND block_id=? "
                           "AND ((start<? AND end>?) OR (start=end AND start=? AND ?=?)) AND edition_id<>? ORDER BY edition_id",
                           (span["source_id"], span["block_id"], span["end"], span["start"],
                            span["start"], span["start"], span["end"], edition_id)).fetchall()
        if not other:
            return None
        return {"code": "edition_conflict", "severity": "warning" if composite else "blocking",
                "message": "已明确选择综合整理版；保留其他版本归属和原始出处" if composite else "所选片段已关联其他版本，请明确是否制作综合整理版",
                "source_id": span["source_id"], "other_edition_ids": [r["edition_id"] for r in other]}

    def assemble(self, book_id, selections, edition_id=None, title=None, job=None, allow_composite=False,
                 *, precondition=None, record_extra=None, assign_selected=True, commit_hook=None, selection_editions=None):
        from .source_spans import copy_source_block

        if type(allow_composite) is not bool:
            raise DomainError("assembly_policy", "综合整理版选项必须为布尔值")
        if title is not None:
            if not isinstance(title, str):
                raise DomainError("assembly_title", "整理稿标题必须为文字")
            try:
                title.encode("utf-8")
            except UnicodeError as exc:
                raise DomainError("assembly_title", "整理稿标题包含无效字符") from exc
        book = self.project.row("books", book_id)
        edition = self._edition(book_id, edition_id)
        selected = self._selections(selections)
        if selection_editions is not None and (not allow_composite or assign_selected or precondition is None
                                              or len(selection_editions) != len(selected)):
            raise DomainError("assembly_provenance", "选稿来源版本与组稿方案不一致")
        frozen_editions = {}
        plan_editions = (record_extra or {}).get("source_editions", {})
        blocks, issues, seen = [], [], set()
        for i, s in enumerate(selected):
            key = (s["source_id"], s["block_id"], s["start"], s["end"])
            if key in seen:
                raise DomainError("duplicate_selection", "同一来源范围被重复选入，请去除重复")
            seen.add(key)
            block = copy_source_block(s)
            if selection_editions is not None:
                ranges = selection_editions[i]
                if not ranges or any(r["edition_id"] not in plan_editions or not s["start"] <= r["start"] <= r["end"] <= s["end"] for r in ranges):
                    raise DomainError("assembly_provenance", "选稿来源版本与组稿方案不一致")
                # These coordinates describe the source at assembly time. They
                # remain useful even after later edits change the output block.
                block["source_edition_ranges"] = [{"source_id": s["source_id"], "block_id": s["block_id"],
                                                   "start": r["start"], "end": r["end"], "edition_id": r["edition_id"]}
                                                  for r in ranges]
                for r in ranges:
                    edition_id_at_assembly = r["edition_id"]
                    frozen_editions[edition_id_at_assembly] = plan_editions[edition_id_at_assembly]
            blocks.append(block)
            for issue in s["source"]["issues"]:
                marked = copy.deepcopy(issue)
                marked.setdefault("severity", "warning")
                marked["source_id"] = s["source_id"]
                if marked not in issues:
                    issues.append(marked)
        metadata = {"title": title or book["title"], "author": book["author"], "language": edition["language"], "edition": edition["label"], "translator": edition["translator"], "source_ids": sorted({s["source_id"] for s in selected}), "completeness": "known_sources_only", "assembly_policy": "composite-confirmed" if allow_composite else "single-edition"}
        if frozen_editions:
            metadata["source_editions"] = frozen_editions
        sha = self.project.put_json(blocks, "revision")
        with self.project.transaction() as db:
            self._job_guard(db, job)
            if precondition:
                precondition(db)
            for selected_span in selected:
                issue = self._edition_conflict(db, selected_span, edition["id"], allow_composite)
                if issue:
                    issues.append(issue)
            if assign_selected:
                self._assign(db, book_id, edition["id"], selected)
            operation = {"type": "assemble", "selections": [{k: s[k] for k in ("source_id", "block_id", "start", "end")} for s in selected]}
            if record_extra is not None:
                operation["guided_plan"] = record_extra
            rev_id, branch_id = self._start_manuscript(db, book_id, edition["id"], sha, blocks, metadata,
                                                       issues, operation, "整理稿")
            if commit_hook:
                commit_hook(db, {"revision_id": rev_id, "branch_id": branch_id})
        return {"revision_id": rev_id, "branch_id": branch_id, "revision": self.revision(rev_id), "branch": self.project.row("branches", branch_id)}

    def _start_manuscript(self, db, book_id, edition_id, sha, blocks, metadata, issues, operation, name):
        revision_id, branch_id = uid(), uid()
        db.execute("INSERT INTO revisions VALUES(?,?,?,?,?,?,?,?,?)", (revision_id, book_id, edition_id, None,
                   sha, canonical(metadata), "draft", canonical(issues), time.time()))
        db.execute("INSERT INTO branches VALUES(?,?,?,?,?)",
                   (branch_id, book_id, name + " " + time.strftime("%m-%d %H:%M"), revision_id, 0))
        self._revision_refs(db, revision_id, sha, blocks)
        db.execute("INSERT INTO operations VALUES(?,?,?,?,?,?,?)",
                   (uid(), None, revision_id, "user", None, canonical(operation), time.time()))
        self.project.event(db, "revision.created", revision_id)
        return revision_id, branch_id

    def _revision_refs(self, db, revision_id, sha, blocks):
        self.project.ref(db, "revision", revision_id, sha, "document")
        for block in blocks:
            for resource in block.get("resources", []):
                if resource.get("sha256"):
                    self.project.ref(db, "revision", revision_id, resource["sha256"], "resource")

    def edit(self, branch_id, expected_revision_id, operations, *, actor="user", request_id=None, proposal_id=None, compact=False, auto_polish=None):
        branch = self.project.row("branches", branch_id)
        if branch["head_revision_id"] != expected_revision_id:
            raise DomainError("revision_conflict", "整理稿已变化，请刷新后比较再提交", 409)
        revision = self.revision(expected_revision_id)
        if not isinstance(operations, list) or not operations:
            raise DomainError("operations", "没有待保存的修改")
        blocks, checked = copy.deepcopy(revision["blocks"]), []
        by_id = {block["id"]: block for block in blocks}
        allows_evidence = bool(proposal_id and request_id) or actor == "merge-approved"
        # Each operation is anchored to this revision, so a block may be edited only once per transaction.
        touched = set()
        for op in operations:
            if not isinstance(op, dict):
                raise DomainError("edit_operation", "每项正文修改必须包含内容块和替换文字")
            if not allows_evidence and ("evidence" in op or "manuscript_basis" in op):
                raise DomainError("edit_evidence", "正文编辑不能自行指定出处；可通过原文插入或校订保留依据")
            evidence = op.get("evidence", [])
            block_id = op.get("block_id")
            block = by_id.get(block_id) if isinstance(block_id, str) else None
            if block is None or block_id in touched:
                raise DomainError("edit_block", "内容块不存在或一次提交中重复编辑同一块")
            touched.add(block_id)
            start, end, text = op.get("start", 0), op.get("end", len(block["text"])), op.get("text", op.get("new_text"))
            if any(type(x) is not int for x in (start, end)) or not isinstance(text, str) or not 0 <= start <= end <= len(block["text"]):
                raise DomainError("edit_span", "编辑范围或替换内容非法")
            try:
                text.encode("utf-8")
            except UnicodeError as exc:
                raise DomainError("edit_span", "替换文字包含无效字符") from exc
            old_text = block["text"][start:end]
            old_sha = hashlib.sha256(old_text.encode()).hexdigest()
            if op.get("expected_sha256") and old_sha != op["expected_sha256"]:
                raise DomainError("revision_conflict", "修改前的文字与建议不一致", 409)
            if "old_text" in op and op["old_text"] != old_text:
                raise DomainError("revision_conflict", "原文已变化", 409)
            before = block["text"]
            block["text"] = before[:start] + text + before[end:]
            if block["type"] in {"table", "formula", "figure", "unknown"} or block.get("resources"):
                block.setdefault("attributes", {})["structure_stale"] = True
                for resource in block.get("resources", []):
                    resource["role"] = "pre_edit_source"
            prev_id = block["id"]
            block["id"] = uid()
            provenance = []
            for a, b, c, d in ((0, start, 0, start), (start + len(text), len(block["text"]), end, len(before))):
                if b > a:
                    provenance.append({"kind": "copy", "output_start": a, "output_end": b, "revision_id": expected_revision_id, "block_id": prev_id, "start": c, "end": d})
            operation_id = uid()
            basis = {"manuscript_basis": op["manuscript_basis"]} if proposal_id and op.get("manuscript_basis") else {}
            if text:
                provenance.append({"kind": "edit", "output_start": start, "output_end": start + len(text), "operation_id": operation_id, "actor": actor, "evidence": evidence, **basis})
            block["provenance"] = sorted(provenance, key=lambda p: p["output_start"])
            block.pop("source_span", None)
            checked.append({"id": operation_id, "type": "delete" if not text else "replace", "input_block": prev_id, "output_block": block["id"], "start": start, "end": end, "old_text": old_text, "text": text, "expected_sha256": old_sha, "evidence": evidence, "proposal_id": proposal_id, **basis})
        return self._commit_edits(branch, revision, blocks, checked, actor, request_id, proposal_id, compact=compact, auto_polish=auto_polish)

    def edit_structure(self, branch_id, expected_revision_id, operation, *, actor="user", request_id=None,
                       proposal_id=None, evidence=None, compact=False, auto_polish=None):
        from .structure import apply_structure
        return apply_structure(self, branch_id, expected_revision_id, operation, actor=actor,
                               request_id=request_id, proposal_id=proposal_id, evidence=evidence, compact=compact, auto_polish=auto_polish)

    def _commit_edits(self, branch, revision, blocks, checked, actor, request_id, proposal_id, *, precondition=None,
                      compact=False, auto_polish=None, metadata=None):
        branch_id, expected_revision_id = branch["id"], revision["id"]
        new_id = uid()
        if blocks is None:
            blocks, sha = revision["blocks"], revision["document_sha"]
        else:
            sha = self.project.put_json(blocks, "revision")
        snapshot_metadata = revision["metadata"] if metadata is None else metadata
        with self.project.transaction() as db:
            current = self.project.row("branches", branch_id, db)
            if current["head_revision_id"] != expected_revision_id or current["version"] != branch["version"]:
                raise DomainError("revision_conflict", "整理稿已变化，修改未应用", 409)
            if precondition:
                precondition(db)
            if proposal_id:
                proposal = self.project.row("proposals", proposal_id, db)
                if proposal["branch_id"] != branch_id or proposal["request_id"] != request_id:
                    raise DomainError("revision_conflict", "校订提案不属于此审阅或分支", 409)
                if proposal["state"] != "pending":
                    raise DomainError("proposal_state", "提案已经处理", 409)
            db.execute("INSERT INTO revisions VALUES(?,?,?,?,?,?,?,?,?)", (new_id, revision["book_id"], revision["edition_id"], expected_revision_id, sha, canonical(snapshot_metadata), "draft", canonical(revision["issues"]), time.time()))
            db.execute("UPDATE branches SET head_revision_id=?,version=version+1 WHERE id=? AND version=?", (new_id, branch_id, branch["version"]))
            for operation in checked:
                db.execute("INSERT INTO operations VALUES(?,?,?,?,?,?,?)", (operation["id"], expected_revision_id, new_id, actor, request_id, canonical(operation), time.time()))
            self._revision_refs(db, new_id, sha, blocks)
            if proposal_id:
                db.execute("UPDATE proposals SET state='accepted' WHERE id=?", (proposal_id,))
            event = "revision.edited" if metadata is None else "revision.metadata_edited"
            self.project.event(db, event, new_id)
            result = {"revision_id": new_id, "branch_id": branch_id}
            if auto_polish is not None and actor == "user" and not request_id and not proposal_id:
                from .writing_polish import queue_saved
                result["auto_polish"] = queue_saved(self.project, db, branch_id, new_id, blocks, checked, auto_polish)
        if not compact:
            result["revision"] = self.revision(new_id)
        return result

    def select_revision(self, branch_id, expected_revision_id, revision_id):
        from .history import select_revision
        return select_revision(self, branch_id, expected_revision_id, revision_id)

    def finalize(self, revision_id):
        revision = self.revision(revision_id)
        self.validate_revision(revision)
        with self.project.transaction() as db:
            pending = db.execute("""WITH RECURSIVE ancestors(id,parent_id) AS (
                SELECT id,parent_id FROM revisions WHERE id=?
                UNION ALL SELECT r.id,r.parent_id FROM revisions r JOIN ancestors a ON r.id=a.parent_id
                ) SELECT count(*) FROM proposals p JOIN branches b ON b.id=p.branch_id
                WHERE p.state='pending' AND p.risk='high' AND p.revision_id IN (SELECT id FROM ancestors)
                AND (p.revision_id=? OR b.head_revision_id=?)""", (revision_id, revision_id, revision_id)).fetchone()[0]
            if pending or any(i.get("severity") == "blocking" for i in revision["issues"]):
                raise DomainError("unresolved", "仍有高风险提案或版本冲突未处理")
            db.execute("UPDATE revisions SET status='final' WHERE id=?", (revision_id,))
            db.execute("UPDATE books SET default_revision_id=?,version=version+1 WHERE id=?", (revision_id, revision["book_id"]))
            self.project.event(db, "revision.finalized", revision_id)
        return {"revision_id": revision_id, "status": "final"}

    def validate_revision(self, revision):
        from .validation import validate_revision
        validate_revision(self.project, revision)

    def analyze(self, source_id=None, book_id=None, job=None):
        if source_id is not None and book_id is not None:
            raise DomainError("analysis_scope", "请明确选择单个来源或图书")
        with self.project.connect() as db:
            self._job_guard(db, job)
            if source_id is not None:
                source_ids = [source_id]
            elif book_id is not None:
                self.project.row("books", book_id, db)
                source_ids = [row[0] for row in db.execute("""SELECT DISTINCT s.id FROM sources s
                    JOIN assignments a ON a.source_id=s.id WHERE a.book_id=? ORDER BY s.created DESC,s.id LIMIT 101""", (book_id,))]
            else:
                source_ids = [row[0] for row in db.execute("SELECT id FROM sources ORDER BY created DESC,id LIMIT 101")]
        suggestions = []
        if len(source_ids) > 100:
            suggestions.append({"kind": "search_incomplete", "book_id": book_id, "message": "来源超过本次预算，仅分析最近导入的 100 项"})
        for sid in source_ids[:100]:
            source = self.sources.source(sid, include_dispositions=False)
            with self.project.connect() as db:
                rows = db.execute("SELECT f.source_id,count(*) AS overlap FROM fingerprints f JOIN fingerprints mine ON mine.token=f.token WHERE mine.source_id=? AND f.source_id<>? GROUP BY f.source_id ORDER BY overlap DESC LIMIT 51", (sid, sid)).fetchall()
            if len(rows) > 50:
                suggestions.append({"kind": "search_incomplete", "source_id": sid, "message": "候选超过本次预算，结果未覆盖全部来源"})
            left = "\n".join(b["text"] for b in source["blocks"]) if rows else ""
            candidates = []
            for row in rows[:50]:
                other = self.sources.source(row["source_id"], include_dispositions=False)
                right = "\n".join(b["text"] for b in other["blocks"])
                kind = "exact_text" if left == right else "related_content"
                evidence = {"overlap": row["overlap"], "left_title": source["metadata"].get("title"), "right_title": other["metadata"].get("title"), "message": "内容相似仅是候选，须确认图书与版本；不会自动合并"}
                candidates.append({"id": digest([sid, row["source_id"], kind])[:32], "source_id": sid,
                                   "other_source_id": row["source_id"], "kind": kind, "evidence": evidence})
            if candidates:
                with self.project.transaction() as db:
                    self._job_guard(db, job)
                    inserted = db.executemany("INSERT OR IGNORE INTO candidates VALUES(?,?,?,?,?,?,?)", (
                        (item["id"], sid, item["other_source_id"], item["kind"], canonical(item["evidence"]), "pending", time.time())
                        for item in candidates
                    ))
                    if inserted.rowcount:
                        self.project.event(db, "source.analyzed", sid)
            suggestions.extend(candidates)
            suggestions.extend({"kind": "boundary", "source_id": sid, **s} for s in source["metadata"].get("suggested_segments", []))
        return {"suggestions": suggestions, "automatic_merge": False}

    def compare(self, left_source_id, right_source_id):
        from yuecang.core.text_diff import compare_texts
        left = self.sources.source(left_source_id, include_dispositions=False)
        right = self.sources.source(right_source_id, include_dispositions=False)
        a = "\n".join(b["text"] for b in left["blocks"])
        b = "\n".join(b["text"] for b in right["blocks"])
        return compare_texts(a, b)

    def export(self, revision_id, format="markdown", allow_draft=False, job=None):
        from .delivery import deliver_export
        return deliver_export(self, revision_id, format, allow_draft, job)
