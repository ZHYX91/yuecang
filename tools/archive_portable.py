"""Archive a portable build and verify the installation extracted from that ZIP."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from build_portable import is_link, safe_path, sha256


MANIFEST = "build-manifest.json"


def files_in(root):
    files = {}
    for path in root.rglob("*"):
        if is_link(path):
            raise ValueError(f"linked_candidate_entry: {path.relative_to(root)}")
        if path.is_file():
            files[path.relative_to(root).as_posix()] = path
    return files


def archive_candidate(source, archive, extract_to):
    source, archive, extract_to = (safe_path(path) for path in (source, archive, extract_to))
    if not source.is_dir() or archive.is_relative_to(source) or extract_to.is_relative_to(source):
        raise ValueError("archive_and_extraction_must_be_outside_candidate")
    if archive.exists() or extract_to.exists() or archive.is_relative_to(extract_to):
        raise ValueError("archive_and_extraction_must_be_new")

    files = files_in(source)
    if MANIFEST not in files:
        raise ValueError("candidate_manifest_missing")
    manifest = json.loads(files[MANIFEST].read_text(encoding="utf-8"))
    expected = {entry["path"]: entry for entry in manifest["files"]}
    if (not manifest["complete"] or len(expected) != len(manifest["files"])
            or set(files) != expected.keys() | {MANIFEST}):
        raise ValueError("candidate_manifest_file_set_mismatch")

    with ZipFile(archive, "x", ZIP_DEFLATED) as packed:
        for name, path in sorted(files.items()):
            packed.write(path, f"{source.name}/{name}")

    extract_to.mkdir()
    with ZipFile(archive) as packed:
        packed.extractall(extract_to)
    extracted = extract_to / source.name
    unpacked = files_in(extracted)
    if set(unpacked) != set(files) or unpacked[MANIFEST].read_bytes() != files[MANIFEST].read_bytes():
        raise ValueError("archive_manifest_file_set_mismatch")
    for name, entry in expected.items():
        path = unpacked[name]
        if path.stat().st_size != entry["bytes"] or sha256(path) != entry["sha256"]:
            raise ValueError(f"archive_file_hash_mismatch: {name}")
    return extracted


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", type=Path, required=True, help="built portable directory")
    parser.add_argument("--archive", type=Path, required=True, help="new ZIP file")
    parser.add_argument("--extract-to", type=Path, required=True, help="new verification directory")
    options = parser.parse_args()
    print(archive_candidate(options.candidate, options.archive, options.extract_to))
