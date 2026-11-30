import io

from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from yuecang.api import create_app
from yuecang.application.service import Workbench
from yuecang.formats.page_preview import MAX_SIDE


def test_evidence_preview_uses_page_of_the_frozen_source_block(tmp_path):
    root = tmp_path / "library"
    wb = Workbench(root)
    pdf = tmp_path / "demo.pdf"
    writer = PdfWriter()
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    font_id = writer._add_object(font)
    for width in (1200, 500):
        page = writer.add_blank_page(width, 120)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_id})})
        content = DecodedStreamObject()
        content.set_data(b"BT /F1 12 Tf 10 40 Td (Original) Tj ET")
        page[NameObject("/Contents")] = writer._add_object(content)
    writer.write(pdf)
    sid = wb.import_file(pdf)["source_id"]
    blocks = [b for b in wb.source(sid)["blocks"] if b["text"] == "Original"]
    client = TestClient(create_app(root, start_worker=False))
    client.get("/api/session")
    sizes = []
    for block in blocks:
        response = client.get(f"/api/sources/{sid}/blocks/{block['id']}/page-preview")
        assert response.status_code == 200, response.text[:300]
        assert response.headers["content-type"] == "image/png"
        with Image.open(io.BytesIO(response.content)) as im:
            assert max(im.size) <= MAX_SIDE
            sizes.append(im.size)
    assert len(sizes) == 2 and sizes[0] != sizes[1]
    assert client.get(f"/api/sources/{sid}/blocks/unrelated/page-preview").status_code == 404
    original = next(b for b in wb.source(sid)["blocks"] if not b.get("locator", {}).get("page"))
    assert client.get(f"/api/sources/{sid}/blocks/{original['id']}/page-preview").status_code == 404
