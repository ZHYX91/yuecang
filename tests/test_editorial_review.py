"""Selected corrections, authored expansion, paragraph operations and chapter coverage."""
import pytest
from fastapi.testclient import TestClient

from yuecang.api import create_app
from yuecang.ai import ReviewService
from yuecang.application.review_progress import review_progress
from yuecang.application.service import Workbench
from yuecang.jobs import JobQueue
from yuecang.storage.project import DomainError


def book(tmp_path, text):
    wb = Workbench(tmp_path / "project")
    src = tmp_path / "example.txt"
    src.write_bytes(text.encode())
    source = wb.source(wb.import_file(src)["source_id"])
    book = wb.create_book("测试稿")
    draft = wb.assemble(book["id"], [{"source_id": source["id"], "block_id": b["id"]} for b in source["blocks"]])
    return wb, ReviewService(wb), draft


def proof(request):
    source = request["payload"]["sources"][0]
    item = source["blocks"][0]
    span = item["spans"][0]
    return [{"source_id": source["id"], "block_id": item["id"], "start": span["start"], "end": span["end"]}]


def correction(target, a, b, new, evidence):
    return {"block_id": target["id"], "start": a, "end": b,
            "old_text": target["text"][a-target["start"]:b-target["start"]],
            "new_text": new, "reason": "测试建议", "evidence": evidence}


def test_scoped_unicode_accept_adjusted_and_progress(tmp_path):
    wb, review, draft = book(tmp_path, "前😀一句话，后文。")
    block = draft["revision"]["blocks"][0]
    only = [{"block_id": block["id"], "start": 2, "end": 5}]
    req = review.create(draft["revision_id"], ranges=only, mode="polish")
    target = req["payload"]["blocks"][0]
    assert target["text"] == "一句话"
    assert target["readonly_before"] == "前😀" and target["readonly_after"] == "，后文。"
    escape = correction(target, 0, 1, "X", proof(req))
    with pytest.raises(DomainError, match="范围"):
        review.receive(req["id"], {"corrections": [escape]})
    response = {"corrections": [correction(target, 2, 5, "一段话", proof(req))]}
    pid = review.receive(req["id"], response)["proposal_ids"][0]
    detail = review.detail(pid)
    assert not detail["stale"] and detail["evidence"][0]["text"] and detail["evidence"][0]["locator"]
    assert detail["context"]["old_text"] == "一句话"
    changed = review.decide(pid, "accept", replacement="一个句子")
    assert changed["revision"]["blocks"][0]["text"] == "前😀一个句子，后文。"
    assert changed["revision"]["changes"][0]["actor"] == "user-adjusted-ai"
    applied = review.detail(pid)["applied"]
    assert applied["actor"] == "user-adjusted-ai" and applied["revision_id"] == changed["revision_id"]
    assert (applied["text"], applied["start"], applied["end"]) == ("一个句子", 2, 6)
    wb.validate_revision(changed["revision"])
    item = review_progress(wb, changed["revision_id"])["chapters"][0]
    assert item["status"] == "partial"
    assert [(r["start"], r["end"]) for r in item["remaining_ranges"]] == [(0, 2), (6, 10)]


def test_expansion_marked_creative_and_evidence_free_only_in_creative_mode(tmp_path):
    wb, review, draft = book(tmp_path, "雨停了。")
    for mode in ("proofread", "expand"):
        req = review.create(draft["revision_id"], mode=mode)
        t = req["payload"]["blocks"][0]
        resp = {"corrections": [correction(t, 4, 4, "檐上还滴着水。", [])]}
        if mode == "proofread":
            with pytest.raises(DomainError, match="证据"):
                review.receive(req["id"], resp)
        else:
            p = review.receive(req["id"], resp)["proposal_ids"][0]
            assert review.detail(p)["creative"]
            result = review.decide(p, "accept")
            assert result["revision"]["changes"][0]["actor"] == "ai-creative"
            wb.validate_revision(result["revision"])


