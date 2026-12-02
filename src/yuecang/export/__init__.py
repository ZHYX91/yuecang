"""Deterministic revision export with explicit downgrade reports and manifests."""
from __future__ import annotations

import hashlib
import html
import json
import mimetypes
import os
import re
import shutil
import zipfile
from itertools import batched, chain
from pathlib import Path
from xml.parsers import expat

from ..core.hashing import iter_canonical_json, sha256_json
from ..storage.project import linked

__all__ = ["export_revision", "ExportError", "verify_export"]


class ExportError(ValueError):
    pass


def safe_filename(title: str, identity: str, extension: str = ".md") -> str:
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(title)).strip(" .") or "untitled"
    if value.upper().split(".")[0] in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        value = "_" + value
    identity = re.sub(r"[^a-zA-Z0-9_-]", "_", str(identity))[:64]
    suffix = "__" + identity + extension
    budget = 240 - len(suffix.encode("utf-8"))
    if budget < 0:
        raise ExportError("filename_suffix_too_long")
    value = value.encode("utf-8")[:budget].decode("utf-8", errors="ignore")
    return value + suffix


def _write_text(stream, parts, *, separator=""):
    prefix = ""
    for batch in batched(parts, 64):
        stream.write((prefix + separator.join(batch)).encode("utf-8"))
        prefix = separator


def _write(path: Path, parts, *, separator="") -> None:
    with path.open("xb") as stream:
        _write_text(stream, parts, separator=separator)
        stream.flush()
        os.fsync(stream.fileno())


def _write_json(path: Path, value) -> None:
    _write(path, chain(iter_canonical_json(value), ("\n",)))


def _file_info(root: Path, path: Path) -> dict:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        for part in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(part)
            size += len(part)
    return {"path": path.relative_to(root).as_posix(), "sha256": digest.hexdigest(), "bytes": size}


def _resource_key(resource: dict) -> tuple[str, str]:
    source = Path(resource.get("path", ""))
    suffix = Path(resource.get("name", source.name)).suffix.lower()[:12]
    if not suffix or not suffix[1:].isalnum():
        suffix = mimetypes.guess_extension(resource.get("mime", "")) or ".bin"
    return str(source), suffix


def _resources(blocks: list[dict], root: Path) -> tuple[dict[tuple[str, str], str], list[dict]]:
    mapped, verified, rows = {}, {}, {}
    pending = root / "resources" / ".incoming"
    for block in blocks:
        for item in block.get("resources", []):
            key, suffix = _resource_key(item)
            previous = verified.get(key)
            if previous is None:
                source = Path(key)
                if not item.get("path") or linked(source) or not source.is_file():
                    raise ExportError("resource_missing_or_unsafe")
                digest = _copy_resource(source, pending)
            else:
                digest, _ = previous
            if item.get("sha256") and item["sha256"] != digest:
                raise ExportError("resource_hash_mismatch")
            relative = f"resources/{digest}{suffix}"
            target = root / relative
            if relative not in rows:
                if previous is None:
                    pending.replace(target)
                else:
                    with previous[1].open("rb") as incoming, target.open("xb") as outgoing:
                        shutil.copyfileobj(incoming, outgoing, 1024 * 1024)
                rows[relative] = {"path": relative, "mime": item.get("mime", "application/octet-stream"),
                                  "name": item.get("name", Path(key).name)}
            elif previous is None:
                pending.unlink()
            if previous is None:
                verified[key] = (digest, target)
            mapped[key, suffix] = relative
    return mapped, list(rows.values())


def _copy_resource(source: Path, destination: Path) -> str:
    digest = hashlib.sha256()
    with source.open("rb") as incoming, destination.open("xb") as outgoing:
        for chunk in iter(lambda: incoming.read(1024 * 1024), b""):
            digest.update(chunk)
            outgoing.write(chunk)
    return digest.hexdigest()


def _resource_links(block: dict, mapped: dict[tuple[str, str], str], *, markdown: bool) -> list[str]:
    links = []
    for resource in block.get("resources", []):
        target = mapped[_resource_key(resource)]
        label = resource.get("alt") or resource.get("name") or "资源"
        if resource.get("role") == "pre_edit_source":
            label = "编辑前来源资源：" + str(label)
        label = str(label).replace("[", "\\[").replace("]", "\\]")
        if markdown:
            prefix = "!" if resource.get("mime", "").startswith("image/") and resource.get("mime") != "image/svg+xml" and resource.get("role") != "pre_edit_source" else ""
            links.append(f"{prefix}[{label}]({target})")
        else:
            links.append(f"[资源: {label} → {target}]")
    return links


