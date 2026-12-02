"""Source lookup, extraction and encoding recovery."""
from __future__ import annotations

import hashlib
import heapq
import re
import shutil
import time
from pathlib import Path

from yuecang.jobs import JobQueue, process_reservation_owner
from yuecang.storage.project import DomainError, Project, canonical, digest, linked, uid

from .rows import unpack
from .source_block_index import SourceBlockIndexes, freeze_source_blocks
from .source_preview import SourcePreview


FINGERPRINT_LIMIT = 512


class SourceLibrary:
    def __init__(self, project: Project):
        self.project = project
        self.indexes = SourceBlockIndexes(project)
        self.preview = SourcePreview(project, self.indexes)

    def source(self, source_id, *, include_dispositions=True):
        row = unpack(self.project.row("sources", source_id))
        row["blocks"] = self.project.read_json(row["blocks_sha"]) if row["blocks_sha"] else []
        for block in row["blocks"]:
            block["source_id"] = source_id
        if include_dispositions:
            with self.project.connect() as db:
                row["dispositions"] = [dict(x) for x in db.execute("SELECT * FROM dispositions WHERE source_id=? ORDER BY block_id,start", (source_id,))]
        return row

    def import_file(self, path, *, name=None, ocr=False, encoding="auto", repair="none", doc_converter="auto",
                    txt_layout="paragraphs", derived_from=None, expected_blocks_sha=None, job=None):
        from yuecang.core.encoding import validate_options, MAX_RECOVERY_BYTES
        from yuecang.formats import OCR_SUFFIXES, extract
        try:
            validate_options(encoding, repair)
        except ValueError as exc:
            raise DomainError("text_options", str(exc)) from exc
        if not isinstance(doc_converter, str) or doc_converter not in {"auto", "libreoffice", "word", "wps"}:
            raise DomainError("doc_converter", "未知 DOC 转换器")
        if type(ocr) is not bool:
            raise DomainError("source_ocr", "OCR 选项必须为布尔值")
        path = Path(path)
        if linked(path) or not path.is_file():
            raise DomainError("input_path", "导入源必须为普通文件")
        name = Path(name or path.name).name
        suffix = Path(name).suffix.lower()
        ocr = ocr and suffix in OCR_SUFFIXES
        doc_converter = doc_converter if suffix == ".doc" else "auto"
        from yuecang.formats.txt_layout import MODES
        if not isinstance(txt_layout, str) or txt_layout not in MODES or (txt_layout != "paragraphs" and suffix != ".txt"):
            raise DomainError("txt_layout", "分段方式仅适用于 TXT")
        if (encoding != "auto" or repair != "none") and suffix not in {".txt", ".md", ".markdown"}:
            raise DomainError("encoding_format", "编码选择和文字修复仅适用于 TXT / Markdown")
        if (repair != "none" or derived_from) and path.stat().st_size > MAX_RECOVERY_BYTES:
            raise DomainError("text_recovery_limit", "文字恢复单次上限为 16 MiB")
        if derived_from:
            parent = self.project.row("sources", derived_from)
            if parent["blocks_sha"] != expected_blocks_sha or self.project.hash_file(path) != parent["asset_sha"] or name != parent["name"]:
                raise DomainError("source_changed", "来源与预览不一致，请重新预览", 409)
        owner = f"{job['id']}:{job['token']}" if job else process_reservation_owner()
        with path.open("rb") as stream:
            asset = self.project.put_stream(stream, "source", owner=owner)
        if derived_from and asset != parent["asset_sha"]:
            raise DomainError("source_changed", "来源与预览不一致，请重新预览", 409)
        parser_key = "formats-v2:" + suffix + ":" + digest([ocr, encoding, repair, doc_converter, derived_from])
        if txt_layout != "paragraphs":
            parser_key += ":" + txt_layout
        with self.project.transaction() as db:
            JobQueue.require_lease(db, job)
            existing = self._find_extraction(db, asset, parser_key)
            if existing and existing["block_count"]:
                return self._record_duplicate(db, existing["id"], name)
        from yuecang.formats.common import resource_budget
        from yuecang.storage.maintenance import register_temporary, forget_temporary
        scratch = self.project.root / "tmp" / ("extract-" + uid())
        reservation = uid()
        registration = None
        self.project.reserve(reservation, self.project.object_path(asset).stat().st_size, owner)
        try:
            scratch.mkdir()
            if job:
                registration = register_temporary(self.project, scratch, job["id"])
            local_input = scratch / name
            # Preserve extension for format detection while keeping the immutable source authoritative.
            shutil.copyfile(self.project.object_path(asset), local_input)
            def reserve_extraction(size):
                with self.project.connect() as db:
                    JobQueue.require_lease(db, job)
                self.project.reserve(reservation, size, owner)
            def cancel_check():
                with self.project.connect() as db:
                    JobQueue.require_lease(db, job)
                return False
            with resource_budget(scratch / "resources", reserve=reserve_extraction,
                                 initial_bytes=local_input.stat().st_size):
                result = extract(local_input, ocr=ocr, resource_dir=scratch / "resources", encoding=encoding, repair=repair,
                                 doc_converter=doc_converter, txt_layout=txt_layout, cancel_check=cancel_check if job else None)
            blocks = result.blocks
            stored_resources = {}
            scratch_root = scratch.resolve()
            for block in blocks:
                if not isinstance(block.get("id"), str) or not isinstance(block.get("text"), str):
                    raise DomainError("extract_contract", "解析器返回非法内容块")
                for resource in block.get("resources", []):
                    path = resource.pop("path", None)
                    if not path:
                        continue
                    if path not in stored_resources:
                        staged = Path(path)
                        if linked(staged) or not staged.resolve().is_relative_to(scratch_root):
                            raise DomainError("resource_path", "解析资源越出任务范围")
                        with staged.open("rb") as stream:
                            stored_resources[path] = self.project.put_stream(stream, "resource", owner=owner)
                    sha = stored_resources[path]
                    if resource.get("sha256") not in (None, sha):
                        raise DomainError("resource_hash", "解析资源与记录的哈希不一致")
                    resource["sha256"] = sha
            if len({b["id"] for b in blocks}) != len(blocks):
                raise DomainError("extract_contract", "内容块标识重复")
            payload, block_index = freeze_source_blocks(blocks)
            blocks_sha = self.project.put_bytes(payload, "extraction", owner=owner)
            del payload
            source_id = uid()
            metadata = dict(result.metadata)
            metadata["title"] = result.title or Path(name).stem
            metadata["extractor"] = result.parser
            if derived_from:
                metadata["derived_from"] = derived_from
                metadata["recovery_options"] = {"encoding": encoding, "repair": repair, "parent_blocks_sha": expected_blocks_sha}
            metadata["suggested_segments"] = self._suggest_segments(blocks, result.title or Path(name).stem)
            tokens = self._tokens(blocks)
            with self.project.transaction() as db:
                JobQueue.require_lease(db, job)
                existing = self._find_extraction(db, asset, parser_key)
                if existing and existing["block_count"]:
                    return self._record_duplicate(db, existing["id"], name)
                if existing:
                    # Keep failed conversions immutable and allow a fresh extraction.
                    parser_key += ":retry:" + uid()
                db.execute("INSERT INTO sources(id,asset_sha,name,status,blocks_sha,block_count,metadata,issues,parser,created) VALUES(?,?,?,?,?,?,?,?,?,?)", (source_id, asset, name, "ready" if blocks else "needs_review", blocks_sha, len(blocks), canonical(metadata), canonical(result.issues), parser_key, time.time()))
                db.execute("INSERT INTO imports VALUES(?,?,?,?)", (uid(), source_id, name, time.time()))
                self.project.ref(db, "source", source_id, asset, "original")
                self.project.ref(db, "source", source_id, blocks_sha, "extraction")
                self.indexes.publish(db, blocks_sha, block_index)
                for sha in set(stored_resources.values()):
                    self.project.ref(db, "source", source_id, sha, "resource")
                db.executemany("INSERT INTO dispositions VALUES(?,?,?,?,?,?,?)",
                               ((uid(), source_id, block["id"], 0, len(block["text"]), "pending", "") for block in blocks))
                db.executemany("INSERT INTO fingerprints VALUES(?,?)", ((source_id, token) for token in tokens))
                self.project.event(db, "source.imported", source_id)
            return {"source_id": source_id, "duplicate": False, "blocks": len(blocks), "issues": result.issues}
        finally:
            # Exact directory generated above, no user data or links traversed.
            try:
                if scratch.exists():
                    shutil.rmtree(scratch)
                if registration:
                    forget_temporary(self.project, registration)
            finally:
                self.project.release_reservation(reservation, owner)

    @staticmethod
    def _find_extraction(db, asset, parser_key):
        retry_prefix = parser_key + ":retry:"
        return db.execute("""SELECT id,block_count FROM sources WHERE asset_sha=?
            AND (parser=? OR substr(parser,1,?)=?) ORDER BY (block_count>0) DESC,created DESC LIMIT 1""",
                          (asset, parser_key, len(retry_prefix), retry_prefix)).fetchone()

    def _record_duplicate(self, db, source_id, name):
        db.execute("INSERT INTO imports VALUES(?,?,?,?)", (uid(), source_id, name, time.time()))
        self.project.event(db, "import.duplicate", source_id)
        return {"source_id": source_id, "duplicate": True}

    def text_preview(self, source_id, *, encoding="auto", repair="none"):
        from yuecang.core.encoding import preview, MAX_RECOVERY_BYTES
        source = self.preview.summary(source_id)
        if Path(source["name"]).suffix.lower() not in {".txt", ".md", ".markdown"}:
            raise DomainError("encoding_format", "编码恢复仅适用于 TXT / Markdown")
        path = self.project.object_path(source["asset_sha"])
        if path.stat().st_size > MAX_RECOVERY_BYTES:
            raise DomainError("text_recovery_limit", "文字恢复单次上限为 16 MiB")
        raw = path.read_bytes()
        if digest(raw) != source["asset_sha"]:
            raise DomainError("corrupt_object", "原件校验失败")
        try:
            result = preview(raw, encoding, repair)
        except ValueError as exc:
            raise DomainError("text_decode", str(exc)) from exc
        if source["metadata"].get("txt_layout") == "lines":
            # The original line endings are layout boundaries, absent from block.text.
            from yuecang.core.encoding import decode, repair_text
            current_text = repair_text(decode(raw, source["metadata"]["encoding"])[0],
                                       source["metadata"]["text_recovery"]["repair"])[0]
        else:
            checksum = hashlib.sha256()
            parts, size = [], 0
            with self.preview.open(source) as (file, index):
                for number in range(len(index) if index is not None else 0):
                    text = index.block(file, number)["text"]
                    checksum.update(text.encode())
                    if size < 8000:
                        part = text[:8000 - size]
                        parts.append(part)
                        size += len(part)
            result.update(original_preview="".join(parts), changed=result["text_sha256"] != checksum.hexdigest())
            return {**result, "source_id": source_id, "expected_blocks_sha": source["blocks_sha"]}
        result["original_preview"] = current_text[:8000]
        result["changed"] = result["text_sha256"] != hashlib.sha256(current_text.encode()).hexdigest()
        return {**result, "source_id": source_id, "expected_blocks_sha": source["blocks_sha"]}

    @staticmethod
    def _tokens(blocks):
        # The catalog uses the lexicographically smallest distinct tokens. A
        # bounded max heap keeps that sample without holding every hash in memory.
        tokens, heap = set(), []
        for block in blocks:
            text = block["text"]
            if len(text) >= 12:
                samples = (text[i:i + 12] for i in range(0, len(text) - 11, max(1, len(text) // 128)))
            elif text.strip():
                samples = (text,)
            else:
                continue
            for sample in samples:
                token = int.from_bytes(hashlib.sha256(sample.encode()).digest()[:12])
                if token in tokens:
                    continue
                if len(heap) < FINGERPRINT_LIMIT:
                    heapq.heappush(heap, -token)
                elif token < -heap[0]:
                    tokens.remove(-heapq.heapreplace(heap, -token))
                else:
                    continue
                tokens.add(token)
        return [f"{token:024x}" for token in sorted(tokens)]

    @staticmethod
    def _suggest_segments(blocks, fallback):
        groups, current = [], {"title": fallback, "block_ids": [], "reason": "文件题名候选，需确认"}
        for block in blocks:
            match = re.match(r"^\s*《([^》]+)》", block["text"])
            if match and (block["type"] == "heading" or len(block["text"]) < 120):
                if current["block_ids"]:
                    groups.append(current)
                current = {"title": match[1], "block_ids": [], "reason": "显式书名边界候选，需确认"}
            current["block_ids"].append(block["id"])
        if current["block_ids"]:
            groups.append(current)
        return groups
