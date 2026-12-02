"""Exercise original writing and background polish in a fresh, running test project."""
import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Event, Thread
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


FIRST = "他走得很快，很快就到了门口。"
SECOND = "夜里，屋檐上的雨还在落。"
OLD = "走得很快，很快就到了"
NEW = "快步走到"


@contextmanager
def local_model():
    first_received, release_first, second_received = Event(), Event(), Event()
    payloads = []

    class Provider(BaseHTTPRequestHandler):
        def do_POST(self):
            envelope = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert self.path == "/v1/chat/completions" and envelope["model"] == "synthetic-writing"
            assert self.headers.get("Idempotency-Key") and self.headers.get("Authorization") is None
            payload = json.loads(envelope["messages"][-1]["content"])
            payloads.append(payload)
            block, = payload["blocks"]
            assert payload["trigger"] == "writing" and payload["mode"] == "polish"
            assert payload["sources"] == [] and payload["metadata"] == {}
            if block["text"] == FIRST:
                first_received.set()
                assert release_first.wait(45), "The author should be able to save the next paragraph while waiting."
                suggestions = [(OLD, NEW, "删去重复的措辞。")]
            elif block["text"] == SECOND:
                suggestions = [("屋檐上", "檐上", "精简措辞。"), ("还在落", "落个不停", "调整节奏。")]
                second_received.set()
            else:
                raise AssertionError("Only the author's newly saved paragraph should be submitted.")
            corrections = []
            for old, new, reason in suggestions:
                start = block["start"] + block["text"].index(old)
                corrections.append({"block_id": block["id"], "start": start, "end": start + len(old),
                                    "old_text": old, "new_text": new, "reason": reason, "evidence": []})
            result = json.dumps({"corrections": corrections, "observations": []}, ensure_ascii=False)
            data = json.dumps({"choices": [{"message": {"content": result}}]}, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield (f"http://127.0.0.1:{server.server_port}/v1/chat/completions", payloads,
                   first_received, release_first, second_received)
        finally:
            release_first.set()
            server.shutdown()
            thread.join()


def exercise(page, base, model):
    endpoint, payloads, first_received, release_first, second_received = model
    page_errors = []
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    client = page.context.request
    assert client.get(base + "/api/session").ok
    page.goto(base, wait_until="domcontentloaded", timeout=60000)

    def get(path, *, params=None):
        response = client.get(base + path, params=params)
        assert response.ok, response.text()
        return response.json()

    def count(collection, **filters):
        return get(f"/api/{collection}", params={"limit": 1, **filters})["total"]

    def clicked_post(button, path):
        with page.expect_response(lambda r: r.request.method == "POST" and urlsplit(r.url).path == path) as result:
            button.click()
        response = result.value
        assert response.ok, response.text()
        return response.json()

    def navigate(name):
        page.get_by_role("navigation", name="工作台导航").get_by_role("link", name=name, exact=True).click()

    # This acceptance test owns its disposable provider settings and manuscript.
    assert count("books") == 0, "Use a fresh test project."
    navigate("项目设置")
    page.get_by_label("服务地址", exact=True).fill(endpoint)
    page.get_by_label("模型名称", exact=True).fill("synthetic-writing")
    clicked_post(page.get_by_role("button", name="保存模型设置"), "/api/settings")
    navigate("图书与版本")
    page.get_by_role("button", name="新建原创稿", exact=True).click()
    page.get_by_label("书名", exact=True).fill("雨声")
    page.get_by_label("作者", exact=True).fill("合成作者")
    book = clicked_post(page.get_by_role("button", name="开始写作"), "/api/originals")
    branch = "/api/branches/" + book["branch_id"]

    def head():
        return get("/api/revisions/" + get(branch)["head_revision_id"])

    root = head()
    assert root["metadata"]["writing_mode"] == "original" and root["blocks"] == []
    switch = page.get_by_role("checkbox", name="边写边润色", exact=True)
    expect(switch).not_to_be_checked()
    switch.check()
    first_input = page.get_by_label("第一个正文块", exact=True)
    first_input.fill(FIRST)
    assert count("jobs") == count("review_requests") == 0 and not payloads
    first = clicked_post(page.get_by_role("button", name="添加正文块"), branch + "/structure")
    assert first_received.wait(30), "The provider did not receive the saved paragraph."

    append = page.get_by_role("textbox", name="写下一段", exact=True)
    page.get_by_role("button", name="继续写作", exact=True).click()
    expect(append).to_be_focused()
    append.fill(SECOND)
    second = clicked_post(page.get_by_role("button", name="保存新段落"), branch + "/structure")
    assert first["revision_id"] != second["revision_id"]
    assert [b["text"] for b in head()["blocks"]] == [FIRST, SECOND]
    assert payloads[0]["revision_id"] == first["revision_id"]
    unsaved = "手边的这段文字尚未保存。"
    append.fill(unsaved)
    release_first.set()

    row = page.get_by_role("article").filter(has=page.get_by_label("编辑第 1 块", exact=True))
    expect(row).to_contain_text("作者自写 · 合成作者")
    suggestion = row.get_by_label("段落润色建议", exact=True)
    expect(suggestion).to_contain_text(OLD, timeout=40000)
    expect(suggestion).to_contain_text(NEW)
    expect(page.get_by_label("编辑第 1 块", exact=True)).to_have_value(FIRST)
    expect(page.get_by_label("编辑第 2 块", exact=True)).to_have_value(SECOND)
    expect(append).to_have_value(unsaved)
    accept = suggestion.get_by_role("button", name="采纳", exact=True)
    expect(accept).to_be_disabled()
    append.fill("")
    assert second_received.wait(30), "The second save should submit only the second paragraph."
    def proposal_for(revision_id, old):
        proposals = get("/api/proposals", params={"search": revision_id, "limit": 3})
        assert proposals["next_offset"] is None, proposals
        proposal, = (item for item in proposals["items"]
                     if item["revision_id"] == revision_id and item["operations"][0]["old_text"] == old)
        return proposal

    proposal = proposal_for(first["revision_id"], OLD)
    assert proposal["revision_id"] == first["revision_id"] and proposal["state"] == "pending"
    clicked_post(accept, f"/api/proposals/{proposal['id']}/decide")
    polished = FIRST.replace(OLD, NEW)
    expect(page.get_by_label("编辑第 1 块", exact=True)).to_have_value(polished)
    expect(suggestion).to_have_count(0)
    accepted = head()
    assert accepted["parent_id"] == second["revision_id"]
    assert [b["text"] for b in accepted["blocks"]] == [polished, SECOND]
    assert get("/api/revisions/" + first["revision_id"])["blocks"][0]["text"] == FIRST
    basis = accepted["changes"][0]["payload"]["manuscript_basis"]
    assert basis["revision_id"] == first["revision_id"] and basis["block_id"] == payloads[0]["blocks"][0]["id"]

    def timeline():
        page.get_by_role("button", name="修订时间线", exact=True).click()
        panel = page.get_by_role("dialog", name="修订时间线")
        expect(panel).to_be_visible()
        return panel

    panel = timeline()
    panel.get_by_role("navigation", name="修订记录").get_by_role("button", name="采纳 AI 建议").click()
    panel.get_by_role("button", name="查看第 1 块差异", exact=True).click()
    expect(panel.get_by_label("文字差异")).to_contain_text(NEW)
    page.keyboard.press("Escape")
    expect(panel).not_to_be_visible()
    expect(page.get_by_role("button", name="修订时间线", exact=True)).to_be_focused()

    # New text before both reviewed spans moves the ranges by Unicode code points.
    switch.uncheck()
    second_input = page.get_by_label("编辑第 2 块", exact=True)
    second_row = page.get_by_role("article").filter(has=second_input)
    location = second_row.get_by_label("段落润色建议").filter(has_text="精简措辞")
    rhythm = second_row.get_by_label("段落润色建议").filter(has_text="调整节奏")
    expect(location).to_be_visible()
    expect(rhythm).to_be_visible()
    prefix = "🌧那天，"
    second_input.fill(prefix + SECOND)
    clicked_post(page.get_by_role("button", name="保存修改", exact=False), branch + "/edits")
    expect(second_input).to_have_value(prefix + SECOND)
    location.get_by_role("button", name="调整后采纳").click()
    replacement = location.get_by_role("textbox", name="调整建议文字")
    replacement.fill("院檐上")
    expect(page.get_by_role("button", name="保存修改", exact=False)).to_be_disabled()
    expect(page.get_by_label("查看修订", exact=True)).to_be_disabled()
    expect(rhythm.get_by_role("button", name="采纳", exact=True)).to_be_disabled()
    # Reading another paragraph may unmount the edited suggestion card. Its
    # replacement remains available, and returning restores the same draft.
    reading = page.get_by_role("navigation", name="整理稿阅读导航")
    reading.get_by_role("button", name="对照原件", exact=True).click()
    reading.get_by_role("button", name="上一块", exact=True).click()
    held = page.get_by_label("保留的建议调整", exact=True)
    expect(held.get_by_role("textbox", name="调整建议文字")).to_have_value("院檐上")
    held.get_by_role("button", name="定位对应段落", exact=True).click()
    expect(held).to_have_count(0)
    expect(replacement).to_have_value("院檐上")
    reading.get_by_role("button", name="收起原件对照", exact=True).click()
    location_id = proposal_for(second["revision_id"], "屋檐上")["id"]
    clicked_post(location.get_by_role("button", name="保存并采纳"), f"/api/proposals/{location_id}/decide")
    adjusted = head()
    expect(second_input).to_have_value(prefix + SECOND.replace("屋檐上", "院檐上"))
    assert adjusted["changes"][0]["actor"] == "user-adjusted-ai"
    assert adjusted["changes"][0]["payload"]["manuscript_basis"]["revision_id"] == second["revision_id"]

    # Another window edits the proposal's original sentence while a replacement
    # is being drafted here. Keep the draft available until it is discarded.
    rhythm.get_by_role("button", name="调整后采纳").click()
    rhythm.get_by_role("textbox", name="调整建议文字").fill("缓缓地落")
    new_second = prefix + SECOND.replace("屋檐上", "院檐上").replace("还在落", "停了")
    other_writer = page.context.browser.new_context()
    try:
        remote = other_writer.request
        headers = {"X-Yuecang-CSRF": remote.get(base + "/api/session").json()["csrf_token"]}
        current = head()
        response = remote.post(base + branch + "/edits", headers=headers, data={
            "expected_revision_id": current["id"], "operations": [{"block_id": current["blocks"][1]["id"], "text": new_second}]})
        assert response.ok, response.text()
        expect(held.get_by_role("textbox", name="调整建议文字")).to_have_value("缓缓地落", timeout=20000)
        expect(page.get_by_role("button", name="查看当前稿", exact=True)).to_be_disabled()
        expect(held.get_by_role("button", name="保存并采纳")).to_be_disabled()
        held.get_by_role("button", name="取消调整", exact=True).click()
        page.get_by_role("button", name="查看当前稿", exact=True).click()
    finally:
        other_writer.close()
    expect(rhythm).to_contain_text("原句已改变")
    expect(rhythm.get_by_role("button", name="采纳", exact=True)).to_be_disabled()
    before_reject = head()["id"]
    rejected_id = proposal_for(second["revision_id"], "还在落")["id"]
    clicked_post(rhythm.get_by_role("button", name="驳回"), f"/api/proposals/{rejected_id}/decide")
    expect(rhythm).to_have_count(0)
    assert head()["id"] == before_reject and proposal_for(second["revision_id"], "还在落")["state"] == "rejected"

    third = "他把门推开。"
    append.fill(third)
    clicked_post(page.get_by_role("button", name="保存新段落"), branch + "/structure")
    expect(page.get_by_label("编辑第 3 块", exact=True)).to_have_value(third)
    assert count("jobs", kind="writing_polish") == 2
    assert count("review_requests") == len(payloads) == 2
    assert count("sources") == 0 and not page_errors

    # Reconfiguring the service while typing must revoke automatic sends to the new model.
    page.get_by_role("button", name="AI 校订", exact=True).click()
    page.get_by_label("审阅方式", exact=True).select_option("http")
    create_review = page.get_by_role("button", name="创建审阅请求", exact=True)
    expect(create_review).to_be_enabled()
    settings_headers = {"X-Yuecang-CSRF": get("/api/session")["csrf_token"]}
    response = client.post(base + "/api/settings", headers=settings_headers, data={"ai": {"model": "updated-during-review"}})
    assert response.ok, response.text()
    expect(create_review).to_be_disabled(timeout=20000)
    page.get_by_role("button", name="使用", exact=False).filter(has_text="updated-during-review").click()
    expect(create_review).to_be_enabled()
    page.locator(".review-request-form").get_by_role("button", name="取消", exact=True).click()
    switch.check()
    local_only = "作者保留在本页的另一段草稿。"
    append.fill(local_only)
    navigate("项目设置")
    page.get_by_label("模型名称", exact=True).fill("another-model")
    clicked_post(page.get_by_role("button", name="保存模型设置"), "/api/settings")
    navigate("整理工作台")
    expect(switch).not_to_be_checked()
    expect(append).to_have_value(local_only)

    # A second browser saves to the same branch. Keep a copy of the old draft
    # while opening the branch head, including a failed local backup and retry.
    other = page.context.browser.new_context()
    try:
        other_page = other.new_page()
        other_page.goto(base, wait_until="domcontentloaded", timeout=60000)
        nav = other_page.get_by_role("navigation", name="工作台导航")
        nav.get_by_role("link", name="图书与版本", exact=True).click()
        other_page.locator(".book-card").filter(has_text="雨声").click()
        other_page.locator(".branch-row").first.click()
        other_page.get_by_role("textbox", name="写下一段").fill("另一窗口保存的段落。")
        other_page.get_by_role("button", name="保存新段落").click()
        expect(other_page.get_by_label("编辑第 4 块", exact=True)).to_have_value("另一窗口保存的段落。")
        expect(page.get_by_role("button", name="查看当前稿")).to_be_disabled(timeout=20000)
        expect(page.get_by_role("button", name="在时间线中恢复")).to_be_disabled()
        expect(append).to_have_value(local_only)
        expect(page.get_by_role("button", name="保存新段落")).to_be_disabled()
        with page.expect_popup() as popup:
            page.evaluate("url => { window.open(url, '_blank'); }", base)
        stale = popup.value
        try:
            stale.wait_for_load_state("domcontentloaded")
            stale.get_by_role("navigation", name="工作台导航").get_by_role("link", name="图书与版本", exact=True).click()
            stale.locator(".book-card").filter(has_text="雨声").click()
            stale.locator(".branch-row").first.click()
            offer = stale.get_by_role("region", name="可恢复的本地草稿")
            expect(offer).to_contain_text("基于旧版本")
            expect(offer.get_by_role("button", name="恢复草稿", exact=True)).to_have_count(0)
            offer.get_by_text("查看并复制草稿文字", exact=True).click()
            expect(offer.get_by_role("textbox", name="待新增正文")).to_have_value(local_only)
        finally:
            stale.close()
        keep = page.get_by_role("button", name="保留草稿，打开新稿", exact=True)
        page.evaluate("""() => {
            window.originalSave = Storage.prototype.setItem;
            Storage.prototype.setItem = function(key, value) {
                if (key.startsWith('yuecang:draft:')) throw new DOMException('synthetic', 'QuotaExceededError');
                return window.originalSave.call(this, key, value);
            };
        }""")
        keep.click()
        expect(page.get_by_text("此浏览器无法更新本地草稿", exact=False)).to_be_visible()
        expect(append).to_have_value(local_only)
        page.evaluate("""() => {
            Storage.prototype.setItem = window.originalSave;
            delete window.originalSave;
        }""")
        keep.click()
        expect(page.get_by_label("编辑第 4 块", exact=True)).to_have_value("另一窗口保存的段落。")
        offer = page.get_by_role("region", name="可恢复的本地草稿")
        offer.get_by_text("查看并复制草稿文字", exact=True).click()
        expect(offer.get_by_role("textbox", name="待新增正文")).to_have_value(local_only)
        offer.get_by_role("button", name="丢弃此草稿", exact=True).click()
        offer.get_by_role("button", name="确认丢弃", exact=True).click()
        expect(offer).to_have_count(0)
        assert count("review_requests") == len(payloads) == 2
    finally:
        other.close()

    # The thirteenth paragraph crosses a page boundary. Appending should reveal
    # it even when a different paragraph was the last saved reading position.
    for number in range(5, 14):
        text = f"作者写下的第 {number} 段。"
        append.fill(text)
        clicked_post(page.get_by_role("button", name="保存新段落"), branch + "/structure")
        expect(page.get_by_label(f"编辑第 {number} 块", exact=True)).to_have_value(text)
    expect(page.get_by_role("navigation", name="整理稿阅读导航")).to_contain_text("13 / 13")
    assert len(head()["blocks"]) == 13 and not page_errors

    # A page read failure must leave visible edits and their save/discard controls available.
    last_field = page.get_by_label("编辑第 13 块", exact=True)
    last_field.fill("分页暂时不可用时保留的草稿。")

    def fail_previous(route):
        url = urlsplit(route.request.url)
        if url.path.endswith("/blocks") and "offset=0" in url.query:
            route.fulfill(status=503, json={"error": {"message": "合成分页读取失败"}})
        else:
            route.continue_()

    page.route("**/api/revisions/**", fail_previous)
    page.locator(".revision-editor > .pager").get_by_role("button", name="上一页", exact=True).click()
    expect(page.get_by_text("合成分页读取失败", exact=True)).to_be_visible()
    expect(last_field).to_have_value("分页暂时不可用时保留的草稿。")
    expect(page.get_by_role("button", name="保存修改", exact=False)).to_be_enabled()
    page.unroute("**/api/revisions/**", fail_previous)
    page.get_by_role("button", name="重试加载内容", exact=True).click()
    expect(page.get_by_label("编辑第 1 块", exact=True)).to_be_visible()
    page.locator(".revision-editor > .pager").get_by_role("button", name="下一页", exact=True).click()
    expect(last_field).to_have_value("分页暂时不可用时保留的草稿。")
    page.get_by_role("button", name="放弃本次修改", exact=True).click()
    expect(last_field).to_have_value(head()["blocks"][-1]["text"])

    # An edited suggestion survives a manuscript page change and also a remote
    # dismissal of that proposal. The author can still copy or discard the draft.
    current = head()
    target = current["blocks"][0]
    headers = {"X-Yuecang-CSRF": get("/api/session")["csrf_token"]}
    response = client.post(base + "/api/revisions/" + current["id"] + "/review", headers=headers, data={
        "provider": "offline", "mode": "polish", "branch_id": book["branch_id"],
        "ranges": [{"block_id": target["id"], "start": 0, "end": len(target["text"])}]})
    assert response.ok, response.text()
    request = response.json()
    start = target["text"].index("门口")
    response = client.post(base + "/api/review-requests/" + request["id"] + "/response", headers=headers, data={
        "corrections": [{"block_id": target["id"], "start": start, "end": start + 2, "old_text": "门口",
                         "new_text": "门前", "reason": "门口措辞", "evidence": []},
                        {"block_id": target["id"], "start": 0, "end": 1, "old_text": "他",
                         "new_text": "他便", "reason": "连接措辞", "evidence": []}]})
    assert response.ok, response.text()
    page.locator(".revision-editor > .pager").get_by_role("button", name="上一页", exact=True).click()
    wording = row.get_by_label("段落润色建议", exact=True).filter(has_text="门口措辞")
    expect(wording).to_be_visible()
    wording.get_by_role("button", name="调整后采纳").click()
    wording.get_by_role("textbox", name="调整建议文字").fill("门边")
    other_wording = row.get_by_label("段落润色建议", exact=True).filter(has_text="连接措辞")
    other_id = proposal_for(current["id"], "他")["id"]
    clicked_post(other_wording.get_by_role("button", name="驳回"), f"/api/proposals/{other_id}/decide")
    expect(wording.get_by_role("textbox", name="调整建议文字")).to_have_value("门边")
    page.locator(".revision-editor > .pager").get_by_role("button", name="下一页", exact=True).click()
    expect(held.get_by_role("textbox", name="调整建议文字")).to_have_value("门边")
    proposal_id = proposal_for(current["id"], "门口")["id"]
    response = client.post(base + "/api/proposals/" + proposal_id + "/decide", headers=headers, data={"decision": "reject"})
    assert response.ok, response.text()
    page.locator(".revision-editor > .pager").get_by_role("button", name="上一页", exact=True).click()
    expect(held.get_by_role("textbox", name="调整建议文字")).to_have_value("门边")
    expect(page.get_by_label("查看修订", exact=True)).to_be_disabled()
    held.get_by_role("button", name="取消调整", exact=True).click()
    expect(held).to_have_count(0)
    expect(page.get_by_label("查看修订", exact=True)).to_be_enabled()
    assert not page_errors

    bookmark = head()
    page.get_by_text("检查点与单块恢复", exact=True).click()
    page.get_by_label("检查点名称").fill("十三段完稿")
    clicked_post(page.get_by_role("button", name="保存检查点", exact=True), branch + "/checkpoints")
    field = page.get_by_label("编辑第 1 块", exact=True)
    unsaved = bookmark["blocks"][0]["text"] + "\n浏览器恢复的草稿。"
    field.fill(unsaved)
    page.wait_for_function("(text) => Object.keys(localStorage).some(key => key.startsWith('yuecang:draft:') && localStorage[key].includes(text))", arg="浏览器恢复的草稿。")
    page.once("dialog", lambda dialog: dialog.accept())
    page.reload(wait_until="domcontentloaded")
    navigate("图书与版本")
    page.locator(".book-card").filter(has_text="雨声").click()
    page.locator(".branch-row").first.click()
    field.fill("一段输入后立即删掉的临时文字")
    field.fill(bookmark["blocks"][0]["text"])
    page.get_by_role("button", name="恢复草稿", exact=True).click()
    expect(field).to_have_value(unsaved)
    page.evaluate("window.dispatchEvent(new Event('pagehide'))")
    assert page.evaluate("""text => Object.keys(localStorage).filter(
        key => key.startsWith('yuecang:draft:') && localStorage[key].includes(text)).length
        """, "浏览器恢复的草稿。") == 2
    assert head()["id"] == bookmark["id"] and len(payloads) == 2
    with page.expect_response(lambda r: r.request.method == "POST" and urlsplit(r.url).path == branch + "/edits") as saved:
        field.press("Control+s")
    assert saved.value.ok, saved.value.text()
    expect(page.get_by_role("button", name="恢复草稿", exact=True)).to_have_count(0)
    with_draft = saved.value.json()["revision_id"]
    panel = timeline()
    panel.get_by_role("button", name="查看第 1 块差异", exact=True).click()
    expect(panel.get_by_label("文字差异")).to_contain_text("浏览器恢复的草稿。")
    panel.get_by_role("button", name="仅恢复此块", exact=True).click()
    expect(panel).not_to_be_visible()
    expect(field).to_have_value(bookmark["blocks"][0]["text"])
    restored = head()
    assert restored["parent_id"] == with_draft and len(restored["blocks"]) == 13

    desktop = page.viewport_size
    page.set_viewport_size({"width": 390, "height": 790})
    panel = timeline()
    assert panel.evaluate("el => el.scrollWidth <= window.innerWidth")
    panel.get_by_role("navigation", name="修订记录").get_by_role("button", name="十三段完稿").click()
    panel.get_by_role("button", name="恢复整稿", exact=True).click()
    confirm = panel.get_by_role("button", name="确认恢复整稿")
    response = client.post(base + branch + "/edits?compact=true",
        headers={"X-Yuecang-CSRF": get("/api/session")["csrf_token"]},
        data={"expected_revision_id": restored["id"],
              "operations": [{"block_id": restored["blocks"][1]["id"], "text": "另一标签页刚保存的正文。"}]})
    assert response.ok, response.text()
    expect(confirm).to_be_disabled()
    expect(panel.get_by_role("alert")).to_contain_text("当前稿已更新")
    panel.get_by_role("button", name="取消", exact=True).click()
    panel.get_by_role("button", name="恢复整稿", exact=True).click()
    clicked_post(confirm, branch + "/select")
    expect(panel).not_to_be_visible()
    expect(page.get_by_role("status").filter(has_text="当前稿已保存")).to_be_visible()
    panel = timeline()
    expect(panel.get_by_role("navigation", name="修订记录").get_by_role("button", name="恢复整稿")).to_be_visible()
    expect(panel.get_by_role("navigation", name="修订记录").get_by_role("button", name="恢复历史段落")).to_be_visible()
    panel.get_by_role("button", name="关闭", exact=True).click()
    page.set_viewport_size(desktop)
    assert head()["id"] == bookmark["id"] and not page_errors
    assert get("/api/revisions/" + response.json()["revision_id"])["blocks"][1]["text"] == "另一标签页刚保存的正文。"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--browser", required=True)
    args = parser.parse_args()
    with local_model() as provider, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.browser)
        try:
            exercise(browser.new_page(), args.base_url.rstrip("/"), provider)
        finally:
            browser.close()
    print("Passed original writing, inline polish, draft recovery, and revision timeline.")
