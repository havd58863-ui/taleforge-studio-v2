"""Picture-book production defaults follow the approved KDP square trim contract."""

from __future__ import annotations

from io import BytesIO

from PIL import Image, ImageDraw

from app.services.art_pipeline_service import ArtPipelineService
from app.services.ebook_service import EbookService, EbookValidationError
from app.services.image_prompt_compiler import ImagePromptCompiler
from app.services.page_layout_service import (
    DEFAULT_TRIM,
    KDP_BLEED_MM,
    PageLayoutService,
)
from app.services.studio_service import StudioService


def test_default_picture_book_trim_is_kdp_square_with_exact_bleed():
    assert DEFAULT_TRIM == "US_8_5_X_8_5"
    right = PageLayoutService.build_interior_layout(
        DEFAULT_TRIM, side="right", page_type="full_bleed", bleed_mm=KDP_BLEED_MM
    )
    left = PageLayoutService.build_interior_layout(
        DEFAULT_TRIM, side="left", page_type="full_bleed", bleed_mm=KDP_BLEED_MM
    )
    assert right.trim_box_mm[2] - right.trim_box_mm[0] == 215.9
    assert right.trim_box_mm[3] - right.trim_box_mm[1] == 215.9
    assert right.page_px == left.page_px == (2588, 2625)
    assert right.trim_box_px == (0, 38, 2550, 2588)
    assert left.trim_box_px == (38, 38, 2588, 2588)
    assert right.bleed_mm == KDP_BLEED_MM == 3.175
    assert right.bleed_edges_mm["left"] == 0.0
    assert right.bleed_edges_mm["right"] == 3.175
    assert left.bleed_edges_mm["left"] == 3.175
    assert left.bleed_edges_mm["right"] == 0.0


def test_studio_assigns_square_trim_only_when_book_has_no_explicit_trim():
    service = object.__new__(StudioService)
    default_book = {"pages": []}
    service._attach_structure(default_book)
    assert default_book["trim_size"] == "US_8_5_X_8_5"

    explicit_book = {"pages": [], "trim_size": "US_6_X_9"}
    service._attach_structure(explicit_book)
    assert explicit_book["trim_size"] == "US_6_X_9"


def test_outer_bleed_side_tracks_physical_page_and_reading_direction():
    assert ArtPipelineService._outer_side_for_page(5, "ltr") == "right"
    assert ArtPipelineService._outer_side_for_page(6, "ltr") == "left"
    assert ArtPipelineService._outer_side_for_page(5, "rtl") == "left"
    assert ArtPipelineService._outer_side_for_page(6, "rtl") == "right"


def test_page_prompt_keeps_critical_action_clear_of_binding_gutter():
    compiled = ImagePromptCompiler().compile(
        {"summary": "Maya finds a glowing seed", "shot_type": "wide", "gutter_side": "left"},
        width_px=2588,
        height_px=2625,
    )
    assert "left binding gutter" in compiled.positive
    assert "inside the left binding gutter" in compiled.negative


def test_cover_wrap_panel_order_and_barcode_corner_follow_reading_direction():
    ltr = PageLayoutService.build_cover_layout(
        "US_8_5_X_8_5", page_count=32, reading_direction="ltr"
    )
    rtl = PageLayoutService.build_cover_layout(
        "US_8_5_X_8_5", page_count=32, reading_direction="rtl"
    )
    assert ltr.back.x_mm < ltr.front.x_mm
    assert ltr.barcode_side == "right"
    assert rtl.front.x_mm < rtl.back.x_mm
    assert rtl.barcode_side == "left"


def test_epub_single_page_crop_removes_print_bleed(tmp_path):
    layout = PageLayoutService.build_interior_layout(
        "US_8_5_X_8_5", side="right", page_type="full_bleed", bleed_mm=KDP_BLEED_MM
    )
    image = Image.new("RGB", layout.page_px, (220, 20, 20))
    ImageDraw.Draw(image).rectangle(layout.trim_box_px, fill=(20, 210, 40))
    source = tmp_path / "page.png"
    image.save(source)

    encoded = EbookService._image_bytes(
        str(source),
        (100, 100),
        crop_box=layout.trim_box_px,
        expected_size=layout.page_px,
        strict=True,
        quality=95,
    )
    with Image.open(BytesIO(encoded)) as result:
        corner = result.convert("RGB").getpixel((2, 2))
        assert corner[1] > 150 and corner[0] < 80


def test_epub_spread_crop_uses_trim_area_not_bleed(tmp_path):
    layout = PageLayoutService.build_spread_canvas_layout(
        "US_8_5_X_8_5", bleed_mm=KDP_BLEED_MM
    )
    image = Image.new("RGB", layout.page_px, (220, 20, 20))
    ImageDraw.Draw(image).rectangle(layout.trim_box_px, fill=(20, 210, 40))
    source = tmp_path / "spread.png"
    image.save(source)
    x0, y0, x1, y1 = layout.trim_box_px
    half = (x1 - x0) // 2

    for side, crop_box in (
        ("left", (x0, y0, x0 + half, y1)),
        ("right", (x0 + half, y0, x1, y1)),
    ):
        encoded = EbookService._image_bytes(
            str(source),
            (100, 100),
            split_side=side,
            crop_box=crop_box,
            expected_size=layout.page_px,
            strict=True,
            quality=95,
        )
        with Image.open(BytesIO(encoded)) as result:
            corner = result.convert("RGB").getpixel((2, 2))
            assert corner[1] > 150 and corner[0] < 80


def test_epub_strict_mode_rejects_wrong_source_pixel_geometry(tmp_path):
    source = tmp_path / "wrong-size.png"
    Image.new("RGB", (100, 100), (10, 20, 30)).save(source)
    try:
        EbookService._image_bytes(
            str(source),
            (100, 100),
            expected_size=(101, 100),
            strict=True,
        )
    except EbookValidationError as exc:
        assert "geometry mismatch" in str(exc)
    else:
        raise AssertionError("strict EPUB export accepted mismatched source geometry")
