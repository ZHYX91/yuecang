"""Exercise TXT layout preview, selective replacement and chapter review on a disposable server."""
import argparse
import time
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright


def search_response(response):
    path = urlsplit(response.url).path
    return response.request.method == "POST" and path.startswith("/api/revisions/") and path.endswith("/search")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--browser", required=True)
    args = parser.parse_args()
    marker = str(time.time_ns())
    name = f"分段验收-{marker}.txt"
    repeated = "庚" * 42
    content = "第一章 开篇\r\n😀己甲己乙己。\r\n第二章 风景\r\n" + "\n".join(f"风景{i} 明" for i in range(15)) + repeated
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.browser)
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page_requests = []
        page.on("request", lambda request: page_requests.append(request))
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

        def get(path, *, params=None):
            response = client.get(args.base_url + path, params=params)
            assert response.ok, response.text()
            return response.json()

        def post(path, data):
            r = client.post(args.base_url+path, data=data, headers={"X-Yuecang-CSRF":token})
            assert r.ok, r.text()
            return r.json()

        sources = get("/api/sources", params={"search": name, "limit": 2})
        row, = (item for item in sources["items"] if item["name"] == name)
        source = get(f"/api/sources/{row['id']}/blocks", params={"limit": 18})
        assert source["total"] == len(source["blocks"]) == 18
        book = post("/api/books", {"title":name})
        draft = post(f"/api/books/{book['id']}/assemble", {"selections":[
            {"source_id":row["id"],"block_id":b["id"]} for b in source["blocks"]]})
        page.get_by_role("navigation", name="工作台导航").get_by_role("link", name="图书与版本").click()
        page.get_by_placeholder("搜索书名或作者").fill(name)
        page.locator(".book-card").filter(has_text=name).click()
        page.locator(".branch-row").first.click()
        expect(page.get_by_label("编辑第 12 块", exact=True)).to_be_visible()
        revision_path = f"/api/revisions/{draft['revision_id']}"
        assert any(urlsplit(request.url).path == revision_path + "/blocks" for request in page_requests)
        with page.expect_response(
            lambda response: urlsplit(response.url).path == revision_path + "/search-chapters"
        ) as chapters:
            page.get_by_text("全稿查找与选择替换", exact=True).click()
        assert chapters.value.ok, chapters.value.text()
        assert chapters.value.request.method == "GET"
        assert parse_qs(urlsplit(chapters.value.url).query)["limit"] == ["40"]
        assert [chapter["title"] for chapter in chapters.value.json()["items"]] == ["第一章 开篇", "第二章 风景"]
        assert not any(
            urlsplit(request.url).path in {revision_path + "/search", revision_path + "/search-text"}
            or (urlsplit(request.url).path == revision_path and "summary=true" not in request.url)
            or "capabilities=true" in request.url
            for request in page_requests
        )
        page.get_by_label("查找原文").fill("己")
        with page.expect_response(search_response) as first_search:
            page.get_by_role("button",name="查找全稿").click()
        search = first_search.value
        assert search.ok, search.text()
        assert urlsplit(search.url).path == revision_path + "/search"
        assert {key: search.request.post_data_json[key] for key in ("query", "offset", "limit")} == {
            "query": "己", "offset": 0, "limit": 40,
        }
        first_page = search.json()
        assert first_page["count"] == len(first_page["matches"]) == 3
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
        # Retry keeps the original chapter scope and query.
        search_error = "合成查找失败，请重试。"
        page.route(
            "**/api/revisions/*/search",
            lambda route: route.fulfill(status=503, json={"error": {"message": search_error}}),
            times=1,
        )
        find.get_by_role("button", name="查找本章").click()
        expect(find.get_by_text(search_error, exact=False)).to_be_visible()
        with page.expect_response(search_response) as retry:
            find.get_by_role("button", name="重试查找").click()
        assert retry.value.ok, retry.value.text()
        assert retry.value.request.post_data_json["chapter_id"]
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
        if not field.is_visible():
            find.locator("summary").click()
        field.fill("庚")
        find.get_by_label("查找范围").select_option(label="全稿")
        find.get_by_label("正则表达式").uncheck()
        find.get_by_role("button", name="查找全稿").click()
        expect(hits).to_have_count(40)
        hits.first.get_by_role("checkbox").check()
        with page.expect_response(search_response) as second_page:
            find.get_by_role("button", name="下一页").click()
        result_page = second_page.value
        assert result_page.ok, result_page.text()
        assert result_page.request.post_data_json["offset"] == 40
        assert result_page.request.post_data_json["limit"] == 40
        assert result_page.json()["count"] == 42
        expect(hits).to_have_count(2)
        hits.last.get_by_role("checkbox").check()
        find.get_by_label("替换为（留空表示删除）").fill("辛")
        apply_matches = find.get_by_role("button", name="替换已勾选的 2 处")
        draft_field = page.get_by_label("编辑第 7 块", exact=True)
        draft_field.fill("待保存的校订")
        expect(apply_matches).to_be_disabled()
        draft_field.fill("风景3 明")
        with page.expect_response(
            lambda response: response.request.method == "POST" and urlsplit(response.url).path.endswith("/replace-matches")
        ) as replaced:
            apply_matches.click()
        assert replaced.value.ok, replaced.value.text()
        revision_id = replaced.value.json()["revision_id"]
        expect(page.get_by_label("查看修订", exact=True)).to_have_value(revision_id)
        final_page = client.get(args.base_url + f"/api/revisions/{revision_id}/blocks", params={"offset": 17, "limit": 1})
        assert final_page.ok, final_page.text()
        assert [block["text"] for block in final_page.json()["blocks"]] == ["风景14 明辛" + repeated[1:-1] + "辛"]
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
        with page.expect_response(
            lambda response: response.request.method == "POST"
            and urlsplit(response.url).path == f"/api/revisions/{revision_id}/review"
        ) as created:
            page.get_by_role("button",name="创建审阅请求").click()
        expect(page.locator(".review-request-form")).not_to_be_visible()
        assert created.value.ok, created.value.text()
        request_ids = created.value.json()["request_ids"]
        assert request_ids
        for request_id in request_ids:
            request = get(f"/api/review-requests/{request_id}")
            assert request["branch_id"] == draft["branch_id"] and request["revision_id"] == revision_id
            blocks = request["payload"]["blocks"]
            assert blocks and all("开篇" not in block["text"] and "自己" not in block["text"] for block in blocks)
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
        assert all(not urlsplit(request.url).path.endswith("/search-text") for request in page_requests)
        assert not errors, errors
        browser.close()
    print("Passed TXT import, paged manuscript search and retry, cross-page replacement, Unicode and chapter review.")


if __name__ == "__main__":
    main()
