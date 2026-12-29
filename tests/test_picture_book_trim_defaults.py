"""Picture-book production defaults follow the approved KDP square trim contract."""

from __future__ import annotations

from app.services.art_pipeline_service import ArtPipelineService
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