def test_join_verified_through_export_and_split(tmp_path):
    wb, review, draft = book(tmp_path, "清晨的\n\n雾散了。")
    req = review.create(draft["revision_id"], mode="repair_breaks")
    left, right = req["payload"]["blocks"]
    assert req["payload"]["joinable"] == [[left["id"], right["id"]]]
    join = {"type": "join_blocks", "block_id": left["id"], "next_block_id": right["id"],
            "separator": "", "reason": "接行", "evidence": proof(req)}
    reply = {"corrections": [], "structures": [join]}
    p = review.receive(req["id"], reply)["proposal_ids"][0]
    assert review.detail(p)["context"]["new_text"] == "清晨的雾散了。"
    result = review.decide(p, "accept")
    wb.validate_revision(result["revision"])
    assert [b["text"] for b in result["revision"]["blocks"]] == ["清晨的雾散了。"]
    from pathlib import Path
    exported = wb.export(result["revision_id"], "txt", allow_draft=True)["report"]["output_path"]
    assert Path(exported).read_text(encoding="utf-8") == "清晨的雾散了。"
    req2 = review.create(result["revision_id"], mode="repair_breaks")
    t = req2["payload"]["blocks"][0]
    split = {"type": "split_block", "block_id": t["id"], "offset": 3, "reason": "分段", "evidence": proof(req2)}
    p2 = review.receive(req2["id"], {"corrections": [], "structures": [split]})["proposal_ids"][0]
    divided = review.decide(p2, "accept")
    assert [b["text"] for b in divided["revision"]["blocks"]] == ["清晨的", "雾散了。"]
    wb.validate_revision(divided["revision"])


def test_structures_reject_crossing_selection_and_crlf(tmp_path):
    wb, review, draft = book(tmp_path, "甲\r\n乙\r\n\r\n丙")
    a, b = draft["revision"]["blocks"]
    req = review.create(draft["revision_id"], mode="repair_breaks",
                        ranges=[{"block_id": a["id"], "start": 0, "end": 4}])
    assert req["payload"]["joinable"] == []
    for op in ({"type": "join_blocks", "next_block_id": b["id"], "separator": ""},
               {"type": "split_block", "offset": 2}):
        with pytest.raises(DomainError):
            review.receive(req["id"], {"corrections": [], "structures": [
                {**op, "block_id": a["id"], "reason": "测试", "evidence": proof(req)}]})
    assert not wb.state()["proposals"]


def test_chapter_scope_local_rereview_and_stale_detail(tmp_path):
    wb, review, draft = book(tmp_path, "第一章 晨\n甲段。\n\n第二章 暮\n乙段。")
    client = TestClient(create_app(wb.project.root, start_worker=False))
    csrf = {"X-Yuecang-CSRF": client.get("/api/session").json()["csrf_token"]}
    path = "/api/revisions/" + draft["revision_id"]
    chapters = client.get(path + "/review-progress").json()["chapters"]
    assert len(chapters) == 2
    req = client.post(path + "/review", json={"chapter_id": chapters[1]["id"], "mode": "proofread"}, headers=csrf).json()
    assert [b["id"] for b in req["payload"]["blocks"]] == chapters[1]["block_ids"]
    t = req["payload"]["blocks"][-1]
    pid = review.receive(req["id"], {"corrections":[correction(t, 0, 1, "丙", proof(req))]})["proposal_ids"][0]
    assert client.get("/api/proposals/" + pid + "/detail").json()["context"]["old_text"] == "乙"
    edited = wb.edit(draft["branch_id"], draft["revision_id"], [{"block_id": t["id"], "start": 0,"end": 1,"text": "节"}])
    assert review.detail(pid)["stale"]
    data = review_progress(wb, edited["revision_id"])
    c1,c2 = data["chapters"]
    assert c1["status"] == "unreviewed" and c2["status"] == "stale"
    assert c2["remaining_ranges"] == [{"block_id": edited["revision"]["blocks"][-1]["id"], "start":0, "end":1}]
    review.decide(pid, "reject")
    again = review.create(edited["revision_id"], ranges=c2["remaining_ranges"])
    review.receive(again["id"], {"corrections": []})
    assert review_progress(wb, edited["revision_id"])["chapters"][1]["status"] == "complete"


