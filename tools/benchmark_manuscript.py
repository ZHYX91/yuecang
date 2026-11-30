"""Create a synthetic library once; compare checkout versions using copies of that same fixture."""
import argparse
import gc
import json
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from statistics import median
from time import perf_counter
import tracemalloc
from unittest.mock import patch

from fastapi.testclient import TestClient

from yuecang.api import create_app
from yuecang.application.service import Workbench


def prepare(folder, blocks, edits):
    if blocks < 2 or edits < 0:
        raise ValueError("use at least two blocks and a nonnegative edit count")
    folder.mkdir(parents=True, exist_ok=False)
    wb = Workbench(folder / "project")
    source = folder / "synthetic.txt"
    sentence = "采录时逐句对照原件，整理者在异文处保留出处和复核记录。"
    source.write_text("\n".join(f"段落{i:06d}。" + sentence * 3 for i in range(blocks)), encoding="utf-8")
    sid = wb.import_file(source, txt_layout="lines")["source_id"]
    original = wb.source(sid)
    book = wb.create_book("合成长稿基准")
    draft = wb.assemble(book["id"], [{"source_id": sid, "block_id": b["id"]} for b in original["blocks"]])
    for i in range(edits):
        block = draft["revision"]["blocks"][i % blocks]
        draft = wb.edit(draft["branch_id"], draft["revision_id"], [{
            "block_id": block["id"], "start": 0, "end": 2, "text": f"校录{i}",
        }])
    revision = draft["revision"]
    fixture = {"revision_id": revision["id"], "document_sha": revision["document_sha"], "blocks": blocks,
               "edits": edits, "source_sha": original["blocks_sha"]}
    (folder / "fixture.json").write_text(json.dumps(fixture), encoding="utf-8")
    return fixture


def validation_metrics(wb, revision, source_sha, repeat):
    def validate():
        wb.validate_revision(revision)

    timings = []
    for _ in range(repeat):
        gc.collect()
        start = perf_counter()
        validate()
        timings.append(round((perf_counter() - start) * 1000, 2))

    # Instrument one separate pass: allocation tracing is deliberately outside
    # the timed samples. Count verified reads, including repeated reads of a blob.
    counts = Counter(db_connections=0, json_reads=0, source_json_reads=0, streamed_hashes=0)
    connect, read_json, hash_file = wb.project.connect, wb.project.read_json, wb.project.hash_file

    def count_connection():
        counts["db_connections"] += 1
        return connect()

    def count_read(sha):
        counts["json_reads"] += 1
        counts["source_json_reads"] += int(sha == source_sha)
        return read_json(sha)

    def count_hash(path):
        counts["streamed_hashes"] += 1
        return hash_file(path)

    with ExitStack() as instrumentation:
        for field, hook in (("connect", count_connection), ("read_json", count_read), ("hash_file", count_hash)):
            instrumentation.enter_context(patch.object(wb.project, field, hook))
        gc.collect()
        tracemalloc.start()
        try:
            validate()
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
    return {"samples_ms": timings, "median_ms": median(timings), "peak_python_bytes": peak, **counts}


def editor_metrics(project, revision_id, repeat):
    # On old checkouts the editor opens the legacy full-capabilities endpoint.
    app = create_app(project, start_worker=False)
    path = f"/api/revisions/{revision_id}"
    page_size = 12
    with TestClient(app) as client:
        client.get("/api/session").raise_for_status()
        paged = "/api/revisions/{revision_id}/blocks" in app.openapi()["paths"]
        path += f"/blocks?limit={page_size}" if paged else "?capabilities=true"
        timings = []
        for _ in range(repeat + 1):
            start = perf_counter()
            response = client.get(path)
            timings.append(round((perf_counter() - start) * 1000, 2))
            response.raise_for_status()
    return {"mode": "paged" if paged else "full", "first_ms": timings[0], "warm_median_ms": median(timings[1:]),
            "response_bytes": len(response.content), "response_blocks": len(response.json()["blocks"])}


def reverse_lookup_metrics(project, revision_id, source_sha, repeat):
    from yuecang.application.source_witnesses import manuscript_locations
    wb = Workbench(project)
    with wb.project.connect() as db:
        sid = db.execute("SELECT id FROM sources WHERE blocks_sha=?", (source_sha,)).fetchone()[0]
    blocks = wb.source(sid)["blocks"]
    timings = []
    for i in range(repeat + 1):
        # Distinct queries against the same manuscript exercise reusable provenance.
        bid = blocks[len(blocks) - 1 - i % len(blocks)]["id"]
        start = perf_counter()
        cursor, matches = {}, []
        while True:
            result = manuscript_locations(wb, revision_id, sid, bid, **cursor)
            matches.extend(result["items"])
            cursor = result["next"]
            if not cursor:
                break
        timings.append(round((perf_counter() - start) * 1000, 2))
        if not matches:
            raise ValueError("synthetic source block missing from manuscript")
    return {"first_ms": timings[0], "warm_median_ms": median(timings[1:]), "samples_ms": timings}


def measure(folder, repeat):
    if repeat < 1:
        raise ValueError("repeat must be positive")
    fixture = json.loads((folder / "fixture.json").read_text(encoding="utf-8"))
    wb = Workbench(folder / "project")
    revision = wb.revision(fixture["revision_id"])
    if revision["document_sha"] != fixture["document_sha"] or len(revision["blocks"]) != fixture["blocks"]:
        raise ValueError("fixture does not match its frozen revision")
    return {**fixture, "validation": validation_metrics(wb, revision, fixture["source_sha"], repeat),
            "editor": editor_metrics(wb.project.root, revision["id"], repeat),
            "source_locations": reverse_lookup_metrics(wb.project.root, revision["id"], fixture["source_sha"], repeat)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("prepare", help="create a new synthetic fixture directory")
    create.add_argument("folder", type=Path)
    create.add_argument("--blocks", type=int, default=1000)
    create.add_argument("--edits", type=int, default=20)
    run = commands.add_parser("run", help="measure a previously prepared fixture (copy first across schema changes)")
    run.add_argument("folder", type=Path)
    run.add_argument("--repeat", type=int, default=3)
    args = parser.parse_args()
    result = prepare(args.folder, args.blocks, args.edits) if args.command == "prepare" else measure(args.folder, args.repeat)
    print(json.dumps(result, ensure_ascii=False, indent=2))
