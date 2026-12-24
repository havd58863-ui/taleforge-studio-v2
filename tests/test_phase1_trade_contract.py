"""Phase 1 gate: 32-page trade contract, spread text integrity, coloring dedupe."""
from __future__ import annotations

import re

import pymupdf
from PIL import Image

from app.content.library_texts import REFRAIN, STORY, SUBTITLES, TITLES
from app.services.book_structure_service import BookStructureService
from app.services.render_service import RenderService
from app.services.story_director_service import StoryDirectorService

IDEA = {
    "title": "Luna and the Lantern Forest",
    "setting": "A forest of lanterns at dusk",
    "world": "A forest where every path is lit by a shared lantern",
    "central_conflict": "Luna must give her own light to fill a dark lantern",
    "lesson_value": "Courage is choosing to share",
}


def _normalize(text: str) -> str:
    text = text.replace("\u00ad", "")
    text = re.sub(r"-\s*\n\s*", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _structure():
    brief = StoryDirectorService().build_trade_brief(
        IDEA, 3, 8, language="en", refrain=REFRAIN["en"]
    )
    beats = [beat.name for beat in brief.beats for _ in beat.pages]
    structure = BookStructureService().build(
        TITLES["en"], STORY["en"], language="en",
        subtitle=SUBTITLES["en"], beats=beats,
    )
    return structure


def _images(structure, tmp_path):
    page_img = tmp_path / "page.png"
    Image.new("RGB", (600, 900), (200, 220, 200)).save(page_img)
    wide_img = tmp_path / "wide.png"
    Image.new("RGB", (1200, 900), (180, 200, 230)).save(wide_img)
    images = []
    for page in structure.pages:
        if page.kind != "story":
            images.append(None)
        elif page.spread in ("left", "right"):
            images.append(str(wide_img))
        else:
            images.append(str(page_img))
    return images


def test_trade_contract_is_4_24_4_and_spreads_hit_the_peaks():
    structure = _structure()
    assert structure.page_count == 32
    assert [page.kind for page in structure.pages[:4]] == [
        "half_title", "title_page", "copyright", "dedication",
    ]
    assert [page.kind for page in structure.pages[-4:]] == [
        "the_end", "about_author", "colophon", "final_blank",
    ]
    assert len(BookStructureService.story_only(structure)) == 24
    assert len(structure.spread_pairs) == 2

    by_page = {page.page: page for page in structure.pages}
    for left, right in structure.spread_pairs:
        left_page, right_page = by_page[left], by_page[right]
        assert left_page.spread == "left"
        assert right_page.spread == "right"
        assert left_page.beat in {"climax", "image_of_hope"}
        assert right_page.beat == left_page.beat
        assert left_page.text.strip()
        assert right_page.text == ""
        assert left_page.scene.strip()


def test_rendered_pdf_contains_all_24_story_texts(tmp_path):
    structure = _structure()
    renderer = RenderService(str(tmp_path))
    path = renderer.render_picture_book_pdf(
        [page.to_dict() for page in structure.pages],
        "trade.pdf",
        title=TITLES["en"],
        page_images=_images(structure, tmp_path),
    )
    assert renderer.last_layout_report["overflow"] == []

    with pymupdf.open(path) as document:
        assert len(document) == 32
        pdf_text = _normalize("\n".join(page.get_text() for page in document))

    for story_text in STORY["en"]:
        assert _normalize(story_text) in pdf_text, story_text


def test_coloring_book_deduplicates_spread_images(tmp_path):
    image = tmp_path / "line.png"
    Image.new("RGB", (600, 600), (255, 255, 255)).save(image)
    pages = [
        {"kind": "title", "text": "Colour Luna's forest"},
        {"page": 1, "image": str(image)},
        {"page": 2, "image": str(image)},
    ]
    renderer = RenderService(str(tmp_path))
    path = renderer.render_coloring_book_pdf(pages, "coloring.pdf", "Coloring Book")
    assert renderer.last_layout_report["pages"] == 2
    with pymupdf.open(path) as document:
        assert len(document) == 2
