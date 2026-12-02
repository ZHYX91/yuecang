"""Exercise the built editor, offline proposals and download on a disposable local server."""
import argparse
import json
from pathlib import Path
import time

from playwright.sync_api import expect, sync_playwright


def run(page, base_url, output):
    context = page.context
    headers = {"X-Yuecang-CSRF": context.request.get(base_url + "/api/session").json()["csrf_token"]}

    def call(method, path, **options):
        response = context.request.fetch(base_url + path, method=method, headers=headers, **options)
        assert response.ok, response.text()
        return response.json()

    def source(title, text):
        result = call("POST", "/api/imports", multipart={
            "files": {"name": title + ".txt", "mimeType": "text/plain", "buffer": text.encode()},
            "encoding": "utf-8"})
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            job = call("GET", "/api/jobs/" + result["jobs"][0]["id"])
            if job["state"] == "succeeded":
                return call("GET", "/api/sources/" + job["result"]["source_id"])
            assert job["state"] not in ("failed", "needs_attention", "cancelled"), job
            time.sleep(0.1)
        raise AssertionError("Synthetic import did not finish")

    title = "断行浏览器验收" + str(time.time_ns())
    originals = ["他😀\r\n来了。", "她望向", "窗外。\r\n夜深了。"]
    sources = [source(f"合成来源{i}", text) for i, text in enumerate(originals)]
    book = call("POST", "/api/books", data={"title": title})
    draft = call("POST", f"/api/books/{book['id']}/assemble", data={"selections": [
        {"source_id": s["id"], "block_id": s["blocks"][0]["id"]} for s in sources]})

    def nav(name):
        page.get_by_role("navigation", name="工作台导航").get_by_role("link", name=name, exact=True).click()

    def open_head():
        nav("图书与版本")
        page.get_by_placeholder("搜索书名或作者").fill(title)
        page.locator(".book-card").filter(has_text=title).click()
        page.locator(".branch-row").first.click()

    def click_commit(locator, suffix):
        with page.expect_response(lambda r: r.request.method == "POST" and r.url.partition("?")[0].endswith(suffix)) as response:
            locator.click()
        result = response.value
        assert result.ok, result.text()
        return result.json()

    def button(container, name):
        return container.get_by_role("button", name=name, exact=True)

    call("POST", f"/api/branches/{draft['branch_id']}/terms", data={"expected_revision_id":draft["revision_id"], "spelling":"他"})
    page.goto(base_url)
    open_head()
    button(page, "AI 校订").click()
    page.get_by_label("处理方式").select_option("repair_breaks")
    click_commit(button(page, "创建审阅请求"), "/review")
    expect(page.get_by_label("导入结构化响应", exact=True)).to_be_visible()
    request_id = page.get_by_label("审阅请求", exact=True).input_value()
    request = call("GET", "/api/review-requests/" + request_id)["payload"]
    ids = [b["id"] for b in draft["revision"]["blocks"]]
    assert ids[1:] in request["joinable"]

    def evidence(i):
        return {"source_id": sources[i]["id"], "block_id": sources[i]["blocks"][0]["id"],
                "start": 0, "end": len(originals[i])}

    response = {"corrections": [{"block_id": ids[0], "start": 2, "end": 4, "old_text": "\r\n", "new_text": "就",
                                 "reason": "核查句中换行", "evidence": [evidence(0)]},
                                {"block_id": ids[0], "start": 0, "end": 1, "old_text": "他", "new_text": "她",
                                 "reason": "保留原代词", "evidence": [evidence(0)]}],
                "structures": [{"type": "join_blocks", "block_id": ids[1], "next_block_id": ids[2], "separator": "",
                                "reason": "同一句被分为两个段落", "evidence": [evidence(1), evidence(2)]}]}
    page.get_by_label("导入结构化响应", exact=True).fill(json.dumps(response, ensure_ascii=False))
    click_commit(button(page, "校验并导入提案"), "/response")
    proposal_list = page.get_by_role("list", name="校订建议列表")
    cards = proposal_list.get_by_role("listitem")
    expect(cards).to_have_count(3)
    proposal_list.focus()
    page.keyboard.press("j")
    expect(page.locator(".proposal-card").nth(0)).to_be_focused()
    page.keyboard.press("j")
    expect(page.locator(".proposal-card").nth(1)).to_be_focused()
    page.keyboard.press("k")
    expect(page.locator(".proposal-card").nth(0)).to_be_focused()
    prefs = page.locator("details").filter(has=page.get_by_text("校订快捷键", exact=True))
    prefs.locator("summary").click()
    reject_key = prefs.get_by_label("拒绝建议快捷键")
    expect(reject_key.locator('option[value="a"]')).to_have_js_property("disabled", True)
    reject_key.select_option("x")
    prefs.get_by_label("启用校订快捷键").uncheck()
    kept = cards.filter(has_text="保留原代词")
    expect(kept.get_by_role("note")).to_contain_text("保留的写法：他")
    kept.focus()
    page.keyboard.press("x")
    expect(cards).to_have_count(3)
    prefs.get_by_label("启用校订快捷键").check()
    kept.focus()
    page.keyboard.press("r")
    expect(cards).to_have_count(3)
    kept.focus()
    # Browser/OS shortcuts, IME and held keys must not decide a proposal.
    for modifiers in ({"ctrlKey": True}, {"metaKey": True}, {"altKey": True}, {"shiftKey": True},
                      {"isComposing": True}, {"repeat": True}):
        for key in ("a", "x"):
            assert kept.evaluate("""(card, options) => card.dispatchEvent(
                new KeyboardEvent('keydown', {...options, bubbles: true, cancelable: true}))""",
                {"key": key, **modifiers})
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.partition("?")[0].endswith("/decide")) as decision:
        page.keyboard.press("x")
    assert decision.value.ok, decision.value.text()
    expect(cards).to_have_count(2)
    expect(proposal_list.locator(".proposal-card:focus")).to_have_count(1)

    correction = cards.filter(has_text="核查句中换行")
    expect(correction.locator("del")).to_contain_text("↵")
    correction.locator(".editorial-evidence summary").click()
    expect(correction.locator(".editorial-evidence blockquote")).to_contain_text("来了")
    button(correction, "编辑建议").click()
    replacement = correction.get_by_label("调整建议文字")
    replacement.fill("")
    replacement.press("a")
    replacement.press("r")
    replacement.press("j")
    expect(replacement).to_have_value("arj")
    expect(replacement).to_be_focused()
    replacement.fill("")
    expect(correction.locator("ins")).to_contain_text("删除")
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.partition("?")[0].endswith("/decide")) as response:
        correction.focus()
        page.keyboard.press("a")
    accepted_response = response.value
    assert accepted_response.ok, accepted_response.text()
    corrected = accepted_response.json()
    assert "revision" not in corrected
    corrected_revision = call("GET", f"/api/revisions/{corrected['revision_id']}")
    assert corrected_revision["blocks"][0]["text"] == "他😀来了。"
    assert corrected_revision["changes"][0]["actor"] == "user-adjusted-ai"

    joined_card = page.locator(".proposal-card").filter(has_text="同一句被分为两个段落")
    expect(joined_card.locator("del")).to_contain_text("¶")
    expect(joined_card.locator("ins")).to_contain_text("她望向窗外。")
    joined = click_commit(button(joined_card, "接受修改"), "/decide")
    joined_blocks = call("GET", f"/api/revisions/{joined['revision_id']}/blocks")["blocks"]
    assert [b["text"] for b in joined_blocks] == ["他😀来了。", "她望向窗外。\r\n夜深了。"]
    button(page, "已接受").click()
    expect(correction.get_by_text("人工调整后实际采纳")).to_be_visible()
    expect(correction.locator(".diff-after ins")).to_contain_text("就")
    expect(correction.locator("div.editorial-result .editorial-preview")).to_contain_text("（删除）")
    button(correction, "定位已采纳的修改").click()
    expect(page.get_by_label("查看修订", exact=True)).to_have_value(corrected["revision_id"])
    expect(page.get_by_label("编辑第 1 块", exact=True)).to_have_value("他😀来了。")
    open_head()
    field = page.get_by_label("编辑第 2 块", exact=True)
    expect(field).to_have_value("她望向窗外。\n夜深了。")
    field.focus()
    field.press("Control+Home")
    field.press("End")
    actions = page.locator(".editorial-actions").nth(1)
    actions.locator("summary").click()
    button(actions, "在光标处拆分").click()
    split = click_commit(button(actions, "确认拆分"), "/structure")
    assert "revision" not in split
    texts = [b["text"] for b in call("GET", f"/api/revisions/{split['revision_id']}/blocks")["blocks"]]
    assert texts == ["他😀来了。", "她望向窗外。", "夜深了。"], texts
    expect(page.get_by_label("编辑第 3 块", exact=True)).to_have_value("夜深了。")
    button(page, "定版").click()
    expect(page.locator(".editor-heading .badge")).to_have_text("已定版")
    nav("整理稿导出")
    page.get_by_label("导出整理稿", exact=True).select_option(split["revision_id"])
    page.get_by_role("button", name="纯文本").click()
    click_commit(button(page, "生成导出"), "/api/exports")
    link = page.locator(".export-record").first.get_by_role("link", name="下载文件")
    expect(link).to_be_visible(timeout=30000)
    with page.expect_download() as download:
        link.click()
    file = output / "editorial-export.txt"
    download.value.save_as(file)
    assert file.read_bytes() == "\n\n".join(texts).encode()
    assert [b["text"] for b in call("GET", f"/api/revisions/{draft['revision_id']}")["blocks"]] == originals


    open_head()
    page.get_by_text("检查点与单块恢复", exact=True).click()
    page.get_by_label("检查点名称").fill("断行复核")
    click_commit(button(page, "保存检查点"), "/checkpoints")
    expect(page.locator(".editorial-history li").filter(has_text="断行复核")).to_be_visible()
    first, second = [page.get_by_label(f"编辑第 {i} 块", exact=True) for i in (1, 2)]
    first.fill(texts[0] + "新字")
    second.fill(texts[1] + "另改")
    modified = click_commit(page.get_by_role("button", name="保存修改"), "/edits")
    expect(page.get_by_label("查看修订", exact=True)).to_have_value(modified["revision_id"])
    page.get_by_text("检查点与单块恢复", exact=True).click()
    page.get_by_label("对照修订", exact=True).select_option(split["revision_id"])
    history_pane = page.locator("details").filter(has=page.get_by_text("检查点与单块恢复", exact=True))
    expect(history_pane.locator("ins")).to_contain_text("新字")
    recovered = click_commit(button(page, "仅恢复此块"), "/restore-block")
    expect(first).to_have_value(texts[0].replace("\r\n", "\n"))
    assert recovered["revision"]["blocks"][1]["text"] == texts[1] + "另改"

    expect(page.get_by_label("查看修订", exact=True)).to_have_value(recovered["revision_id"])
    controls = page.locator(".editorial-actions").first
    controls.locator("summary").click()
    button(controls, "移除此块").click()
    deleted = click_commit(button(controls, "确认移除"), "/structure")
    expect(page.get_by_label("查看修订", exact=True)).to_have_value(deleted["revision_id"])
    page.get_by_text("检查点与单块恢复", exact=True).click()
    page.get_by_text("找回已删除的块", exact=True).click()
    expect(page.locator(".editorial-history .editorial-preview")).to_have_text(texts[0])
    page.get_by_label("插回位置", exact=True).select_option("end")
    returned = click_commit(button(page, "恢复到此位置"), "/reinsert-block")
    assert returned["revision"]["blocks"] == [*recovered["revision"]["blocks"][1:], recovered["revision"]["blocks"][0]]

    # Force the original boundary into a separate review request. A model only
    # receives the two eligible edges; acceptance must preserve both long texts.
    long_texts = ["晨光" * 800 + "一条被错断", "的句子。" + "晚霞" * 800]
    volumes = [source(f"跨批断行{i}", text) for i, text in enumerate(long_texts)]
    long_book = call("POST", "/api/books", data={"title": "跨审阅分片" + title})
    long_draft = call("POST", f"/api/books/{long_book['id']}/assemble", data={"selections": [
        {"source_id": volume["id"], "block_id": volume["blocks"][0]["id"]} for volume in volumes]})
    ids = [b["id"] for b in long_draft["revision"]["blocks"]]
    grouped = call("POST", f"/api/revisions/{long_draft['revision_id']}/review", data={
        "provider": "offline", "mode": "repair_breaks", "branch_id": long_draft["branch_id"]})
    batches = [call("GET", "/api/review-requests/" + rid) for rid in grouped["request_ids"]]
    boundary, = [req for req in batches if req["payload"].get("boundary_only")]
    payload = boundary["payload"]
    assert len(batches) > 2 and payload["joinable"] == [ids]
    assert payload["blocks"][0]["start"] > 0 and payload["blocks"][1]["end"] < len(long_texts[1])
    evidence = []
    for frozen in payload["sources"]:
        b = frozen["blocks"][0]
        span = b["spans"][0]
        evidence.append({"source_id": frozen["id"], "block_id": b["id"], "start": span["start"], "end": span["end"]})
    result = call("POST", f"/api/review-requests/{boundary['id']}/response", data={"response": {"corrections": [],
                  "structures": [{"type": "join_blocks", "block_id": ids[0], "next_block_id": ids[1],
                                  "reason": "引文跨批断开", "separator": "", "evidence": evidence}]}})
    accepted = call("POST", f"/api/proposals/{result['proposal_ids'][0]}/decide", data={"decision": "accept"})
    assert [b["text"] for b in accepted["revision"]["blocks"]] == ["".join(long_texts)]


    # Real proposal pages keep keyboard focus across server pagination.
    many = source("翻页校核", "甲" * 14)
    bundle = call("POST", "/api/books", data={"title":"翻页" + title})
    multi = call("POST", f"/api/books/{bundle['id']}/assemble", data={"selections":[
        {"source_id":many["id"],"block_id":many["blocks"][0]["id"]}]})
    req = call("POST", "/api/revisions/" + multi["revision_id"] + "/review", data={"provider":"offline", "branch_id":multi["branch_id"]})
    req_id = req["request_ids"][0]
    call("POST", "/api/review-requests/" + req_id + "/response", data={"response":{"corrections":[
        {"block_id":multi["revision"]["blocks"][0]["id"],"start":i,"end":i+1,"old_text":"甲","new_text":"乙",
         "reason":f"第{i}处", "evidence":[{"source_id":many["id"],"block_id":many["blocks"][0]["id"],"start":i,"end":i+1}]} for i in range(14)]}})
    nav("校订待办")
    if not page.get_by_label("审阅请求", exact=True).is_visible():
        button(page, "审阅请求").click()
    page.get_by_label("审阅请求", exact=True).select_option(req_id)
    expect(cards).to_have_count(12)
    cards.last.focus()
    last_id = cards.last.get_attribute("aria-labelledby")
    page.keyboard.press("j")
    expect(cards).to_have_count(2)
    expect(cards.first).to_be_focused()
    page.keyboard.press("k")
    expect(cards).to_have_count(12)
    expect(cards.last).to_be_focused()
    assert cards.last.get_attribute("aria-labelledby") == last_id
    # Preferences survive unmounting the review screen and reopening its controls.
    if not reject_key.is_visible():
        prefs.locator("summary").click()
    expect(reject_key).to_have_value("x")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:18765")
    parser.add_argument("--browser", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.browser)
        page = browser.new_page(accept_downloads=True, viewport={"width": 1440, "height": 1000})
        page.set_default_timeout(12000)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        try:
            run(page, args.base_url, args.output)
            assert not errors, errors
            print("Passed: offline adjusted correction, cross-source join, split, finalize, exact downloaded TXT, named checkpoint, local restore, deleted block recovery, cross-batch boundary.")
        except Exception:
            page.screenshot(path=str(args.output / "failure.png"), full_page=True)
            raise
        finally:
            browser.close()


if __name__ == "__main__":
    main()
