"""Picture-book production defaults follow the approved KDP square trim contract."""

from __future__ import annotations

from app.services.page_layout_service import (
    DEFAULT_TRIM,
    KDP_BLEED_MM,
    PageLayoutService,
)
from app.services.studio_service import StudioService


def test_default_picture_book_trim_is_kdp_square_with_exact_bleed():
    assert DEFAULT_TRIM == "US_8_5_X_8_5"
    layout = PageLayoutService.build_layout(page_type="full_bleed", bleed_mm=KDP_BLEED_MM)
    assert layout.trim_w_mm == 215.9
    assert layout.trim_h_mm == 215.9
    assert layout.bleed_mm == KDP_BLEED_MM == 3.175


def test_studio_assigns_square_trim_only_when_book_has_no_explicit_trim():
    service = object.__new__(StudioService)
    default_book = {"pages": []}
    service._attach_structure(default_book)
    assert default_book["trim_size"] == "US_8_5_X_8_5"

    explicit_book = {"pages": [], "trim_size": "US_6_X_9"}
    service._attach_structure(explicit_book)
    assert explicit_book["trim_size"] == "US_6_X_9"