def test_http_review_progress_follows_cancelled_delivery_and_explicit_retry(tmp_path):
    wb, review, draft = book(tmp_path, "合成送审文字")
    wb.project.save_settings({"ai": {"endpoint": "http://127.0.0.1:1/model", "model": "synthetic"}})
    request = review.create(draft["revision_id"], provider="http")
    request_path = "/api/review-requests/" + request["id"]
    revision_path = "/api/revisions/" + draft["revision_id"] + "/review-progress"
    queue = JobQueue(wb.project)
    app = create_app(wb.project.root, start_worker=False)
    with TestClient(app) as client:
        csrf = {"X-Yuecang-CSRF": client.get("/api/session").json()["csrf_token"]}

        def get(path):
            response = client.get(path)
            response.raise_for_status()
            return response.json()

        assert get(request_path)["delivery_status"] == "unqueued"
        cursor = get("/api/workspace-state")["event_id"]
        job = queue.enqueue("review", {"request_id": request["id"]})
        job_path = "/api/jobs/" + job["id"]
        assert get(request_path)["delivery_status"] == "queued"
        assert get(revision_path)["chapters"][0]["status"] == "waiting"
        assert "review_requests" in get(f"/api/workspace-state?after={cursor}")["versions"]
        reply = {"corrections": []}
        assert client.post(request_path + "/response", headers=csrf, json=reply).json()["error"]["code"] == "review_delivery"

        running = queue.claim()
        queue.mark_external_started(job["id"], running["token"])
        cursor = get("/api/workspace-state")["event_id"]
        queue.cancel(job["id"])
        detail = get(request_path)
        assert detail["delivery_status"] == "cancelled"
        assert detail["job"] == {"id": job["id"], "state": "cancelled", "error": "external_outcome_unknown"}
        chapter = get(revision_path)["chapters"][0]
        assert chapter["status"] == "needs_attention" and chapter["pending_request_id"] == request["id"]
        assert "review_requests" in get(f"/api/workspace-state?after={cursor}")["versions"]
        rejected = client.post(job_path + "/retry", headers=csrf)
        assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "job_external_unknown"
        retried = client.post(job_path + "/retry", headers=csrf, json={"acknowledge_external": True})
        assert retried.status_code == 200, retried.text()
        assert get(request_path)["delivery_status"] == "queued"
        assert client.post(request_path + "/response", headers=csrf, json=reply).status_code == 409
        running = queue.claim()
        queue.mark_external_started(job["id"], running["token"])
        queue.fail(job["id"], running["token"])
        assert get(request_path)["can_recover_response"] is True
        recovered = client.post(request_path + "/response", headers=csrf, json=reply)
        assert recovered.status_code == 200, recovered.text()
        assert get(request_path)["delivery_status"] == "completed"
        assert get(job_path)["state"] == "succeeded"
        assert get(revision_path)["chapters"][0]["status"] == "complete"
        repeated = client.post(request_path + "/response", headers=csrf, json=reply)
        assert repeated.is_success and repeated.json()["duplicate"]


