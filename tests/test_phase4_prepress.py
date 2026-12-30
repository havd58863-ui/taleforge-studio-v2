"""Phase 4 — print geometry, PDF/X prepress, barcodes, and preflight."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from reportlab.lib.colors import CMYKColor
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from app.services.book_structure_service import BookStructureService
from app.services.page_layout_service import (
    KDP_BLEED_MM,
    PageLayoutService,
)
from app.services.prepress_service import (
    PrepressService,
    isbn13_check_digit,
    normalize_isbn,
    validate_isbn13,
)
from app.services.render_service import RenderService

ROOT = Path(__file__).resolve().parents[1]
STORY = [
    f"Page {index} follows Luna through the lantern forest with a brave heart."
    for index in range(1, 25)
]
BEATS = (
    ["hollow", "hollow"]
    + ["inciting"] * 3
    + ["refusal"] * 3
    + ["first_attempt"] * 3
    + ["dark_moment"] * 3
    + ["turn"] * 2
    + ["climax"] * 3
    + ["resolution"] * 2
    + ["image_of_hope"] * 3
)


def _structure(direction: str = "ltr"):
    return BookStructureService().build(
        "Luna and the Lantern Forest",
        STORY,
        "en",
        subtitle="A brave little light",
        beats=BEATS,
        scenes=STORY,
        reading_direction=direction,
    )


def test_spread_canvas_geometry_uses_both_outer_bleeds():
    layout = PageLayoutService.build_spread_canvas_layout(trim_size="US_6_X_9")
    assert layout.page_box_mm == pytest.approx((311.15, 234.95), abs=0.01)
    assert layout.trim_box_mm == pytest.approx((KDP_BLEED_MM, KDP_BLEED_MM, 311.15 - KDP_BLEED_MM, 231.775), abs=0.01)
    assert layout.bleed_edges_mm == pytest.approx(
        {"left": KDP_BLEED_MM, "right": KDP_BLEED_MM, "bottom": KDP_BLEED_MM, "top": KDP_BLEED_MM}
    )
    assert not layout.warnings


def test_cover_geometry_barcode_side_and_spine_policy():
    spec = PageLayoutService.build_cover_layout(trim_size="US_6_X_9", page_count=32, barcode_side="right", bleed_mm=KDP_BLEED_MM)
    assert spec.wrap_width_mm == pytest.approx(2 * (KDP_BLEED_MM + 152.4) + 32 * 0.0572, abs=0.01)
    assert spec.barcode_side == "right"
    assert spec.barcode.x_mm > spec.back.x_mm + spec.back.width_mm / 2
    assert not spec.spine_text_allowed

    mirrored = PageLayoutService.build_cover_layout(trim_size="US_6_X_9", page_count=32, barcode_side="left", bleed_mm=KDP_BLEED_MM)
    assert mirrored.barcode.x_mm == pytest.approx(spec.back.x_mm + 6.35)


def test_rtl_structure_moves_spread_text_to_the_right_page():
    structure = _structure("rtl")
    left = next(page for page in structure.pages if page.spread == "left")
    right = next(page for page in structure.pages if page.spread == "right")
    assert left.spread_text is False
    assert right.spread_text is True
    assert left.text == "" and left.scene == ""
    assert right.text
    assert right.scene


def test_interior_pdfx_boxes_and_preflight(tmp_path):
    structure = _structure()
    renderer = RenderService(str(tmp_path))
    path = renderer.render_picture_book_pdf(
        [page.to_dict() for page in structure.pages],
        output_name="interior.pdf",
        title=structure.title,
        trim_size="US_6_X_9",
        prepress=PrepressService(strict=False),
    )

    report = renderer.last_layout_report
    assert report["pages"] == 32
    assert report["reading_direction"] == "ltr"
    assert report["prepress"]["pdfx"] == "PDF/X-1a:2001"
    assert report["prepress"]["ink"]["passed"] is True
    assert report["prepress"]["ink"]["max_tic_pct"] <= 240
    assert report["trim_boxes_mm"][0][0] == 0.0
    assert report["trim_boxes_mm"][1][0] == KDP_BLEED_MM

    result = subprocess.run(
        [
            sys.executable,
            "scripts/preflight.py",
            "--pdf", path,
            "--kind", "interior",
            "--trim", "US_6_X_9",
            "--require-pdfx",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert "trim boxes    : consistent" in result.stdout
    assert "verdict       : PASS" in result.stdout


def test_wrap_cover_blank_zone_and_embedded_vector_barcode(tmp_path):
    renderer = RenderService(str(tmp_path))
    prepress = PrepressService(strict=False)

    blank = renderer.render_wrap_cover_pdf(
        "Luna and the Lantern Forest",
        subtitle="A brave little light",
        author="TaleForge Studio",
        back_blurb="A gentle story about courage and finding your own light. " * 4,
        page_count=32,
        barcode_mode="kdp_blank",
        prepress=prepress,
        output_name="cover_blank.pdf",
    )
    assert blank["barcode"]["embedded"] is False
    blank_check = subprocess.run(
        [
            sys.executable,
            "scripts/preflight.py",
            "--pdf", blank["path"],
            "--kind", "cover",
            "--page-count", "32",
            "--barcode-mode", "kdp_blank",
            "--require-pdfx",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert blank_check.returncode == 0, blank_check.stderr + blank_check.stdout
    assert "barcode zone  : clear" in blank_check.stdout

    embedded = renderer.render_wrap_cover_pdf(
        "Luna and the Lantern Forest",
        subtitle="A brave little light",
        author="TaleForge Studio",
        back_blurb="A gentle story about courage and finding your own light. " * 4,
        page_count=32,
        barcode_mode="embedded",
        isbn="978-0-306-40615-7",
        prepress=prepress,
        output_name="cover_embedded.pdf",
    )
    assert embedded["barcode"]["embedded"] is True
    assert embedded["barcode"]["vector"] is True
    assert embedded["barcode"]["isbn"] == "9780306406157"

    with pytest.raises(ValueError, match="valid ISBN-13"):
        renderer.render_wrap_cover_pdf(
            "Bad barcode",
            page_count=32,
            barcode_mode="embedded",
            isbn="9780306406158",
            prepress=prepress,
            output_name="bad_cover.pdf",
        )


def test_isbn_helpers_and_k_only_tic(tmp_path):
    assert normalize_isbn("978-0-306-40615-7") == "9780306406157"
    assert isbn13_check_digit("978030640615") == "7"
    assert validate_isbn13("9780306406157")
    assert not validate_isbn13("9780306406158")

    source = tmp_path / "k_only.pdf"
    pdf = canvas.Canvas(str(source), pagesize=(100 * mm, 100 * mm))
    pdf.setFillColor(CMYKColor(0, 0, 0, 1))
    pdf.rect(0, 0, 100 * mm, 100 * mm, fill=1, stroke=0)
    pdf.showPage()
    pdf.setFillColor(CMYKColor(0.8, 0.8, 0.8, 0.2))
    pdf.rect(0, 0, 100 * mm, 100 * mm, fill=1, stroke=0)
    pdf.showPage()
    pdf.save()

    ink = PrepressService(strict=False).measure_pdf_ink(str(source))
    assert ink["available"] is True
    assert len(ink["separation_pages"]) == 2
    assert ink["max_tic_pct"] == pytest.approx(260.0, abs=2.0)
    assert ink["passed"] is False



def test_apply_boxes_uses_persisted_media_bounds_for_cover_bleedbox(tmp_path):
    import pymupdf

    spec = PageLayoutService.build_cover_layout(
        trim_size="US_6_X_9",
        page_count=32,
        bleed_mm=KDP_BLEED_MM,
    )
    pdf_path = tmp_path / "cover-boxes.pdf"
    page_size = (
        spec.wrap_width_mm * 72 / 25.4,
        spec.wrap_height_mm * 72 / 25.4,
    )
    pdf = canvas.Canvas(str(pdf_path), pagesize=page_size)
    pdf.drawString(20, 20, "cover")
    pdf.showPage()
    pdf.save()

    PrepressService.apply_boxes(
        str(pdf_path),
        PrepressService.boxes_for_cover(spec),
    )

    document = pymupdf.open(pdf_path)
    try:
        page = document[0]
        media = page.mediabox
        bleed = page.bleedbox
        trim = page.trimbox
        assert media.contains(bleed)
        assert media.contains(trim)
        assert bleed == page.cropbox
        assert trim.width < bleed.width
        assert trim.height < bleed.height
    finally:
        document.close()
