"""Exercise TXT layout preview, selective replacement and chapter review on a disposable server."""
import argparse
import time
from playwright.sync_api import expect, sync_playwright


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--browser", required=True)
    args = parser.parse_args()
    marker = str(time.time_ns())
    name = f"分段验收-{marker}.txt"
    content = "第一章 开篇\r\n😀己甲己乙己。\r\n第二章 风景\r\n" + "\n".join(f"风景{i} 明" for i in range(15))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.browser)
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        reads = []
        page.on("request", lambda r: reads.append(r.url) if r.method == "GET" else None)
        page.goto(args.base_url)
        page.get_by_text("预览 TXT 分段后导入", exact=True).click()
        page.get_by_label("预览分段的 TXT 文件").set_input_files(
            {"name":name, "mimeType":"text/plain", "buffer":content.encode()})
        page.get_by_label("分段方式", exact=True).select_option("lines")
        expect(page.locator(".txt-layout-preview")).to_contain_text("18 个块")
        page.get_by_label("查看第几块附近").fill("13")
        page.get_by_role("button", name="跳到该处").click()
        expect(page.locator(".txt-layout-columns ol")).to_contain_text("风景9")
        page.get_by_role("button",name="按预览方式导入").click()
        expect(page.locator(".source-list-row").filter(has_text=name)).to_be_visible()
        client = page.context.request
        token = client.get(args.base_url + "/api/session").json()["csrf_token"]
        def post(path, data):
            r = client.post(args.base_url+path, data=data, headers={"X-Yuecang-CSRF":token})
            assert r.ok, r.text()
            return r.json()

        state = client.get(args.base_url + "/api/state").json()
        row = next(s for s in state["sources"] if s["name"] == name)
        source = client.get(args.base_url + "/api/sources/" + row["id"]).json()
        book = post("/api/books", {"title":name})
        draft = post(f"/api/books/{book['id']}/assemble", {"selections":[
            {"source_id":row["id"],"block_id":b["id"]} for b in source["blocks"]]})
        page.get_by_role("navigation", name="工作台导航").get_by_role("link", name="图书与版本").click()
        page.get_by_placeholder("搜索书名或作者").fill(name)
        page.locator(".book-card").filter(has_text=name).click()
        page.locator(".branch-row").first.click()
        expect(page.get_by_label("编辑第 12 块", exact=True)).to_be_visible()
        assert any(f"/api/revisions/{draft['revision_id']}/blocks?" in url for url in reads)
        assert not any("capabilities=true" in url or "/search-text" in url for url in reads)
        page.get_by_text("全稿查找与选择替换", exact=True).click()
        page.get_by_label("查找原文").fill("己")
        page.get_by_role("button",name="查找全稿").click()
        expect(page.locator(".match-results li")).to_have_count(3)
        page.get_by_label("替换为（留空表示删除）").fill("自己")
        page.locator(".match-results input").nth(0).check()
        page.locator(".match-results input").nth(2).check()
        page.get_by_role("button",name="替换已勾选的 2 处").click()
        expect(page.get_by_label("编辑第 2 块",exact=True)).to_have_value("😀自己甲己乙自己。")
        find = page.locator("details").filter(has=page.locator("summary", has_text="全稿查找与选择替换"))
        if not find.get_by_label("查找原文").is_visible():
            find.locator("summary").click()
        page.get_by_label("勾选第 4 块", exact=True).check()
        find.get_by_label("查找范围").select_option(label="勾选的块（1）")
        field = find.get_by_label("查找原文")
        field.fill("明")
        find.get_by_role("button", name="查找勾选块").click()
        expect(find.locator(".match-results li")).to_have_count(1)
        page.get_by_label("勾选第 4 块", exact=True).uncheck()
        expect(find.locator(".match-results")).not_to_be_visible()
        find.get_by_label("查找范围").select_option(label="第二章 风景")
        field.fill("风景[0-9]+")
        find.get_by_label("正则表达式").check()
        # A worker that never replies must be stopped; a subsequent real search still works.
        page.route("**/assets/textSearch.worker-*.js",
                   lambda route: route.fulfill(content_type="text/javascript", body="self.onmessage = () => {};"),
                   times=1)
        find.get_by_role("button", name="查找本章").click()
        expect(find.get_by_text("查找超时，已停止。", exact=False)).to_be_visible(timeout=8000)
        find.get_by_role("button", name="查找本章").click()
        hits = find.locator(".match-results li")
        expect(hits).to_have_count(15)
        find.get_by_label("替换为（留空表示删除）").fill("$1")
        expect(hits.first.locator(".match-preview ins")).to_have_text("$1")
        hits.first.get_by_role("checkbox").check()
        find.get_by_role("button", name="替换已勾选的 1 处").click()
        expect(page.get_by_label("编辑第 4 块", exact=True)).to_have_value("$1 明")
        expect(page.get_by_label("编辑第 5 块", exact=True)).to_have_value("风景1 明")
        if not find.get_by_label("查找原文").is_visible():
            find.locator("summary").click()
        field.fill("风景(?<编号>[0-9]+)")
        find.get_by_label("正则表达式").check()
        find.get_by_role("button", name="查找全稿").click()
        expect(hits).to_have_count(14)
        find.get_by_label("在替换中使用捕获组").check()
        replace = find.get_by_label("替换为（留空表示删除）")
        replace.fill("第$<编号>景")
        expect(hits.first.locator("ins")).to_have_text("第1景")
        expect(hits.nth(1).locator("ins")).to_have_text("第2景")
        hits.nth(0).get_by_role("checkbox").check()
        hits.nth(1).get_by_role("checkbox").check()
        replace.fill("$<不存在>")
        expect(find.get_by_text("找不到捕获组", exact=False)).to_be_visible()
        expect(find.get_by_role("button", name="替换已勾选的 0 处")).to_be_disabled()
        replace.fill("第$<编号>景")
        find.get_by_role("button", name="替换已勾选的 2 处").click()
        expect(page.get_by_label("编辑第 5 块", exact=True)).to_have_value("第1景 明")
        expect(page.get_by_label("编辑第 6 块", exact=True)).to_have_value("第2景 明")
        expect(page.get_by_label("编辑第 7 块", exact=True)).to_have_value("风景3 明")
        page.get_by_text("章节进度与续审",exact=True).click()
        board = page.locator(".chapter-board-panel")
        expect(board).to_be_visible()
        expect(board.locator(".chapter-card")).to_have_count(2)
        page.get_by_label("搜索章节").fill("风景")
        expect(board.locator(".chapter-card")).to_have_count(1)
        expect(board.locator(".chapter-card").first).to_contain_text("第二章 风景")
        page.get_by_label("搜索章节").fill("")
        filters = page.get_by_role("group", name="章节状态筛选")
        filters.get_by_role("button", name="未开始").click()
        expect(board.locator(".chapter-card")).to_have_count(2)
        filters.get_by_role("button", name="全部").click()
        second_chapter = board.get_by_role("listitem").filter(has_text="第二章 风景")
        second_chapter.get_by_role("button", name="审阅本章", exact=True).click()
        expect(page.get_by_label("审阅范围",exact=True)).to_have_value("chapter")
        page.get_by_role("button",name="创建审阅请求").click()
        expect(page.locator(".review-request-form")).not_to_be_visible()
        requests = client.get(args.base_url + "/api/state").json()["review_requests"]
        branch_requests = [r for r in requests if r["branch_id"] == draft["branch_id"]]
        assert branch_requests
        for req in branch_requests:
            payload = client.get(args.base_url + "/api/review-requests/" + req["id"]).json()["payload"]
            assert all("开篇" not in block["text"] and "自己" not in block["text"] for block in payload["blocks"])
        # A checkpoint can surface a change outside the visible manuscript page.
        long_title = name + "跨页对照"
        volume = post("/api/books", {"title":long_title})
        initial = post(f"/api/books/{volume['id']}/assemble", {"selections":[
            {"source_id":row["id"],"block_id":b["id"]} for b in source["blocks"]]})
        post(f"/api/branches/{initial['branch_id']}/checkpoints",
             {"expected_revision_id":initial["revision_id"], "name":"跨页底稿"})
        final_block = initial["revision"]["blocks"][-1]
        corrected = post(f"/api/branches/{initial['branch_id']}/edits", {"expected_revision_id":initial["revision_id"],
            "operations":[{"block_id":final_block["id"],"text":final_block["text"] + "新校"}]})
        page.reload()
        page.get_by_role("navigation", name="工作台导航").get_by_role("link", name="图书与版本").click()
        page.get_by_placeholder("搜索书名或作者").fill(long_title)
        page.locator(".book-card").filter(has_text=long_title).click()
        page.locator(".branch-row").first.click()
        expect(page.get_by_label("查看修订",exact=True)).to_have_value(corrected["revision_id"])
        page.get_by_text("检查点与单块恢复", exact=True).click()
        page.get_by_label("对照修订", exact=True).select_option(initial["revision_id"])
        page.get_by_text("全稿差异清单", exact=True).click()
        inventory = page.locator(".changed-blocks")
        expect(inventory.locator("li")).to_have_count(1)
        inventory.get_by_role("button", name="查看第 18 块差异", exact=True).click()
        compare = page.get_by_role("region", name="所选块逐字对照")
        expect(compare.locator("ins")).to_have_text("新校")
        expect(compare).to_be_focused()
        expect(page.get_by_label("编辑第 18 块",exact=True)).to_have_value(final_block["text"] + "新校")
        # Drafts and review selections must survive replacing the visible page.
        last = page.get_by_label("编辑第 18 块", exact=True)
        last.fill("末页校订")
        page.get_by_label("勾选第 18 块", exact=True).check()
        pager = page.locator(".revision-editor > .pager")
        pager.get_by_role("button", name="上一页").click()
        page.get_by_label("编辑第 2 块", exact=True).fill("首页校订")
        page.get_by_label("勾选第 2 块", exact=True).check()
        expect(page.get_by_text("已选 2 个块", exact=True)).to_be_visible()
        pager.get_by_role("button", name="下一页").click()
        expect(last).to_have_value("末页校订")
        expect(page.get_by_label("勾选第 18 块", exact=True)).to_be_checked()
        with page.expect_response(lambda r: r.request.method == "POST" and "/edits?" in r.url) as saved:
            page.get_by_role("button", name="保存修改（2）").click()
        result = saved.value.json()
        assert set(result) == {"revision_id", "branch_id"}
        frozen = client.get(args.base_url + "/api/revisions/" + result["revision_id"]).json()["blocks"]
        assert frozen[1]["text"] == "首页校订" and frozen[17]["text"] == "末页校订"
        assert not errors, errors
        browser.close()
    print("Passed TXT preview/import, cross-hit selective replacement, Unicode text and chapter-scoped review.")


if __name__ == "__main__":
    main()