def _markdown(revision: dict, mapped: dict[tuple[str, str], str], issues: list[dict]):
    metadata = {**revision.get("metadata", {}), "revision_id": str(revision["id"])}
    yield "---"
    for key, value in sorted(metadata.items()):
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            yield f"{key}: {json.dumps(value, ensure_ascii=False, allow_nan=False)}"
    yield "---"
    yield ""
    for block in revision["blocks"]:
        text = block.get("text", "")
        attrs = block.get("attributes") or {}
        kind = block.get("type", "paragraph")
        if attrs.get("raw_markdown"):
            for resource in block.get("resources", []):
                original = resource.get("original_reference")
                if original:
                    target = mapped[_resource_key(resource)]
                    text = text.replace("](" + original + ")", "](" + target + ")")
            yield text
        elif kind == "heading":
            yield "#" * min(6, max(1, int(block.get("level") or 1))) + " " + text
        elif kind == "code":
            fence = "`" * max(3, max((len(x) for x in re.findall(r"`+", text)), default=0) + 1)
            yield fence
            yield text
            yield fence
        elif kind == "table" and attrs.get("rows") and not attrs.get("structure_stale"):
            rows = attrs["rows"]
            width = max(len(row) for row in rows)
            for index, row in enumerate(rows):
                cells = (str(cell).replace("|", "\\|").replace("\n", "<br>") for cell in row)
                yield "| " + " | ".join(chain(cells, [""] * (width - len(row)))) + " |"
                if index == 0:
                    yield "| " + " | ".join(["---"] * width) + " |"
            issues.append({"code": "table_markdown_downgrade", "block_id": block["id"], "message": "表格转为矩形 Markdown；复杂单元格结构保留在修订中"})
        else:
            yield text
            if kind in {"formula", "unknown", "footnote"}:
                issues.append({"code": "structured_block_downgrade", "block_id": block["id"], "message": "结构块以文本和原始资源导出"})
        if not attrs.get("raw_markdown"):
            yield from _resource_links(block, mapped, markdown=True)
        if attrs.get("structure_stale"):
            issues.append({"code": "edited_structure_downgrade", "block_id": block["id"], "message": "结构块已编辑，导出采用当前文本；原结构和资源仅供来源核对"})
        yield ""


def _txt(revision: dict, mapped: dict[tuple[str, str], str], issues: list[dict]):
    for block in revision["blocks"]:
        yield str(block.get("text", ""))
        yield from _resource_links(block, mapped, markdown=False)
        if block.get("type") not in {"paragraph", "heading", "code"} or block.get("resources") or (block.get("attributes") or {}).get("raw_markdown"):
            issues.append({"code": "txt_structure_downgrade", "block_id": block["id"], "message": "TXT 不保留结构或版式；资源随导出目录保留"})


def _xhtml(revision: dict, mapped: dict[tuple[str, str], str], issues: list[dict], headings: list[tuple[str, str]]):
    title = html.escape(str(revision.get("metadata", {}).get("title", "整理稿")))
    yield f'<?xml version="1.0" encoding="UTF-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>{title}</title></head><body>'
    for index, block in enumerate(revision["blocks"]):
        anchor = f"block-{index}"
        text = html.escape(str(block.get("text", "")))
        kind, attrs = block.get("type"), block.get("attributes") or {}
        if kind == "heading" and not attrs.get("raw_markdown"):
            level = min(6, max(1, int(block.get("level") or 1)))
            yield f'<h{level} id="{anchor}">{text}</h{level}>'
            headings.append((anchor, str(block.get("text", ""))))
        elif kind == "table" and attrs.get("rows") and not attrs.get("structure_stale"):
            yield f'<table id="{anchor}">'
            for row in attrs["rows"]:
                yield "<tr>" + "".join("<td>" + html.escape(str(cell)) + "</td>" for cell in row) + "</tr>"
            yield "</table>"
            issues.append({"code": "table_epub_downgrade", "block_id": block["id"], "message": "复杂表格转为矩形表格"})
        elif kind == "code" or attrs.get("raw_markdown"):
            yield f'<pre id="{anchor}" style="white-space:pre-wrap">{text}</pre>'
            if attrs.get("raw_markdown"):
                issues.append({"code": "markdown_literal_epub", "block_id": block["id"], "message": "Markdown 扩展按字面保留，未执行内嵌 HTML"})
        else:
            yield f'<div id="{anchor}" style="white-space:pre-wrap">{text}</div>'
        for resource in block.get("resources", []):
            target = mapped[_resource_key(resource)]
            label = html.escape(str(resource.get("name", "资源")))
            if resource.get("role") == "pre_edit_source":
                label = "编辑前来源资源：" + label
            mime = resource.get("mime", "")
            if mime.startswith("image/") and mime != "image/svg+xml" and resource.get("role") != "pre_edit_source":
                yield f'<img src="{html.escape(target, quote=True)}" alt="{label}" />'
            else:
                yield f'<a href="{html.escape(target, quote=True)}">{label}</a>'
                issues.append({"code": "epub_attachment", "block_id": block["id"], "message": "非标准阅读资源以附件保留"})
        if kind in {"formula", "unknown", "footnote"}:
            issues.append({"code": "epub_structured_block_downgrade", "block_id": block["id"], "message": "结构块文本与资源已保留，原有交互或排版未重建"})
        if attrs.get("structure_stale"):
            issues.append({"code": "edited_structure_downgrade", "block_id": block["id"], "message": "结构块已编辑，导出采用当前文本；原结构和资源仅供来源核对"})
    yield "</body></html>"


