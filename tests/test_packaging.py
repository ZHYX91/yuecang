"""Check wheel inputs, portable runtime boundaries and the archived installation."""
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tarfile
import tomllib
import zipfile

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
portable = runpy.run_path(str(REPOSITORY / "tools" / "build_portable.py"))


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source"
    (root / "src" / "yuecang").mkdir(parents=True)
    for name in ("pyproject.toml", "setup.py", "src/yuecang/__init__.py"):
        shutil.copyfile(REPOSITORY / name, root / name)
    return root


def frontend(root):
    dist = root / "src" / "yuecang" / "web" / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text('<script type="module" src="/assets/app.js"></script><link rel="stylesheet" href="/assets/app.css">', encoding="utf-8")
    (dist / "assets" / "app.css").write_text("body { color: black; }", encoding="utf-8")
    (dist / "THIRD-PARTY-NOTICES.txt").write_text("Synthetic browser license", encoding="utf-8")
    return dist


def build(root, output, kind="wheel"):
    output.mkdir(exist_ok=True)
    return subprocess.run([sys.executable, "-c", f"from setuptools.build_meta import build_{kind}; build_{kind}({str(output)!r})"],
                          cwd=root, capture_output=True, text=True, timeout=60)


def test_wheel_requires_built_frontend_while_editable_install_can_precede_it(source, tmp_path):
    result = build(source, tmp_path / "wheels")
    assert result.returncode != 0 and "built_frontend_missing" in result.stderr
    assert not list((tmp_path / "wheels").glob("*.whl"))
    editable = build(source, tmp_path / "editable", "editable")
    assert editable.returncode == 0, editable.stderr
    assert len(list((tmp_path / "editable").glob("*.whl"))) == 1


def test_build_checks_the_index_references_and_preserves_their_bytes(source, tmp_path):
    dist = frontend(source)
    output = tmp_path / "wheels"
    output.mkdir()
    rejected = build(source, output)
    assert rejected.returncode != 0 and "frontend_asset_missing" in rejected.stderr
    script = b'console.log("synthetic release browser asset");'
    (dist / "assets" / "app.js").write_bytes(script)
    accepted = build(source, output)
    assert accepted.returncode == 0, accepted.stderr
    wheel, = output.glob("*.whl")
    with zipfile.ZipFile(wheel) as archive:
        assert archive.read("yuecang/web/dist/assets/app.js") == script
        assert archive.read("yuecang/web/dist/index.html") == (dist / "index.html").read_bytes()
        assert "yuecang/web/dist/assets/app.css" in archive.namelist()
        assert archive.read("yuecang/web/dist/THIRD-PARTY-NOTICES.txt") == b"Synthetic browser license"


def test_wheel_rejects_frontend_without_notices(source, tmp_path):
    dist = frontend(source)
    (dist / "assets" / "app.js").write_text("console.log('ready');", encoding="utf-8")
    (dist / "THIRD-PARTY-NOTICES.txt").unlink()
    result = build(source, tmp_path / "wheels")
    assert result.returncode != 0 and "frontend_notices_missing" in result.stderr


def test_sdist_keeps_the_built_frontend_for_a_fresh_wheel(source, tmp_path):
    dist = frontend(source)
    (dist / "assets" / "app.js").write_text("console.log('ready');", encoding="utf-8")
    output = tmp_path / "sdist"
    result = build(source, output, "sdist")
    assert result.returncode == 0, result.stderr
    packed, = output.glob("*.tar.gz")
    extracted = tmp_path / "extracted"
    extracted.mkdir()
    with tarfile.open(packed) as archive:
        archive.extractall(extracted, filter="data")
    shutil.rmtree(source)
    unpacked, = extracted.iterdir()
    result = build(unpacked, tmp_path / "rebuilt-wheel")
    assert result.returncode == 0, result.stderr
    wheel, = (tmp_path / "rebuilt-wheel").glob("*.whl")
    with zipfile.ZipFile(wheel) as archive:
        assert archive.read("yuecang/web/dist/assets/app.js") == b"console.log('ready');"


