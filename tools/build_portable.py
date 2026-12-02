"""Build a self-contained Windows candidate using an explicitly supplied CPython.

No runtime is downloaded and no package is installed into the supplied runtime.
Dependency wheels must match requirements.lock hashes. The output must be new.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time
import tomllib
import zipfile


REPOSITORY = Path(__file__).resolve().parents[1]
IGNORED_NAMES = {"site-packages", "__pycache__", "test", "tests", ".git", ".pytest_cache"}
RUNTIME_ROOT_IGNORES = {"include", "libs", "Scripts", "tcl"}
# setup-python may add versioned links. The launcher only uses python.exe;
# omit these root aliases without following them or accepting other links.
RUNTIME_ROOT_ALIASES = {"python3.exe", "python3.12.exe"}
STDLIB_IGNORES = {"idlelib", "tkinter", "turtledemo", "ensurepip"}


def sha256(path):
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def is_link(path):
    return path.is_symlink() or bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400)


def safe_path(path):
    path = Path(path).expanduser().absolute()
    for current in (path, *path.parents):
        try:
            linked = is_link(current)
        except FileNotFoundError:
            continue
        if linked:
            raise ValueError(f"linked_path_not_allowed: {current}")
    return path.resolve()


def run(arguments, *, cwd=None):
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    subprocess.run([str(a) for a in arguments], cwd=cwd, env=environment, check=True)


def copy_runtime(source, target):
    def ignore(directory, names):
        directory = Path(directory)
        excluded = set()
        for name in names:
            lower = name.lower()
            if name in IGNORED_NAMES or lower.endswith((".pyc", ".pyo", ".pdb")):
                excluded.add(name)
            elif directory == source and (name in RUNTIME_ROOT_IGNORES or lower in RUNTIME_ROOT_ALIASES):
                excluded.add(name)
            elif directory == source / "Lib" and name in STDLIB_IGNORES:
                excluded.add(name)
            elif directory == source / "DLLs" and (lower.startswith(("_test", "tcl", "tk", "_tkinter"))):
                excluded.add(name)
            elif is_link(directory / name):
                raise ValueError(f"linked_runtime_entry: {directory / name}")
        return excluded

    shutil.copytree(source, target, ignore=ignore)
    if not (target / "LICENSE.txt").is_file():
        raise ValueError("cpython_license_missing")
    # Isolate registry, user site packages, PYTHONPATH, and an unrelated cwd.
    # Multiprocessing children use this same interpreter and search path.
    (target / "python312._pth").write_text(".\nLib\nDLLs\nLib/site-packages\nimport site\n", encoding="utf-8")


def project_wheel(repository, target, uv, python, cache_options):
    source = repository / "src" / "yuecang"
    for path in (repository / "pyproject.toml", repository / "setup.py", source.parent, source):
        safe_path(path)
    for directory, directories, filenames in source.walk():
        if "__pycache__" in directories:
            directories.remove("__pycache__")
        for name in (*directories, *filenames):
            path = directory / name
            if is_link(path):
                raise ValueError(f"linked_source_entry: {path.relative_to(repository)}")
    # Use the same PEP 517 sdist-to-wheel path as the standalone build. The
    # unpacked sdist avoids picking up stale files in the checkout's build/.
    run([uv, "build", "--python", python, "--no-python-downloads", "--no-create-gitignore",
         "--out-dir", target, *cache_options, repository], cwd=repository)
    wheels = list(target.glob("*.whl"))
    if len(wheels) != 1:
        raise ValueError("project_wheel_missing_or_ambiguous")
    wheel = wheels[0]
    with zipfile.ZipFile(wheel) as archive:
        source_hashes = {}
        for entry in archive.infolist():
            if entry.filename.startswith("yuecang/") and not entry.is_dir():
                with archive.open(entry) as stream:
                    source_hashes[entry.filename] = hashlib.file_digest(stream, "sha256").hexdigest()
    return wheel, source_hashes


def license_inventory(output, site):
    packages = []
    for distribution in sorted(importlib.metadata.distributions(path=[str(site)]), key=lambda d: (d.metadata["Name"] or "").lower()):
        licenses = []
        for entry in distribution.files or []:
            basename = Path(str(entry)).name.lower()
            if basename.startswith(("license", "copying", "notice", "authors")) or "licenses" in Path(str(entry)).parts:
                path = Path(distribution.locate_file(entry)).resolve()
                if path.is_file() and path.is_relative_to(output):
                    licenses.append(path.relative_to(output).as_posix())
        packages.append({"name": distribution.metadata["Name"], "version": distribution.version,
                         "license_expression": distribution.metadata.get("License-Expression", ""),
                         "license_files": sorted(set(licenses))})
    notice = ["YueCang Windows 便携运行候选", "", "CPython 许可证：runtime/LICENSE.txt", "",
              "第三方依赖许可证随各软件包原样保留。完整文件位置见 licenses.json。",
              "浏览器界面第三方声明：runtime/Lib/site-packages/yuecang/web/dist/THIRD-PARTY-NOTICES.txt。",
              "OCR 可选组件 Tesseract 未打包；需要时安装并提供 eng/chi_sim 语言包。未安装会显示明确问题。", "",
              "DOC 转换器 LibreOffice / Word / WPS 未打包；默认仅使用已安装的 LibreOffice。", "",
              *(f"{p['name']}=={p['version']}" for p in packages), ""]
    (output / "THIRD-PARTY-NOTICES.txt").write_text("\n".join(notice), encoding="utf-8")
    (output / "licenses.json").write_text(json.dumps(packages, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return packages


def source_identity(repository):
    version = tomllib.loads((repository / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    identity = {"version": version, "source_revision": None, "source_dirty": None}
    if (repository / ".git").exists() and shutil.which("git"):
        revision = subprocess.check_output(["git", "rev-parse", "--verify", "HEAD"], cwd=repository, text=True).strip()
        changed = subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=normal"], cwd=repository, text=True)
        identity.update(source_revision=revision, source_dirty=bool(changed))
    return identity


def build(options):
    if os.name != "nt":
        raise ValueError("windows_build_host_required")
    runtime = safe_path(options.python_runtime)
    output = safe_path(options.output)
    repository = safe_path(options.repository)
    uv = safe_path(options.uv) if options.uv else Path(shutil.which("uv") or "")
    if not uv.is_file():
        raise ValueError("uv_not_found: supply --uv explicitly")
    if not (runtime / "python.exe").is_file() or not (runtime / "python312.dll").is_file():
        raise ValueError("explicit_cpython_312_directory_required")
    runtime_info = json.loads(subprocess.check_output([str(runtime / "python.exe"), "-I", "-B", "-c",
        "import json, struct, sys, sysconfig; print(json.dumps({'version': sys.version.split()[0], "
        "'bits': struct.calcsize('P') * 8, 'platform': sys.platform, 'target': sysconfig.get_platform()}))"], text=True))
    if not runtime_info["version"].startswith("3.12.") or runtime_info["target"] != "win-amd64":
        raise ValueError("cpython_312_windows_x64_required")
    if output.exists() or output.is_relative_to(runtime) or output.is_relative_to(repository):
        raise ValueError("output_must_be_new_and_outside_runtime_and_repository")
    lock = repository / "requirements.lock"
    if not lock.is_file():
        raise ValueError("requirements_lock_missing")
    output.mkdir(parents=True)
    (output / "BUILD-INCOMPLETE.txt").write_text("Packaging in progress. Do not use this directory yet.\n", encoding="utf-8")
    started = time.time()
    portable_runtime = output / "runtime"
    site = portable_runtime / "Lib" / "site-packages"
    common = [uv, "pip", "install", "--python", portable_runtime / "python.exe", "--target", site, "--link-mode", "copy", "--no-deps"]
    cache_options = []
    if options.cache_dir:
        cache_options.extend(["--cache-dir", safe_path(options.cache_dir)])
    if options.offline:
        cache_options.append("--offline")
    with TemporaryDirectory(prefix=".distributions-", dir=output) as distributions:
        wheel, source_hashes = project_wheel(repository, Path(distributions), uv, runtime / "python.exe", cache_options)
        copy_runtime(runtime, portable_runtime)
        site.mkdir(parents=True, exist_ok=True)
        run([*common, *cache_options, "--require-hashes", "--only-binary", ":all:", "--requirements", lock])
        run([*common, *cache_options, wheel])
    if not source_hashes or any(sha256(site / path) != checksum for path, checksum in source_hashes.items()):
        raise ValueError("installed_project_files_do_not_match_wheel")
    shutil.copyfile(lock, output / "requirements.lock")
    launcher = '@echo off\r\nsetlocal\r\nset "PYTHONHOME="\r\nset "PYTHONPATH="\r\nset "PYTHONNOUSERSITE=1"\r\nset "PYTHONDONTWRITEBYTECODE=1"\r\n"%~dp0runtime\\python.exe" -I -B -X utf8 -m yuecang.cli %*\r\nexit /b %errorlevel%\r\n'
    (output / "start.cmd").write_bytes(launcher.encode("ascii"))
    (output / "README.txt").write_text("阅藏本地图书整理工作台\n\n双击 start.cmd 打开本机管理界面。\n指定书库：start.cmd --project \"D:\\Books\\MyLibrary\"\n验证书库：start.cmd --project \"D:\\Books\\MyLibrary\" verify\n书库默认位于当前用户的 LocalAppData/YueCang/Library，产品目录不存放图书。\n此目录自带 Python 与所需 Python 依赖；运行时无需共享基础设施、uv 或网络安装。\n可选 OCR 依赖 Tesseract 及语言包，尚未打包；无组件时显示问题并保留原件。\nAI 需在应用设置填写自己的服务地址/模型；不包含密钥。\n", encoding="utf-8")
    for documentation in (repository / "README.md", repository / "docs"):
        if not documentation.exists():
            raise ValueError("product_documentation_missing")
        for entry in ([documentation] if documentation.is_file() else [documentation, *documentation.rglob("*")]):
            if is_link(entry):
                raise ValueError("linked_documentation_entry")
        if documentation.is_dir():
            shutil.copytree(documentation, output / documentation.name)
        else:
            shutil.copyfile(documentation, output / documentation.name)
    packages = license_inventory(output, site)
    # Make sure native extension wheels and frontend all load from the candidate.
    run([portable_runtime / "python.exe", "-I", "-B", "-c", "import fastapi,httpx,uvicorn,lxml.etree,markdown_it,pypdf,PIL.Image,pypdfium2,regex,yuecang; print('portable-imports: ok')"], cwd=output)
    files = [{"path": p.relative_to(output).as_posix(), "bytes": p.stat().st_size, "sha256": sha256(p)}
             for p in sorted(output.rglob("*")) if p.is_file() and p.name != "BUILD-INCOMPLETE.txt"]
    manifest = {"schema_version": 1, "kind": "yuecang-windows-portable", "complete": True,
                **source_identity(repository), "python": runtime_info,
                "requirements_sha256": sha256(lock), "source_files": source_hashes,
                "packages": packages, "files": files, "file_count": len(files),
                "bytes": sum(f["bytes"] for f in files), "elapsed_seconds": round(time.time() - started, 2)}
    (output / "build-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    (output / "BUILD-INCOMPLETE.txt").unlink()
    actual = sum(p.stat().st_size for p in output.rglob("*") if p.is_file())
    print(json.dumps({"output": str(output), "bytes": actual, "mib": round(actual / 1024**2, 2),
                      "packages": len(packages), "manifest": str(output / "build-manifest.json")}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python-runtime", type=Path, required=True, help="existing CPython 3.12 x64 directory, never downloaded")
    parser.add_argument("--output", type=Path, required=True, help="new candidate directory outside the source checkout")
    parser.add_argument("--repository", type=Path, default=REPOSITORY)
    parser.add_argument("--uv", type=Path)
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--offline", action="store_true")
    build(parser.parse_args())
