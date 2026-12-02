"""Verify real browser requests and dirty manuscript state across live background events."""
import argparse
from time import monotonic, sleep, time_ns
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright


def exercise(page, base):
    client = page.context.request
    headers = {"X-Yuecang-CSRF": client.get(base + "/api/session").json()["csrf_token"]}

    def post(path, data):
        response = client.post(base + path, data=data, headers=headers)
        assert response.ok, response.text()
        return response.json()

    def upload(name, content):
        response = client.post(base + "/api/imports", headers=headers, multipart={
            "files": {"name": name, "mimeType": "text/plain", "buffer": content.encode()},
            "encoding": "utf-8",
        })
        assert response.ok, response.text()
        return response.json()["jobs"][0]["id"]

    def source_from_job(job_id):
        deadline = monotonic() + 40
        while monotonic() < deadline:
            job = client.get(base + "/api/jobs/" + job_id).json()
            if job["state"] == "succeeded":
                response = client.get(base + "/api/sources/" + job["result"]["source_id"])
                assert response.ok, response.text()
                return response.json()
            assert job["state"] not in {"failed", "cancelled", "needs_attention"}, job
            sleep(.1)
        raise AssertionError(f"Import did not finish: {job_id}")

    title = f"合成请求验收-{time_ns()}"
    source = source_from_job(upload(title + ".txt", "\n\n".join(f"合成段落{i}。" for i in range(35))))
    book = post("/api/books", {"title": title})
    draft = post(f"/api/books/{book['id']}/assemble", {
        "selections": [{"source_id": source["id"], "block_id": b["id"]} for b in source["blocks"]],
    })
    doc_path = "/api/revisions/" + draft["revision_id"]
    requests = []
    errors = []
    page.on("request", lambda request: requests.append(urlsplit(request.url)))
    page.on("pageerror", lambda error: errors.append(str(error)))

    def navigate(label):
        link = page.get_by_role("navigation", name="工作台导航").get_by_role(
            "link", name=label, exact=True,
        )
        link.click()
        expect(link).to_have_attribute("aria-current", "page")
        expect(page.get_by_role("main")).to_be_focused()

    page.goto(base)
    expect(page.locator(".source-list-row").filter(has_text=title)).to_be_visible()
    navigate("图书与版本")
    page.locator(".book-card").filter(has_text=title).click()
    with page.expect_response(lambda r: urlsplit(r.url).path == doc_path + "/blocks") as opened:
        page.locator(".branch-row").first.click()
    payload = opened.value.json()
    assert payload["total"] == 35 and len(payload["blocks"]) == 12, payload.keys()
    editor = page.get_by_label("编辑第 1 块", exact=True)
    expect(editor).to_have_value(source["blocks"][0]["text"])
    expect(page.get_by_label("编辑第 13 块", exact=True)).to_have_count(0)
    full_reads = [r.geturl() for r in requests if r.path == doc_path + "/search-text" or
                  (r.path == doc_path and parse_qs(r.query).get("summary") != ["true"])]
    assert not full_reads, full_reads
    assert not any(r.path in {doc_path + "/search", doc_path + "/search-chapters"} for r in requests)
    assert not any(r.path == "/api/state" for r in requests)
    unsaved = "本地尚未保存的校订文字。"
    editor.fill(unsaved)

    navigate("任务中心")
    expect(page.locator(".job-card").first).to_be_visible()
    mark = len(requests)
    # The worker imports a new source while both previously visited catalogues and
    # the dirty editor are hidden. Only page network events count; setup uses APIRequestContext.
    new_source = "事件新增-" + title
    job = upload(new_source + ".txt", new_source)
    card = page.locator(".job-card").filter(has_text=job[:8])
    expect(card).to_contain_text("已完成", timeout=30000)
    event_requests = requests[mark:]
    assert any(r.path == "/api/workspace-state" and "after" in parse_qs(r.query) for r in event_requests)
    assert any(r.path == "/api/jobs" for r in event_requests)
    allowed = {"/api/events", "/api/workspace-state", "/api/jobs", "/api/session"}
    unexpected = [r.geturl() for r in event_requests if r.path.startswith("/api/") and r.path not in allowed]
    assert not unexpected, unexpected

    navigate("来源与导入")
    expect(page.locator(".source-list-row").filter(has_text=new_source)).to_be_visible()
    navigate("整理工作台")
    expect(editor).to_have_value(unsaved)
    page.go_back()
    expect(page).to_have_url(base + "/#/sources")
    expect(page.locator(".source-list-row").filter(has_text=new_source)).to_be_visible()
    page.go_forward()
    expect(editor).to_have_value(unsaved)
    saved = client.get(base + doc_path).json()["blocks"][0]
    assert saved["text"] == source["blocks"][0]["text"]
    assert not errors, errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--browser", required=True)
    options = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=options.browser)
        exercise(browser.new_page(), options.base_url.rstrip("/"))
        browser.close()
    print("Passed bounded manuscript opening, scoped job refresh, browser history and retained unsaved edits.")