def test_portable_wheel_uses_shared_uv_build_and_hashes_its_content(source, tmp_path, monkeypatch):
    dist = frontend(source)
    (dist / "assets" / "app.js").write_bytes(b"console.log('ready');")
    target = tmp_path / "distributions"
    uv, python, cache = Path("uv.exe"), Path(sys.executable), tmp_path / "uv-cache"

    def run_build(arguments, *, cwd):
        assert cwd == source
        assert arguments == [uv, "build", "--python", python, "--no-python-downloads", "--no-create-gitignore",
                             "--out-dir", target, "--cache-dir", cache, "--offline", source]
        result = build(source, target)
        assert result.returncode == 0, result.stderr

    project_wheel = portable["project_wheel"]
    monkeypatch.setitem(project_wheel.__globals__, "run", run_build)
    wheel, hashes = project_wheel(source, target, uv, python, ["--cache-dir", cache, "--offline"])
    assert wheel in target.glob("*.whl")
    assert hashes["yuecang/__init__.py"] == portable["sha256"](source / "src" / "yuecang" / "__init__.py")
    assert hashes["yuecang/web/dist/index.html"] == portable["sha256"](dist / "index.html")


def test_source_archive_identity_has_version_without_claiming_a_git_revision(source):
    identity = portable["source_identity"](source)
    version = tomllib.loads((source / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    assert identity == {"version": version, "source_revision": None, "source_dirty": None}


@pytest.fixture
def runtime(tmp_path):
    root = tmp_path / "runtime"
    for name in ("python.exe", "python312.dll", "LICENSE.txt", "Lib/encodings/__init__.py"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(("synthetic runtime: " + name).encode())
    return root


def emulate_links(monkeypatch, paths):
    # Exercise the copy policy on Windows runners without requiring permission
    # to create symlinks. Actual copytree traversal and file copying still run.
    original = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda path: path in paths or original(path))


def test_packaging_rejects_a_dangling_output_link(tmp_path, monkeypatch):
    path = tmp_path / "dangling"
    emulate_links(monkeypatch, {path})
    with pytest.raises(ValueError, match="linked_path_not_allowed"):
        portable["safe_path"](path)


def test_portable_runtime_omits_only_root_version_aliases(runtime, tmp_path, monkeypatch):
    aliases = {runtime / "python3.exe", runtime / "Python3.12.EXE"}
    for alias in aliases:
        alias.write_bytes(b"must not enter portable runtime")
    emulate_links(monkeypatch, aliases)
    output = tmp_path / "portable"
    portable["copy_runtime"](runtime, output)
    assert not any((output / alias.name).exists() for alias in aliases)
    for name in ("python.exe", "python312.dll", "LICENSE.txt", "Lib/encodings/__init__.py"):
        assert (output / name).read_bytes() == (runtime / name).read_bytes()
    assert (output / "python312._pth").is_file()


@pytest.mark.parametrize("name", ["python.exe", "python312.dll", "unexpected.exe", "Lib/python3.exe"])
def test_portable_runtime_still_rejects_required_unknown_and_nested_links(runtime, tmp_path, monkeypatch, name):
    link = runtime / name
    link.write_bytes(b"must not copy a linked runtime entry")
    emulate_links(monkeypatch, {link})
    with pytest.raises(ValueError, match="linked_runtime_entry"):
        portable["copy_runtime"](runtime, tmp_path / "rejected")


@pytest.mark.parametrize("changed", [None, "extra-file", "wrong-bytes"])
def test_candidate_archive_verifies_the_extracted_files(tmp_path, monkeypatch, changed):
    monkeypatch.syspath_prepend(str(REPOSITORY / "tools"))
    archive_candidate = runpy.run_path(str(REPOSITORY / "tools" / "archive_portable.py"))["archive_candidate"]
    candidate = tmp_path / "YueCang"
    data = candidate / "运行时" / ".hidden-data"
    data.parent.mkdir(parents=True)
    data.write_bytes(b"before")
    manifest = {"complete": True, "files": [{"path": "运行时/.hidden-data", "bytes": data.stat().st_size,
                                             "sha256": portable["sha256"](data)}]}
    (candidate / "build-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    archive = tmp_path / "candidate.zip"
    extract_to = tmp_path / "迁移 安装"
    if changed == "extra-file":
        (candidate / "unexpected.txt").write_bytes(b"unknown")
        with pytest.raises(ValueError, match="candidate_manifest_file_set_mismatch"):
            archive_candidate(candidate, archive, extract_to)
    elif changed == "wrong-bytes":
        data.write_bytes(b"after!")
        with pytest.raises(ValueError, match="archive_file_hash_mismatch"):
            archive_candidate(candidate, archive, extract_to)
    else:
        extracted = archive_candidate(candidate, archive, extract_to)
        assert extracted == extract_to / "YueCang"
        assert (extracted / "运行时" / ".hidden-data").read_bytes() == b"before"
        with zipfile.ZipFile(archive) as packed:
            assert set(packed.namelist()) == {"YueCang/运行时/.hidden-data", "YueCang/build-manifest.json"}
