"""Author saves, durable preparation and delivery of opt-in writing suggestions."""
import json

import httpx
import pytest

from test_editorial_review import book
from yuecang.ai import ReviewService
from yuecang.application import writing_polish
from yuecang.jobs import JobQueue, dispatch
from yuecang.storage.project import DomainError

MODEL = {"endpoint": "http://127.0.0.1:1/chat/completions", "model": "synthetic-writing"}


@pytest.fixture
def manuscript(tmp_path):
    wb, _, draft = book(tmp_path, "不可随另一段发送的背景资料。\n\n细雨落下。")
    wb.project.save_settings({"ai": MODEL})
    return wb, draft


def edit(wb, draft, index, text, **kwargs):
    block = draft["revision"]["blocks"][index]
    return wb.edit(draft["branch_id"], draft["revision_id"], [{"block_id": block["id"], "text": text}], **kwargs)


def install_model(monkeypatch, *, correction=False):
    calls = []

    def reply(incoming):
        payload = json.loads(json.loads(incoming.content)["messages"][1]["content"])
        calls.append(payload)
        response = {"corrections": []}
        if correction:
            block, = payload["blocks"]
            a = block["start"]
            response["corrections"] = [{"block_id": block["id"], "start": a, "end": a + 2,
                                        "old_text": block["text"][:2], "new_text": "夜雨",
                                        "reason": "保留原意，调整措辞", "evidence": []}]
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(response)}}]})

    client = httpx.Client
    transport = httpx.MockTransport(reply)
    monkeypatch.setattr(httpx, "Client", lambda **options: client(transport=transport, **options))
    return calls


def test_disabled_and_unconfigured_saves_create_no_background_work(manuscript):
    wb, draft = manuscript
    queue = JobQueue(wb.project)
    first = edit(wb, draft, 1, "细雨无声。")
    assert "auto_polish" not in first
    old_model = {**MODEL, "model": "old-model"}
    mismatch = edit(wb, first, 1, "细雨无声地落下。", auto_polish=old_model)
    assert mismatch["auto_polish"] == {"status": "provider_changed"}
    assert mismatch["revision"]["blocks"][1]["text"] == "细雨无声地落下。"
    empty = edit(wb, mismatch, 1, "", auto_polish=MODEL)
    assert empty["auto_polish"] == {"status": "no_paragraphs"}
    assert queue.claim() is None and not wb.state()["review_requests"]


def test_newer_save_keeps_earlier_paragraph_reviewable_without_sending_its_neighbors(manuscript, monkeypatch):
    wb, draft = manuscript
    queue = JobQueue(wb.project)
    review = ReviewService(wb)
    saved = edit(wb, draft, 1, "暮雨落在灯下。", auto_polish=MODEL)
    newer = edit(wb, saved, 0, "另一段已经再次保存。")
    target = saved["revision"]["blocks"][1]
    calls = install_model(monkeypatch, correction=True)
    prepared = queue.run_one()
    assert prepared["id"] == saved["auto_polish"]["job_id"] and prepared["state"] == "succeeded"
    request_id, = prepared["result"]["request_ids"]
    payload = review.get(request_id)["payload"]
    assert not calls and payload["revision_id"] == saved["revision_id"] and payload["mode"] == "polish"
    assert payload["budget"] and payload["trigger"] == "writing"
    assert payload["sources"] == [] and payload["metadata"] == {}
    scoped, = payload["blocks"]
    assert (scoped["id"], scoped["start"], scoped["end"], scoped["text"]) == (target["id"], 0, len(target["text"]), target["text"])
    assert not scoped["readonly_before"] and not scoped["readonly_after"]
    sent = queue.run_one()
    assert sent["state"] == "succeeded" and calls == [payload]
    pid, = sent["result"]["proposal_ids"]
    accepted = review.decide(pid, "accept")
    assert accepted["revision"]["parent_id"] == newer["revision_id"]
    assert [b["text"] for b in accepted["revision"]["blocks"]] == ["另一段已经再次保存。", "夜雨落在灯下。"]
    assert review.detail(pid)["manuscript_basis"]["revision_id"] == saved["revision_id"]
    wb.validate_revision(accepted["revision"])
    assert queue.run_one() is None
    assert review.run_http(request_id)["duplicate"] and len(calls) == 1


def test_queue_and_author_save_commit_together_or_roll_back(manuscript, monkeypatch):
    wb, draft = manuscript
    queue_saved = writing_polish.queue_saved

    def fail_after_queue(*args):
        assert queue_saved(*args)["status"] == "queued"
        raise RuntimeError("synthetic failure before commit")

    before = wb.state()
    monkeypatch.setattr(writing_polish, "queue_saved", fail_after_queue)
    with pytest.raises(RuntimeError, match="before commit"):
        edit(wb, draft, 1, "等待写入的一段。", auto_polish=MODEL)
    after = wb.state()
    assert after["event_id"] == before["event_id"] and after["branches"] == before["branches"]
    assert len(after["revisions"]) == len(before["revisions"]) and JobQueue(wb.project).claim() is None


