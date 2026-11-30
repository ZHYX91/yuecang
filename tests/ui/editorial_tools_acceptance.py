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
    content = "第一章 开篇\r\n😀己甲己乙己。\r\n第二章 风景\r\n" + "\n".join(f"风景{i}" for i in range(15))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.browser)
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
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
        page.get_by_role("navigation").get_by_role("button", name="图书与版本").click()
        page.get_by_placeholder("搜索书名或作者").fill(name)
        page.locator(".book-card").filter(has_text=name).click()
        page.locator(".branch-row").first.click()
        page.get_by_text("全稿查找与选择替换", exact=True).click()
        page.get_by_label("查找原文").fill("己")
        page.get_by_role("button",name="查找全稿").click()
        expect(page.locator(".match-results li")).to_have_count(3)
        page.get_by_label("替换为（留空表示删除）").fill("自己")
        page.locator(".match-results input").nth(0).check()
        page.locator(".match-results input").nth(2).check()
        page.get_by_role("button",name="替换已勾选的 2 处").click()
        expect(page.get_by_label("编辑第 2 块",exact=True)).to_have_value("😀自己甲己乙自己。")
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
        board.locator(".chapter-filters button").first.click()
        chapters=page.get_by_label("章节",exact=True)
        chapters.select_option(index=1)
        page.get_by_role("button",name="审阅本章").click()
        expect(page.get_by_label("审阅范围",exact=True)).to_have_value("chapter")
        page.get_by_role("button",name="创建审阅请求").click()
        expect(page.locator(".review-request-form")).not_to_be_visible()
        requests = client.get(args.base_url + "/api/state").json()["review_requests"]
        branch_requests = [r for r in requests if r["branch_id"] == draft["branch_id"]]
        assert branch_requests
        for req in branch_requests:
            payload = client.get(args.base_url + "/api/review-requests/" + req["id"]).json()["payload"]
            assert all("开篇" not in block["text"] and "自己" not in block["text"] for block in payload["blocks"])
        assert not errors, errors
        browser.close()
    print("Passed TXT preview/import, cross-hit selective replacement, Unicode text and chapter-scoped review.")


if __name__ == "__main__":
    main()