def test_independent_ai_joins_and_pending_request_selection(tmp_path):
    wb, review, draft = book(tmp_path, "甲\n\n乙\n\n丙\n\n丁")
    req = review.create(draft["revision_id"], mode="repair_breaks")
    a,b,c,d = req["payload"]["blocks"]
    operations = [{"type":"join_blocks", "block_id": x["id"], "next_block_id": y["id"],
                   "separator":"", "reason":"接行", "evidence":proof(req)} for x,y in ((a,b),(c,d))]
    p,q = review.receive(req["id"], {"corrections": [], "structures": operations})["proposal_ids"]
    first = review.decide(p, "accept", separator=" ")
    saved_change = first["revision"]["changes"][0]
    assert saved_change["actor"] == "user-adjusted-ai" and saved_change["payload"]["separator"] == " "
    assert saved_change["payload"]["evidence"] and review.detail(p)["proposal"]["operations"][0]["separator"] == ""
    assert review.detail(p)["applied"]["separator"] == " "
    context = review.detail(p)["context"]
    assert (context["join_left"], context["join_right"]) == ("甲", "乙\n\n")
    assert not review.detail(q)["stale"]
    chapter = review_progress(wb, first["revision_id"])["chapters"][0]
    assert chapter["pending_proposal_ids"] == [q] and chapter["pending_request_id"] == req["id"]
    last = review.decide(q, "accept")
    assert [b["text"].strip() for b in last["revision"]["blocks"]] == ["甲 乙", "丙丁"]


def test_multiple_literal_matches_review_only_changed_ranges(tmp_path):
    from yuecang.application.find_replace import replace_matches
    wb, review, draft = book(tmp_path, "这是个错字，还有个错字。")
    req = review.create(draft["revision_id"])
    review.receive(req["id"], {"corrections": []})
    t = req["payload"]["blocks"][0]
    result = replace_matches(wb, draft["branch_id"], draft["revision_id"], "错", "待查",
                             [{"block_id": t["id"], "start":i} for i in (3, 9)])
    chapter = review_progress(wb, result["revision_id"])["chapters"][0]
    assert chapter["status"] == "stale"
    assert [(r["start"],r["end"]) for r in chapter["remaining_ranges"]] == [(3,5), (10,12)]


def test_split_cannot_consume_newline_outside_selected_range(tmp_path):
    wb, review, draft = book(tmp_path, "甲\r\n乙")
    b = draft["revision"]["blocks"][0]
    req = review.create(draft["revision_id"], ranges=[{"block_id": b["id"], "start": 3, "end": 4}], mode="repair_breaks")
    split = {"type": "split_block", "block_id": b["id"], "offset": 3, "reason": "拆段", "evidence": proof(req)}
    with pytest.raises(DomainError, match="选区"):
        review.receive(req["id"], {"corrections": [], "structures": [split]})


def test_untouched_chapter_keeps_waiting_then_applicable_proposal(tmp_path):
    wb, review, draft = book(tmp_path, "第一章 晨\n风。\n\n第二章 暮\n今晚下雨。")
    req = review.create(draft["revision_id"])
    target = req["payload"]["blocks"][-1]
    changed = wb.edit(draft["branch_id"], draft["revision_id"], [
        {"block_id": req["payload"]["blocks"][1]["id"], "start": 0, "end": 1, "text": "冷风"}])
    chapter = review_progress(wb, changed["revision_id"])["chapters"][1]
    assert chapter["status"] == "waiting" and chapter["pending_request_id"] == req["id"]
    pid = review.receive(req["id"], {"corrections": [correction(target, 3, 4, "雪", proof(req))]})["proposal_ids"][0]
    chapter = review_progress(wb, changed["revision_id"])["chapters"][1]
    assert chapter["pending_proposal_ids"] == [pid] and not chapter["remaining_ranges"]
    assert not review.detail(pid)["stale"]
    final = review.decide(pid, "accept")
    assert final["revision"]["blocks"][-1]["text"] == "今晚下雪。"
    assert review_progress(wb, final["revision_id"])["chapters"][1]["status"] == "complete"