def test_expired_preparer_cannot_commit_and_batch_retry_is_atomic(manuscript, monkeypatch):
    wb, draft = manuscript
    queue = JobQueue(wb.project)
    monkeypatch.setattr("yuecang.ai.MAX_TARGET_CHARS", 8)
    saved = edit(wb, draft, 1, "山中的溪水安静地流着。" * 4, auto_polish=MODEL)
    old = queue.claim()
    with wb.project.transaction() as db:
        db.execute("UPDATE jobs SET lease_until=0 WHERE id=?", (old["id"],))
    current = queue.claim()
    assert old["id"] == current["id"] == saved["auto_polish"]["job_id"] and old["token"] != current["token"]
    with pytest.raises(DomainError) as stale:
        dispatch(wb.project, old)
    assert stale.value.code == "stale_job" and not wb.state()["review_requests"]

    enqueue = JobQueue.enqueue
    count = 0
    def fail_during_batch(self, kind, *args, **kwargs):
        nonlocal count
        if kind == "review":
            count += 1
            if count == 2:
                raise RuntimeError("synthetic partial batch")
        return enqueue(self, kind, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(JobQueue, "enqueue", fail_during_batch)
        with pytest.raises(RuntimeError, match="partial batch"):
            dispatch(wb.project, current)
    assert not wb.state()["review_requests"]
    assert [j["kind"] for j in wb.state()["jobs"]] == ["writing_polish"]
    first = dispatch(wb.project, current)
    assert first["batch_count"] > 1 and dispatch(wb.project, current) == first
    requests = first["request_ids"]
    queue.finish(current["id"], current["token"], first)
    jobs = [j for j in wb.state()["jobs"] if j["kind"] == "review"]
    assert len(jobs) == len(requests) == len(set(requests))
    assert {queue.get(j["id"])["payload"]["request_id"] for j in jobs} == set(requests)


@pytest.mark.parametrize("when", ["before_preparation", "before_delivery"])
@pytest.mark.parametrize(("change", "error"), [("provider", "writing_provider"), ("branch", "revision_conflict")])
def test_provider_or_branch_change_prevents_unintended_delivery(manuscript, monkeypatch, when, change, error):
    wb, draft = manuscript
    queue = JobQueue(wb.project)
    saved = edit(wb, draft, 1, "余雨未歇。", auto_polish=MODEL)
    calls = install_model(monkeypatch)
    if when == "before_delivery":
        assert queue.run_one()["state"] == "succeeded"
    if change == "provider":
        wb.project.save_settings({"ai": {**MODEL, "model": "different-model"}})
    else:
        wb.select_revision(draft["branch_id"], saved["revision_id"], draft["revision_id"])
        edit(wb, draft, 0, "切换后的另一条历史。")
    result = queue.run_one()
    assert not calls and result["state"] == "failed" and result["error"] == error
    if when == "before_preparation":
        assert not wb.state()["review_requests"]
    assert queue.claim() is None


@pytest.mark.parametrize("legacy_checkpoint", [False, True])
def test_recovered_preparation_reuses_frozen_batches_after_budget_change(manuscript, monkeypatch, legacy_checkpoint):
    wb, draft = manuscript
    queue = JobQueue(wb.project)
    monkeypatch.setattr("yuecang.ai.MAX_TARGET_CHARS", 8)
    request_numbers = iter(range(100, 0, -1))
    monkeypatch.setattr("yuecang.ai.uid", lambda: f"{next(request_numbers):032x}")
    edit(wb, draft, 1, "山中的溪水安静地流着。" * 4, auto_polish=MODEL)
    preparer = queue.claim()
    prepared = dispatch(wb.project, preparer)
    with wb.project.transaction() as db:
        # Coarse clocks can give all children the same timestamp. Deliberately
        # reverse their identifiers so clock/ID order cannot equal batch order.
        db.execute("UPDATE review_requests SET created=1234")
        if legacy_checkpoint:
            db.execute("UPDATE jobs SET checkpoint=json_remove(checkpoint,'$.review_request_ids') WHERE id=?", (preparer["id"],))
    calls = install_model(monkeypatch)
    # A second worker can already deliver a child while the first worker has
    # registered the batches but has not yet finished its preparation job.
    assert queue.run_one()["state"] == "succeeded" and len(calls) == 1
    wb.project.save_settings({"ai": {"max_output_tokens": 2000}})
    with wb.project.transaction() as db:
        db.execute("UPDATE jobs SET lease_until=0 WHERE id=?", (preparer["id"],))
    recovered = queue.claim()
    assert recovered["id"] == preparer["id"] and recovered["token"] != preparer["token"]
    assert dispatch(wb.project, recovered) == prepared
    assert queue.get(preparer["id"])["checkpoint"]["review_request_ids"] == prepared["request_ids"]
    queue.finish(recovered["id"], recovered["token"], prepared)
    while queue.run_one() is not None:
        pass
    assert len(wb.state()["review_requests"]) == len(calls) == prepared["batch_count"]
    assert {r["id"] for r in wb.state()["review_requests"]} == set(prepared["request_ids"])


def test_old_provider_failure_does_not_change_retry_status(manuscript, monkeypatch):
    wb, draft = manuscript
    queue = JobQueue(wb.project)
    review = ReviewService(wb)
    edit(wb, draft, 1, "暮雨又落在灯下。", auto_polish=MODEL)
    prepared = queue.run_one()
    request_id, = prepared["result"]["request_ids"]
    sending = queue.claim()
    events_before_failure = None

    def reply(incoming):
        nonlocal events_before_failure
        queue.cancel(sending["id"])
        queue.retry(sending["id"], acknowledge_external=True)
        replacement = queue.claim()
        assert replacement["id"] == sending["id"] and replacement["token"] != sending["token"]
        # The replacement worker has begun its own authorized provider call.
        with wb.project.transaction() as db:
            db.execute("UPDATE review_requests SET status='sending' WHERE id=?", (request_id,))
        queue.mark_external_started(replacement["id"], replacement["token"])
        events_before_failure = wb.state()["event_id"]
        return httpx.Response(503)

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **options: client(transport=httpx.MockTransport(reply), **options))
    with pytest.raises(DomainError) as failed:
        review.run_http(request_id, job=sending)
    assert failed.value.code == "stale_job"
    assert review.get(request_id)["status"] == "sending"
    assert wb.state()["event_id"] == events_before_failure