def _epub(revision: dict, destination: Path, mapped: dict[tuple[str, str], str], resources: list[dict], issues: list[dict]) -> None:
    metadata = revision.get("metadata", {})
    title = html.escape(str(metadata.get("title", "整理稿")))
    language = html.escape(str(metadata.get("language") or "und"))
    identifier = html.escape(str(revision["id"]))
    author = "<dc:creator>" + html.escape(str(metadata["author"])) + "</dc:creator>" if metadata.get("author") else ""
    resource_items = "".join(f'<item id="resource-{i}" href="{html.escape(row["path"], quote=True)}" media-type="{html.escape(row["mime"], quote=True)}"/>' for i, row in enumerate(resources))
    package = f'<?xml version="1.0" encoding="UTF-8"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="revision"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="revision">{identifier}</dc:identifier><dc:title>{title}</dc:title><dc:language>{language}</dc:language>{author}<meta property="dcterms:modified">2000-01-01T00:00:00Z</meta></metadata><manifest><item id="content" href="content.xhtml" media-type="application/xhtml+xml"/><item id="navigation" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>{resource_items}</manifest><spine><itemref idref="content"/></spine></package>'
    def member(name: str, stored=False):
        info = zipfile.ZipInfo(name, (2000, 1, 1, 0, 0, 0))
        info.compress_type = zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED
        info.external_attr = 0o100644 << 16
        return info

    headings = []
    with destination.open("xb") as file:
        with zipfile.ZipFile(file, "w") as archive:
            archive.writestr(member("mimetype", True), b"application/epub+zip")
            archive.writestr(member("META-INF/container.xml"), b'<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/package.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
            archive.writestr(member("OEBPS/package.opf"), package.encode("utf-8"))
            with archive.open(member("OEBPS/content.xhtml"), "w") as body:
                _write_text(body, _xhtml(revision, mapped, issues, headings))
            navigation = "".join(f'<li><a href="content.xhtml#{anchor}">{html.escape(label)}</a></li>' for anchor, label in headings) or '<li><a href="content.xhtml">正文</a></li>'
            nav = f'<?xml version="1.0" encoding="UTF-8"?><html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><head><title>目录</title></head><body><nav epub:type="toc"><h1>目录</h1><ol>{navigation}</ol></nav></body></html>'
            archive.writestr(member("OEBPS/nav.xhtml"), nav.encode("utf-8"))
            for row in sorted(resources, key=lambda x: x["path"]):
                source = destination.parent / row["path"]
                info = member("OEBPS/" + row["path"])
                with source.open("rb") as incoming:
                    info.file_size = os.fstat(incoming.fileno()).st_size
                    with archive.open(info, "w") as outgoing:
                        shutil.copyfileobj(incoming, outgoing, 1024 * 1024)
        file.flush()
        os.fsync(file.fileno())
    # Validate container membership and each generated XML document before publishing.
    with zipfile.ZipFile(destination) as archive:
        if archive.testzip() is not None:
            raise ExportError("epub_zip_integrity")
        for name in ("META-INF/container.xml", "OEBPS/package.opf", "OEBPS/content.xhtml", "OEBPS/nav.xhtml"):
            with archive.open(name) as xml:
                expat.ParserCreate(namespace_separator=" ").ParseFile(xml)


def export_revision(revision: dict, destination: Path, format: str) -> dict:
    format = {"md": "markdown", "text": "txt"}.get(format.lower(), format.lower())
    if format not in {"markdown", "txt", "epub"}:
        raise ExportError("unsupported_export_format")
    if not revision.get("id") or not isinstance(revision.get("blocks"), list) or not revision["blocks"]:
        raise ExportError("revision_has_no_content")
    blocks = revision["blocks"]
    if len({str(b.get("id")) for b in blocks}) != len(blocks) or any(not b.get("id") for b in blocks):
        raise ExportError("revision_block_identity")
    destination = Path(destination).absolute()
    if any(linked(p) for p in (destination, *destination.parents)):
        raise ExportError("unsafe_destination")
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        destination.mkdir()
    except FileExistsError as exc:
        raise ExportError("destination_exists") from exc
    # Exclusive directory reservation prevents overwrite races. A manifest is the
    # completion marker; interrupted directories are never reported as completed.
    try:
        (destination / "resources").mkdir()
        mapped, resources = _resources(blocks, destination)
        issues = list(revision.get("issues") or [])
        filename = {"markdown": "book.md", "txt": "book.txt", "epub": "book.epub"}[format]
        output = destination / filename
        if format == "markdown":
            _write(output, _markdown(revision, mapped, issues), separator="\n")
        elif format == "txt":
            _write(output, _txt(revision, mapped, issues), separator="\n\n")
        else:
            _epub(revision, output, mapped, resources, issues)
        snapshot = {k: v for k, v in revision.items() if k != "branch_id"}
        snapshot["blocks"] = [
            {**block, "resources": [{**resource, "path": mapped[_resource_key(resource)]} for resource in block["resources"]]}
            if block.get("resources") else block for block in blocks
        ]
        snapshot_path = destination / "revision.json"
        _write_json(snapshot_path, snapshot)
        _write_json(destination / "issues.json", issues)
        files = [_file_info(destination, p) for p in sorted(destination.rglob("*")) if p.is_file()]
        revision_sha256 = next(row["sha256"] for row in files if row["path"] == snapshot_path.name)
        manifest = {"schema_version": 1, "revision_id": str(revision["id"]), "revision_sha256": revision_sha256,
                    "format": format, "renderer": "yuecang-export-v2", "files": files, "issues": issues, "complete": True}
        manifest["manifest_sha256"] = sha256_json(manifest)
        _write_json(destination / "manifest.json", manifest)
        verify_export(destination)
        return {**manifest, "destination": str(destination.resolve()), "output_path": str((destination / filename).resolve()),
                "manifest_path": str((destination / "manifest.json").resolve())}
    except Exception:
        # Only remove the exact directory this invocation exclusively created.
        shutil.rmtree(destination)
        raise


def verify_export(destination: Path) -> dict:
    root = Path(destination).absolute()
    manifest_path = root / "manifest.json"
    if any(linked(p) for p in manifest_path.parents) or linked(manifest_path) or not manifest_path.is_file():
        raise ExportError("export_file_missing_or_unsafe")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
            raise ValueError("manifest shape")
        expected = sha256_json({k: v for k, v in manifest.items() if k != "manifest_sha256"})
    except (OSError, ValueError, RecursionError) as exc:
        raise ExportError("invalid_manifest") from exc
    if manifest.get("complete") is not True or manifest.get("manifest_sha256") != expected:
        raise ExportError("manifest_hash_mismatch")
    declared = set()
    revision_sha256 = None
    for row in manifest["files"]:
        name = row.get("path") if isinstance(row, dict) else None
        if not isinstance(name, str) or not name or "\\" in name or ":" in name or "\x00" in name:
            raise ExportError("manifest_path_invalid")
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts or relative.as_posix() != name or name in declared:
            raise ExportError("manifest_path_invalid")
        declared.add(name)
        path = root / relative
        if any(linked(p) for p in path.parents if p != root and p.is_relative_to(root)) or linked(path) or not path.is_file():
            raise ExportError("export_file_missing_or_unsafe")
        if _file_info(root, path) != row:
            raise ExportError("export_file_hash_mismatch")
        if row["path"] == "revision.json":
            revision_sha256 = row["sha256"]
    if manifest.get("renderer") == "yuecang-export-v2" and (
            revision_sha256 is None or manifest.get("revision_sha256") != revision_sha256):
        raise ExportError("revision_snapshot_hash_mismatch")
    actual = set()
    for folder, directories, filenames in os.walk(root):
        parent = Path(folder)
        if any(linked(parent / entry) for entry in chain(directories, filenames)):
            raise ExportError("export_file_missing_or_unsafe")
        for filename in filenames:
            path = parent / filename
            if not path.is_file():
                raise ExportError("export_file_missing_or_unsafe")
            actual.add(path.relative_to(root).as_posix())
    actual.discard("manifest.json")
    if actual != declared:
        raise ExportError("export_file_set_mismatch")
    return manifest
