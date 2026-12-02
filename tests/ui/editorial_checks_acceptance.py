"""Read, annotate and preflight a disposable revision in the built workbench."""
import argparse
import time
from playwright.sync_api import expect, sync_playwright


def verify(page, base_url):
    client = page.context.request
    headers = {"X-Yuecang-CSRF": client.get(base_url + "/api/session").json()["csrf_token"]}
    def post(path, **kwargs):
        res = client.post(base_url + path, headers=headers, **kwargs)
        assert res.ok, res.text()
        return res.json()
    title = "疑难批注验收" + str(time.time_ns())
    body = "😀旧塟与旧塟名。"
    job = post("/api/imports", multipart={"files": {"name":"合成.txt", "mimeType":"text/plain", "buffer":body.encode()}})["jobs"][0]
    for _ in range(200):
        record = client.get(base_url + "/api/jobs/" + job["id"]).json()
        if record["state"] == "succeeded":
            break
        assert record["state"] in ("queued", "running"), record
        time.sleep(.1)
    src = client.get(base_url + "/api/sources/" + record["result"]["source_id"]).json()
    book = post("/api/books", data={"title": title})
    draft = post("/api/books/" + book["id"] + "/assemble", data={"selections":[{"source_id":src["id"], "block_id":src["blocks"][0]["id"]}]})
    page.goto(base_url)
    nav = page.get_by_role("navigation", name="工作台导航")
    def open_draft():
        nav.get_by_role("link", name="图书与版本", exact=True).click()
        page.get_by_placeholder("搜索书名或作者").fill(title)
        page.locator(".book-card").filter(has_text=title).click()
        page.locator(".branch-row").first.click()
        records = page.locator(".editorial-records")
        expect(records).to_be_visible()
        if not records.evaluate("el => el.open"):
            records.locator("summary").first.click()
    open_draft()
    field = page.get_by_label("编辑第 1 块", exact=True)
    field.focus()
    field.press("Control+Home")
    field.press("ArrowRight")
    field.press("Shift+ArrowRight")
    field.press("Shift+ArrowRight")
    records = page.locator(".editorial-records")
    expect(records).to_contain_text("选区 · 字符 1–3")
    records.get_by_label("批注内容", exact=True).fill("此字待核")
    def save(button, endpoint):
        with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(endpoint)) as saved:
            button.click()
        assert saved.value.ok, saved.value.text()
    save(records.get_by_role("button", name="添加批注"), "/reading-notes")
    expect(records.locator(".editorial-notes")).to_contain_text("此字待核")
    records.get_by_text("1 处来源范围", exact=True).click()
    expect(records.locator(".editorial-notes")).to_contain_text("1–3")
    for spelling, preferred in (("旧塟","旧葬"), ("旧塟名","")):
        records.get_by_label("收录词形").fill(spelling)
        records.get_by_label("推荐写法（留空表示保留原写法）").fill(preferred)
        save(records.get_by_role("button", name="添加词条"), "/terms")
        expect(records.locator("li").filter(has_text=spelling).last).to_be_visible()
    def check_export(total):
        nav.get_by_role("link", name="整理稿导出", exact=True).click()
        page.get_by_label("导出整理稿").select_option(draft["revision_id"])
        page.get_by_role("button", name="纯文本").click()
        panel = page.locator(".export-checks")
        if not panel.evaluate("el => el.open"):
            panel.locator("summary").click()
        expect(panel.get_by_role("status")).to_have_text(f"发现 {total} 项待核事项")
        expect(panel).to_contain_text("旧葬")
        return panel
    panel = check_export(2)
    expect(panel).to_contain_text("未解决批注：此字待核")
    open_draft()
    expect(records.get_by_role("button", name="标为已解决")).to_be_visible(timeout=8000)
    records.get_by_role("button", name="标为已解决").click()
    expect(records).to_contain_text("此状态下没有批注")
    records.get_by_label("批注状态").select_option("resolved")
    expect(records).to_contain_text("此字待核")
    panel = check_export(1)
    category = panel.get_by_label("检查项目")
    category.focus()
    category.select_option("term")
    expect(panel.get_by_role("status")).to_have_text("发现 1 项待核事项")
    expect(category).to_be_focused()
    panel.get_by_role("button",name="定位正文").click()
    expect(field).to_be_focused()
    assert field.evaluate("(el) => el.value.slice(el.selectionStart, el.selectionEnd)") == "旧塟"
    expect(panel).not_to_contain_text("此字待核")
    revision = client.get(base_url + "/api/revisions/" + draft["revision_id"]).json()
    assert revision["blocks"][0]["text"] == body

    # Any change gives this block a new identity. Historical note navigation
    # must reopen and select the frozen range even with a supplementary character.
    open_draft()
    field.fill(body.replace("与", "及"))
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.partition("?")[0].endswith("/edits")) as saved:
        page.get_by_role("button", name="保存修改", exact=False).click()
    assert saved.value.ok, saved.value.text()
    updated = saved.value.json()
    expect(page.get_by_label("查看修订", exact=True)).to_have_value(updated["revision_id"])
    records.locator("summary").first.click()
    records.get_by_label("批注状态").select_option("resolved")
    records.get_by_role("button", name="查看批注原修订").click()
    expect(page.get_by_label("查看修订", exact=True)).to_have_value(draft["revision_id"])
    expect(field).to_be_focused()
    assert field.evaluate("el => el.value.slice(el.selectionStart, el.selectionEnd)") == "旧塟"


    # Queue filters and pagination apply across the full manuscript, including
    # notes on an earlier revision whose block has been edited since.
    open_draft()
    records.get_by_label("批注范围").select_option("historical")
    records.get_by_label("批注状态").select_option("all")
    records.get_by_label("查找批注内容").fill("此字")
    records.get_by_role("button", name="查找批注", exact=True).click()
    expect(records).to_contain_text("当前结果 1 条")
    expect(records.locator(".editorial-notes blockquote")).to_have_text("旧塟")
    chapter = records.get_by_label("批注范围").locator("option").nth(1).get_attribute("value")
    records.get_by_label("批注范围").select_option(chapter)
    expect(records).to_contain_text("当前结果 0 条")
    updated_block = client.get(base_url + "/api/revisions/" + updated["revision_id"] + "/blocks?limit=1").json()["blocks"][0]
    for i in range(21):
        post(f"/api/branches/{draft['branch_id']}/reading-notes", data={
            "expected_revision_id":updated["revision_id"], "block_id":updated_block["id"],
            "start":1, "end":2, "body":f"页验收{i:02}"})
    records.get_by_label("查找批注内容").fill("页验收")
    records.get_by_role("button", name="查找批注", exact=True).click()
    expect(records.locator(".editorial-notes > li")).to_have_count(20)
    expect(records).to_contain_text("本范围待核 21 条")
    records.get_by_role("button", name="下一页").click()
    expect(records.locator(".editorial-notes > li")).to_have_count(1)
    expect(records.locator(".editorial-notes")).to_contain_text("页验收20")
    records.get_by_label("批注状态").select_option("open")
    records.get_by_role("button", name="下一页").click()
    records.get_by_role("button", name="标为已解决", exact=True).click()
    expect(records).to_contain_text("当前结果 20 条")
    expect(records.locator(".editorial-notes > li")).to_have_count(20)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--browser", required=True)
    parser.add_argument("--base-url", required=True)
    args = parser.parse_args()
    with sync_playwright() as playwright:
        with playwright.chromium.launch(executable_path=args.browser) as browser:
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            verify(page, args.base_url)
            assert not errors, errors
    print("Passed note anchoring, term exceptions, revision-specific export checks and manual resolution.")
