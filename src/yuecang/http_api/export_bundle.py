"""Download verified export files without changing the registered export."""
from __future__ import annotations

from contextlib import ExitStack
from errno import ENOSPC
from hashlib import sha256
import json
from pathlib import PurePosixPath
from tempfile import TemporaryFile
from zipfile import ZipFile, ZipInfo

from anyio import CancelScope, to_thread
from fastapi.responses import StreamingResponse

from yuecang.application.delivery import FILENAMES, normalize_export_format
from yuecang.export import safe_filename, verify_export
from yuecang.jobs import process_reservation_owner
from yuecang.storage.project import DomainError, linked, uid


CHUNK_BYTES = 1024 * 1024


def verified_export(project, export_id):
    row = project.row("exports", export_id)
    relative = PurePosixPath(row["path"])
    if (relative.parts != ("exports", export_id) or relative.as_posix() != row["path"]
            or export_id in {".", ".."} or "\\" in export_id or ":" in export_id):
        raise DomainError("export_path", "已登记的导出路径异常", 409)
    base = project.root / relative
    if any(linked(path) for path in (base.parent, base, base / "manifest.json")):
        raise DomainError("export_path", "导出目录与清单必须为普通文件路径", 409)
    try:
        report = json.loads(row["report"])
        manifest = verify_export(base)
        format = normalize_export_format(row["format"])
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise DomainError("export_invalid", "导出文件缺失或校验失败，请重新导出", 409) from exc
    filename = FILENAMES[format]
    declared = {entry["path"] for entry in manifest["files"]}
    if (not isinstance(report, dict) or manifest.get("revision_id") != row["revision_id"]
            or manifest.get("format") != format or filename not in declared
            or manifest.get("manifest_sha256") != report.get("manifest_sha256")):
        raise DomainError("export_identity", "导出文件与登记的修订、格式或清单不一致", 409)
    return base, manifest, filename


def _archive_entry(name, size):
    info = ZipInfo(name, (2000, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.external_attr = 0o100644 << 16
    info.file_size = size
    return info


def _copy_entry(archive, base, entry):
    name, expected = entry["path"], entry["bytes"]
    path = base / name
    if any(linked(parent) for parent in (path, *path.parents)) or not path.is_file():
        raise DomainError("export_invalid", "导出文件已移除或替换，请重新导出", 409)
    digest, size = sha256(), 0
    with path.open("rb") as source, archive.open(_archive_entry(name, expected), "w") as target:
        for chunk in iter(lambda: source.read(CHUNK_BYTES), b""):
            size += len(chunk)
            if size > expected:
                break
            digest.update(chunk)
            target.write(chunk)
    if size != expected or digest.hexdigest() != entry["sha256"]:
        raise DomainError("export_invalid", "导出文件已变更，请重新导出", 409)


class _BundleResponse(StreamingResponse):
    def __init__(self, stream, length, filename, owned):
        super().__init__(iter(lambda: stream.read(CHUNK_BYTES), b""), media_type="application/zip",
                         headers={"Content-Length": str(length),
                                  "Content-Disposition": f'attachment; filename="{filename}"'})
        self._owned = owned.pop_all()

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            with CancelScope(shield=True):
                await to_thread.run_sync(self._owned.close)


def export_bundle_response(project, export_id):
    base, manifest, _ = verified_export(project, export_id)
    entries = sorted(manifest["files"], key=lambda entry: entry["path"])
    tmp = project.root / "tmp"
    if linked(tmp):
        raise DomainError("linked_directory", "项目临时目录不能是链接", 409)

    with ExitStack() as owned:
        try:
            manifest_bytes = (base / "manifest.json").read_bytes()
            if json.loads(manifest_bytes) != manifest:
                raise DomainError("export_invalid", "导出清单已变更，请重新导出", 409)
            names = ["manifest.json", *(entry["path"] for entry in entries)]
            # Stored entries have their original sizes. The allowance covers both
            # headers for each filename, ZIP64 extras, and the end records.
            budget = (len(manifest_bytes) + sum(entry["bytes"] for entry in entries) + 256
                      + sum(256 + 2 * len(name.encode("utf-8")) for name in names))
            reservation, owner = uid(), process_reservation_owner()
            project.reserve(reservation, budget, owner)
            owned.callback(project.release_reservation, reservation, owner)
            stream = owned.enter_context(TemporaryFile(mode="w+b", dir=tmp))
            with ZipFile(stream, "w") as archive:
                archive.writestr(_archive_entry("manifest.json", len(manifest_bytes)), manifest_bytes)
                for entry in entries:
                    _copy_entry(archive, base, entry)
            length = stream.tell()
            stream.seek(0)
        except DomainError:
            raise
        except OSError as exc:
            if exc.errno == ENOSPC:
                raise DomainError("disk_space", "磁盘可用空间不足，未能准备下载", 507) from exc
            raise DomainError("export_bundle", "无法读取导出文件或创建下载包", 409) from exc
        except (ValueError, OverflowError) as exc:
            raise DomainError("export_invalid", "导出清单已变更，请重新导出", 409) from exc
        filename = safe_filename("yuecang-" + manifest["format"], export_id, ".zip")
        return _BundleResponse(stream, length, filename, owned)
