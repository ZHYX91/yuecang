"""Verify source synchronization, original PDF rendering and stacked mobile layout."""
import argparse
import io
import time

from playwright.sync_api import expect, sync_playwright
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject


def sample_pdf():
    writer = PdfWriter()
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    font_id = writer._add_object(font)
    for text in ("PageOne", "PageTwo"):
        page = writer.add_blank_page(330, 150)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_id})})
        content = DecodedStreamObject()
        content.set_data(f"BT /F1 14 Tf 10 40 Td ({text}) Tj ET".encode())
        page[NameObject("/Contents")] = writer._add_object(content)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def run(page, url):
    client = page.context.request
    csrf = client.get(url + "/api/session").json()["csrf_token"]

    def post(path, **options):
        response = client.post(url + path, headers={"X-Yuecang-CSRF": csrf}, **options)
        assert response.ok, response.text()
        return response.json()

    def upload(name, body):
        job = post("/api/imports", multipart={"files": {"name": name, "mimeType": "application/octet-stream", "buffer": body}})
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            state = client.get(url + "/api/jobs/" + job["jobs"][0]["id"]).json()
            if state["state"] == "succeeded":
                return client.get(url + "/api/sources/" + state["result"]["source_id"]).json()
            assert state["state"] not in ("failed", "needs_attention", "cancelled"), state
            time.sleep(0.1)
        raise AssertionError("Source import timed out")

    title = "原件对照" + str(time.time_ns())
    text = upload(title + ".txt", ("第一章 原件\n\n" + "\n\n".join("第" + str(i) + "段😀甲乙" for i in range(12)) +
                                  "\n\n第二章 页图").encode())
    pdf = upload(title + ".pdf", sample_pdf())
    spans = [{"source_id": s["id"], "block_id": b["id"]} for s in (text, pdf) for b in s["blocks"]
             if b["text"].strip() and (s is text or b["text"].startswith("Page"))]
    spans.append({**spans[1], "start": 1, "end": 6})  # One immutable source span is used again on the last editor page.
    book = post("/api/books", data={"title": title})
    draft = post(f"/api/books/{book['id']}/assemble", data={"selections": spans})
    blocks = draft["revision"]["blocks"]
    second_title = next(i for i, b in enumerate(blocks) if b["text"].strip() == "第二章 页图") + 1
    page.goto(url)
    page.get_by_role("navigation", name="工作台导航").get_by_role("button", name="图书与版本").click()
    page.get_by_placeholder("搜索书名或作者").fill(title)
    page.locator(".book-card").filter(has_text=title).click()
    page.locator(".branch-row").first.click()
    nav = page.get_by_role("navigation", name="整理稿阅读导航")
    nav.get_by_role("button", name="对照原件", exact=True).click()
    pane = page.get_by_role("complementary", name="原件对照")
    expect(pane.locator("mark")).to_contain_text("第一章 原件")
    nav.get_by_text("阅读快捷键", exact=True).click()
    key_select = nav.get_by_label("下一块快捷键", exact=True)
    expect(key_select.locator('option[value="k"]')).to_have_js_property("disabled", True)
    key_select.select_option("n")
    toggle = nav.get_by_role("button", name="收起原件对照", exact=True)
    toggle.focus()
    page.keyboard.press("j")
    expect(pane.locator("mark")).to_contain_text("第一章 原件")
    page.keyboard.press("n")
    expect(pane.locator("mark")).to_contain_text("第0段😀甲乙")
    nav.get_by_label("启用阅读快捷键").uncheck()
    toggle.focus()
    page.keyboard.press("k")
    expect(pane.locator("mark")).to_contain_text("第0段😀甲乙")
    nav.get_by_role("button", name="恢复默认按键").click()
    expect(key_select).to_have_value("j")
    expect(nav.get_by_label("启用阅读快捷键")).not_to_be_checked()
    nav.get_by_label("启用阅读快捷键").check()
    nav.get_by_role("button", name="上一块").click()
    expect(pane.locator("mark")).to_contain_text("第一章 原件")
    nav.get_by_text("阅读快捷键", exact=True).click()
    nav.get_by_role("button", name="下一块").click()
    expect(pane.locator("mark")).to_contain_text("第0段😀甲乙")
    # Select an astral character and a neighbor in the original, including a
    # backwards DOM selection. Both real uses must be offered, across editor pages.
    pane.locator("mark").evaluate("""el => {
        const s = window.getSelection();
        s.setBaseAndExtent(el.firstChild, 6, el.firstChild, 3);
    }""")
    pane.get_by_role("button", name="在整理稿定位原文").click()
    results = pane.locator(".witness-results")
    expect(results.get_by_role("button")).to_have_count(2)
    results.get_by_role("button").last.click()
    target = page.get_by_label(f"编辑第 {len(blocks)} 块", exact=True)
    expect(target).to_be_focused()
    assert target.evaluate("e => e.value.slice(e.selectionStart,e.selectionEnd)") == "😀甲"
    expect(pane.locator("h3 small")).to_contain_text(f"第 {len(blocks)} 块")
    expect(pane.locator("mark")).to_have_text("😀甲")
    pane.get_by_role("button", name="在整理稿定位原文").click()
    results.get_by_role("button").first.click()
    field = page.get_by_label("编辑第 2 块", exact=True)
    field.focus()
    field.press("Control+Home")
    for _ in range(3):
        field.press("ArrowRight")
    field.press("Shift+ArrowRight")
    expect(pane.locator("mark")).to_have_text("😀")
    expect(pane).to_contain_text("字符 3–4")
    field.press("s")
    expect(pane).to_contain_text("正在对照已保存的段落")
    page.get_by_role("button", name="放弃本次修改").click()
    nav.get_by_role("button", name="下一章首").click()
    expect(pane.locator("mark")).to_contain_text("第二章 页图")
    expect(page.get_by_label(f"编辑第 {second_title} 块", exact=True)).to_be_visible()
    page.keyboard.press("j")
    expect(pane.locator("mark")).to_have_text("PageOne")
    image = pane.get_by_role("img")
    expect(image).to_be_visible()
    page.wait_for_function("document.querySelector('.source-witness img')?.naturalWidth > 0")
    expect(image).to_have_attribute("alt", title + ".pdf 原件第 1 页")
    pane.get_by_role("button", name="原件第 2 页", exact=True).click()
    expect(image).to_have_attribute("alt", title + ".pdf 原件第 2 页")
    expect(page.get_by_label(f"编辑第 {second_title + 1} 块", exact=True)).to_be_visible()
    pane.get_by_role("button", name="定位第 2 页对应的整理稿").click()
    expect(page.get_by_label(f"编辑第 {second_title + 2} 块", exact=True)).to_be_focused()
    expect(pane.locator("mark")).to_have_text("PageTwo")
    page.wait_for_function("document.querySelector('.source-witness img')?.naturalWidth > 0")
    field = page.locator(".editable-blocks article")
    left, right = field.bounding_box(), pane.bounding_box()
    assert right["x"] >= left["x"] + left["width"] - 1
    page.set_viewport_size({"width": 390, "height": 844})
    left, right = field.bounding_box(), pane.bounding_box()
    assert right["y"] >= left["y"] + left["height"] - 1 and right["width"] <= 390
    nav.get_by_role("button", name="收起原件对照").focus()
    page.keyboard.press("s")
    expect(pane).not_to_be_visible()
    print("Passed synchronized Unicode selection, chapter/page navigation, PDF page images and mobile layout.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--browser", required=True)
    args = parser.parse_args()
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=args.browser)
        run(browser.new_page(viewport={"width": 1440, "height": 900}), args.base_url)
        browser.close()