def test_removed_block_keeps_frozen_high_risk_proposal_accessible(tmp_path):
    wb, review, draft = book(tmp_path, "保留段。\n\n共有2处。")
    req = review.create(draft["revision_id"])
    body = req["payload"]["blocks"][-1]
    pid = review.receive(req["id"], {"corrections": [correction(body, 2, 3, "3", proof(req))]})["proposal_ids"][0]
    result = wb.edit_structure(draft["branch_id"], draft["revision_id"], {"type": "remove_block", "block_id": body["id"]})
    progress = review_progress(wb, result["revision_id"])
    assert progress["chapters"][0]["status"] == "complete"
    assert progress["removed_pending"] == [{"proposal_id": pid, "request_id": req["id"],
            "revision_id": draft["revision_id"], "reason": "测试建议", "risk": "high"}]
    with pytest.raises(DomainError, match="高风险"):
        wb.finalize(result["revision_id"])
    assert review.detail(pid)["stale"]
    review.decide(pid, "reject")
    assert not review_progress(wb, result["revision_id"])["removed_pending"]
    assert wb.finalize(result["revision_id"])["status"] == "final"


def test_ai_review_points_to_protected_spelling_in_frozen_original(tmp_path):
    from yuecang.application.editorial_checks import add_term, remove_term

    wb, review, draft = book(tmp_path, "😀通塟名。")
    base, branch = draft["revision_id"], draft["branch_id"]
    req = review.create(base, mode="proofread")
    target = req["payload"]["blocks"][0]
    response = {"corrections":[correction(target, 2, 3, "葬", proof(req))]}
    pid = review.receive(req["id"], response)["proposal_ids"][0]
    assert review.detail(pid)["protected_spellings"] == []
    saved = add_term(wb, branch, base, "通塟名")
    assert review.detail(pid)["protected_spellings"] == ["通塟名"]
    assert wb.state()["term_generation"] == 1
    remove_term(wb, branch, base, saved["id"])
    assert review.detail(pid)["protected_spellings"] == []
    assert wb.revision(base)["blocks"][0]["text"] == "😀通塟名。"


@pytest.mark.parametrize(("mode", "start", "end", "replacement"), [
    ("polish", 1, 4, "细雨"), ("condense", 4, 7, ""), ("polish", 8, 8, "！")
])
def test_saved_writing_supplies_evidence_without_sending_book_sources(tmp_path, monkeypatch, mode, start, end, replacement):
    from yuecang.application.source_witnesses import source_anchors
    from yuecang.storage.project import digest

    wb, review, imported = book(tmp_path, "不应随创作稿送出的参考资料。")
    created = wb.create_original(book_id=imported["revision"]["book_id"])
    original = "😀毛毛雨慢慢地落"
    saved = wb.edit_structure(created["branch_id"], created["revision_id"],
                              {"type": "insert_block", "before_block_id": None, "text": original})
    block, = saved["revision"]["blocks"]

    def unexpected_sources(*args):
        pytest.fail("An original writing request must not read any book source")

    monkeypatch.setattr(review.evidence_cache, "get", unexpected_sources)
    req = review.create(saved["revision_id"], mode=mode, ranges=[{"block_id": block["id"], "start": 1, "end": 8}])
    payload = req["payload"]
    assert payload["sources"] == [] and payload["metadata"] == {}
    target, = payload["blocks"]
    assert target["readonly_before"] == "😀" and target["text"] == original[1:]
    corrected = correction(target, start, end, replacement, [])
    pid, = review.receive(req["id"], {"corrections": [corrected]})["proposal_ids"]
    detail = review.detail(pid)
    a, b = (7, 8) if start == end else (start, end)
    basis = {"revision_id": saved["revision_id"], "block_id": block["id"], "start": a, "end": b,
             "text_sha256": digest(original[a:b].encode())}
    op, = detail["proposal"]["operations"]
    assert detail["manuscript_basis"] == {**basis, "text": original[a:b]}
    assert op["review_mode"] == mode and not detail["creative"] and detail["evidence"] == []
    accepted = review.decide(pid, "accept")["revision"]
    updated, = accepted["blocks"]
    assert updated["text"] == original[:start] + replacement + original[end:]
    change, = accepted["changes"]
    assert change["actor"] == "ai-approved" and change["payload"]["manuscript_basis"] == basis
    if replacement:
        edge, = (edge for edge in updated["provenance"] if edge["kind"] == "edit")
        assert edge["manuscript_basis"] == basis and edge["evidence"] == []
    assert source_anchors(wb, accepted["id"], updated["id"]) == []
    wb.validate_revision(accepted)


