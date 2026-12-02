"""Optional real OCR integration, using only generated pages."""
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from yuecang.application.service import Workbench


def _require_tesseract(*languages):
    executable = shutil.which("tesseract")
    if executable is None:
        pytest.skip("Optional Tesseract is not installed")
    available = subprocess.run([executable, "--list-langs"], capture_output=True, text=True, check=True).stdout.splitlines()
    if not set(languages).issubset(available):
        pytest.skip("Required optional OCR language packs are not installed")


def test_real_tesseract_image_and_scanned_pdf(tmp_path, monkeypatch):
    _require_tesseract("eng")
    font_path = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    font = ImageFont.truetype(str(font_path), 40) if font_path.exists() else ImageFont.load_default(size=40)
    picture = Image.new("RGB", (900, 220), "white")
    ImageDraw.Draw(picture).text((30, 60), "WATER 250 mL EVERY WEEK", fill="black", font=font)
    image_path, pdf_path = tmp_path / "synthetic.png", tmp_path / "synthetic.pdf"
    picture.save(image_path)
    picture.save(pdf_path, "PDF", resolution=150)
    monkeypatch.setenv("YUECANG_OCR_LANG", "eng")
    wb = Workbench(tmp_path / "project")
    for path in (image_path, pdf_path):
        source = wb.source(wb.import_file(path, ocr=True)["source_id"])
        text = " ".join(block["text"] for block in source["blocks"])
        assert "WATER" in text and "250" in text
        assert any(block.get("attributes", {}).get("ocr") for block in source["blocks"])
        assert any(block["resources"] for block in source["blocks"])
        assert any(issue["code"] == "ocr_review_required" for issue in source["issues"])


def test_real_tesseract_default_language_reads_chinese_and_english(tmp_path, monkeypatch):
    _require_tesseract("chi_sim", "eng")
    font_path = Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc")
    if not font_path.is_file():
        pytest.skip("Optional Noto CJK fixture font is not installed")
    font = ImageFont.truetype(str(font_path), 68, index=2)
    picture = Image.new("RGB", (1200, 340), "white")
    draw = ImageDraw.Draw(picture)
    draw.text((50, 45), "中文阅读测试", fill="black", font=font)
    draw.text((50, 160), "WATER 250 mL EVERY WEEK", fill="black", font=font)
    asset = tmp_path / "bilingual.png"
    picture.save(asset)
    monkeypatch.delenv("YUECANG_OCR_LANG", raising=False)
    wb = Workbench(tmp_path / "project")
    source = wb.source(wb.import_file(asset, ocr=True)["source_id"])
    text = "".join("".join(block["text"].split()) for block in source["blocks"])
    assert "中文阅读" in text and "WATER250" in text
    assert any(issue["code"] == "ocr_review_required" for issue in source["issues"])