def test_manuscript_only_edits_cannot_introduce_quantities_or_forge_evidence(tmp_path):
    wb, review, draft = book(tmp_path, "😀气温3.5度，雨水很多。")
    base = draft["revision_id"]
    req = review.create(base, mode="polish", ranges=[
        {"block_id": draft["revision"]["blocks"][0]["id"], "start": 4, "end": 11}])
    target, = req["payload"]["blocks"]
    # Removing a decimal point changes the value even though the edit contains no digits.
    fix = correction(target, 4, 5, "", [])
    with pytest.raises(DomainError, match="数值"):
        review.receive(req["id"], {"corrections": [fix]})
    same_text = correction(target, 7, 8, "。", [])
    with pytest.raises(DomainError, match="字段"):
        review.receive(req["id"], {"corrections": [{**same_text, "manuscript_basis": {}}]})
    with pytest.raises(DomainError, match="来源范围"):
        review.receive(req["id"], {"corrections": [{**same_text, "evidence": [
            {"source_id": "fake", "block_id": "fake", "start": 0, "end": 1}]}]})
    # Legacy assembled books can use the submitted passage for wording; numeric corrections
    # remain available if the request supplies a valid external witness.
    pid, = review.receive(req["id"], {"corrections": [same_text]})["proposal_ids"]
    assert review.detail(pid)["manuscript_basis"]["text"] == "，"
    sourced = review.create(base, mode="polish")
    full, = sourced["payload"]["blocks"]
    numeric = correction(full, 4, 5, "", proof(sourced))
    pid, = review.receive(sourced["id"], {"corrections": [numeric]})["proposal_ids"]
    detail = review.detail(pid)
    assert detail["evidence"] and detail["manuscript_basis"]["text"] == "." and detail["proposal"]["risk"] == "high"


def test_old_frozen_style_requests_keep_their_original_evidence_policy(tmp_path, monkeypatch):
    wb, review, draft = book(tmp_path, "雨一直一直在下。")
    req = review.create(draft["revision_id"], mode="condense")
    legacy = dict(req["payload"], schema_version=3)
    legacy.pop("evidence_policy")
    monkeypatch.setattr(review, "get", lambda _: {**req, "payload": legacy})
    target, = legacy["blocks"]
    with pytest.raises(DomainError, match="证据"):
        review.receive(req["id"], {"corrections": [correction(target, 3, 5, "", [])]})


@pytest.mark.parametrize(("original", "formatted", "unit_changed", "quantity_changed"), [
    ("记录值为3.5mg。", "记录值为3.5 mg。", "记录值为3.5 kg。", "记录值为35 mg。"),
    ("比例为50 %。", "比例为50%。", "比例为50‰。", "比例为500%。"),
])
def test_style_can_format_number_unit_spacing_without_changing_quantity(tmp_path, original, formatted, unit_changed, quantity_changed):
    wb, review, draft = book(tmp_path, original)
    req = review.create(draft["revision_id"], mode="polish")
    target, = req["payload"]["blocks"]
    for altered in (unit_changed, quantity_changed):
        with pytest.raises(DomainError, match="数值"):
            review.receive(req["id"], {"corrections": [correction(target, 0, len(original), altered, [])]})
    pid, = review.receive(req["id"], {"corrections": [correction(target, 0, len(original), formatted, [])]})["proposal_ids"]
    saved = review.decide(pid, "accept")["revision"]
    assert saved["blocks"][0]["text"] == formatted
    assert saved["changes"][0]["payload"]["manuscript_basis"]["revision_id"] == draft["revision_id"]
    wb.validate_revision(saved)
