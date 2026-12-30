"""Publication-grade cover, typography, proofreading and edition guarantees."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from app.services.edition_service import EditionService
from app.services.fonts import FONT_PAIRS, FontBook
from app.services.image_engine_service import ImageEngineService
from app.services.page_layout_service import PageLayoutService
from app.services.proofreading_service import ProofreadingService
from app.services.render_service import RenderService
from app.services.scene_direction_service import SceneDirectionService

ROOT = Path(__file__).resolve().parents[1]


def _wrap_image(path: Path) -> tuple[int, int]:
    spec = PageLayoutService.build_cover_layout("US_6_X_9", 32)
    width, height = spec.page_px
    image = Image.new("RGB", (width, height), "#8fae82")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, int(width * 0.30), height), fill="#b56f4a")
    draw.rectangle((int(width * 0.70), 0, width, height), fill="#4b6f9c")
    draw.ellipse((int(width * 0.42), int(height * 0.30), int(width * 0.55), int(height * 0.55)),
                 fill="#f0c76a")
    image.save(path, dpi=(300, 300))
    return width, height


def test_cover_is_one_seamless_wrap_with_no_barcode_box(tmp_path):
    import pymupdf

    wrap = tmp_path / "cover_wrap.png"
    width, height = _wrap_image(wrap)
    result = RenderService(str(tmp_path)).render_wrap_cover_pdf(
        title="The Quiet Bell",
        subtitle="A story of small courage",
        author="TaleForge Studio",
        back_blurb="A gentle story about listening to the smallest sound.",
        page_count=32,
        trim_size="US_6_X_9",
        wrap_image=str(wrap),
        barcode_mode="kdp_blank",
    )
    assert result["seamless_wrap"] is True
    assert result["barcode_zone_clear"] is True
    assert result["spine_text"] is False
    assert result["crop_marks"] is False
    assert result["spec"]["spine_mm"] == pytest.approx(32 * 0.0572, abs=0.001)

    document = pymupdf.open(result["path"])
    page = document[0]
    assert page.rect.width == pytest.approx(width / 300 * 72, abs=1.0)
    assert page.rect.height == pytest.approx(height / 300 * 72, abs=1.0)
    barcode = result["spec"]["barcode"]
    zone = pymupdf.Rect(
        barcode["x_mm"] * 72 / 25.4,
        page.rect.height - (barcode["y_mm"] + barcode["height_mm"]) * 72 / 25.4,
        (barcode["x_mm"] + barcode["width_mm"]) * 72 / 25.4,
        page.rect.height - barcode["y_mm"] * 72 / 25.4,
    )
    assert not any(pymupdf.Rect(word[:4]).intersects(zone) for word in page.get_text("words"))
    page_area = abs(page.rect.width * page.rect.height)
    for drawing in page.get_drawings():
        rect = drawing.get("rect")
        if rect is None or abs(rect.width * rect.height) >= page_area * 0.9:
            continue
        assert not pymupdf.Rect(rect).intersects(zone), "a drawing occupies the KDP barcode zone"
    document.close()


def test_google_fonts_cover_german_and_spanish_glyphs():
    book = FontBook()
    required = "äöüßáéíóúñ¿¡"
    for family in ("andika", "fredoka", "nunito", "baloo2", "lora", "literata", "playpen", "fraunces", "abeezee", "varelaround"):
        assert family in book.registered, f"{family} is not registered"
        name = book.get("", family=family)
        from reportlab.pdfbase import pdfmetrics

        cmap = pdfmetrics.getFont(name).face.charToGlyph
        missing = [char for char in required if cmap.get(ord(char), 0) == 0]
        assert not missing, f"{family} misses {missing}"
    assert set(FONT_PAIRS) >= {"early_reader", "playful", "warm_story", "clear_classic", "nature_editorial"}


@pytest.mark.skipif(shutil.which("java") is None, reason="LanguageTool Java runtime is not installed")
def test_langtool_detects_deliberate_errors_in_three_languages():
    service = ProofreadingService(strict=False)
    samples = {
        "en": "She go to the park with her frend.",
        "de": "Das Kind geht in die Schule und lernt lesen, aber er kan nicht.",
        "es": "¿Como estas?",
    }
    for language, text in samples.items():
        report = service.check_text(text, language)
        assert report["backend"] == "language_tool_python"
        assert report["critical"] >= 1, f"{language} sample was not caught: {report}"


def test_story_text_has_no_white_panel_and_respects_zone(tmp_path):
    import pymupdf

    image = tmp_path / "page_001.png"
    Image.new("RGB", (1871, 2771), "#6f8fae").save(image)
    pages = [{
        "page": 5, "kind": "story", "page_type": "full_bleed",
        "text": "Mara listens to the bell and follows its clear note into the rain.",
        "scene": "Mara crosses the wet street toward the bell.",
        "text_position": "top", "language": "en", "font_body": "lora",
    }]
    path = RenderService(str(tmp_path)).render_picture_book_pdf(
        pages, output_name="no_box.pdf", page_images=[str(image)], crop_marks=False
    )
    document = pymupdf.open(path)
    page = document[0]
    page_area = abs(page.rect.width * page.rect.height)
    white_boxes = []
    for drawing in page.get_drawings():
        rect = drawing.get("rect")
        if rect is None or abs(rect.width * rect.height) >= page_area * 0.9:
            continue
        fill = drawing.get("fill")
        if str(drawing.get("type", "")) == "f" and fill and all(value > 0.95 for value in fill):
            white_boxes.append(rect)
    assert not white_boxes, f"white text panels remain: {white_boxes}"
    document.close()


class _TranscreationLLM:
    provider = "fake"
    model = "gemma4"
    available = True

    def __init__(self) -> None:
        self.calls = 0

    def complete(self, system, user, **kwargs):
        from app.services.llm_client import LLMResult

        self.calls += 1
        if "semantic fidelity" in system:
            return LLMResult(text='{"score": 96, "issues": []}', model=self.model,
                             provider=self.provider, latency_ms=1)
        language = "de" if "German" in system else "es"
        text = "Das Kind geht nach Hause." if language == "de" else "El niño va a casa."
        pages = []
        for index in range(4):
            pages.append({"page": index + 1, "text": text})
        return LLMResult(text=json.dumps(pages), model=self.model,
                         provider=self.provider, latency_ms=1)


def test_four_editions_reuse_english_images_and_reflow():
    book = {
        "title": "The Quiet Bell",
        "brief": {"refrain": "Ring once, ring true."},
        "pages": [
            {"page": index + 1, "kind": "story", "text": "The child walks home.",
             "image": f"art/page_{index + 1:03d}.png",
             "text_position": "bottom", "shot_spec": {"shot_type": "wide"}}
            for index in range(4)
        ],
    }
    llm = _TranscreationLLM()
    payload = EditionService(llm=llm).build(book)
    assert {edition["code"] for edition in payload["editions"]} == {"de", "es", "de-en", "es-en"}
    assert payload["image_generation_calls"] == 0
    for edition in payload["editions"]:
        assert edition["image_generation_calls"] == 0
        for page in edition["pages"]:
            assert page["image"].startswith("art/")
        assert edition["layout"]["dynamic_reflow"] is True
        assert edition["layout"]["passed"] is True


class _TruncatedTranscreationLLM(_TranscreationLLM):
    def complete(self, system, user, **kwargs):
        from app.services.llm_client import LLMResult

        self.calls += 1
        if "semantic fidelity" in system:
            return LLMResult(text='{"score": 96, "issues": []}', model=self.model,
                             provider=self.provider, latency_ms=1)
        pages = [{"page": index + 1, "text": "Masha"} for index in range(4)]
        return LLMResult(text=json.dumps(pages), model=self.model,
                         provider=self.provider, latency_ms=1)


def test_transcreation_rejects_names_instead_of_page_text():
    book = {
        "title": "The Quiet Bell",
        "pages": [
            {"page": index + 1, "kind": "story",
             "text": "The child walks home through the quiet green forest.",
             "image": f"art/page_{index + 1:03d}.png"}
            for index in range(4)
        ],
    }
    import pytest

    with pytest.raises(ValueError, match="transcreation failed"):
        EditionService(llm=_TruncatedTranscreationLLM()).build(book, editions=["de"])


class _ObjectShapeTranscreationLLM:
    provider = "fake"
    model = "gemma4"
    available = True

    def complete(self, system, user, **kwargs):
        from app.services.llm_client import LLMResult

        if "semantic fidelity" in system:
            return LLMResult(text='{"score": 95, "issues": []}', model=self.model,
                             provider=self.provider, latency_ms=1)
        source = json.loads(user.rsplit("\n\n", 1)[-1])
        return LLMResult(
            text=json.dumps({"pages": [
                {"page": page["page"], "text": "Das Kind geht ruhig nach Hause."}
                for page in source
            ]}),
            model=self.model,
            provider=self.provider,
            latency_ms=1,
        )


def test_transcreation_accepts_object_shape_and_chunks_long_books():
    pages = [
        {"page": index + 1, "text": "The child walks home through the quiet forest."}
        for index in range(10)
    ]
    result = EditionService(llm=_ObjectShapeTranscreationLLM()).transcreate_pages(
        pages, language="de", title="The Quiet Bell"
    )
    assert [page["page"] for page in result] == list(range(1, 11))
    assert all(page["text"] == "Das Kind geht ruhig nach Hause." for page in result)


def test_close_up_budget_and_ip_adapter_subject_mask():
    pages = [{"page": index + 1, "scene": "close on the child's face and eyes",
              "text": "She smiles."} for index in range(24)]
    report = SceneDirectionService().plan_book(pages, page_count=24)
    close_ups = [item for item in report["pages"] if item["shot_type"] == "close_up"]
    assert len(close_ups) <= 3, f"close-up budget exceeded: {len(close_ups)}"
    assert all(item["subject_mask"] for item in report["pages"])
    mask = ImageEngineService._subject_mask(close_ups[0]["subject_mask"], 400, 600)
    assert mask.size == (400, 600)
    assert mask.getextrema() != (0, 0)


def test_proofreading_unavailable_is_not_a_pass(monkeypatch):
    service = ProofreadingService(strict=False)
    monkeypatch.delenv("LANGTOOL_BIN", raising=False)

    def unavailable(_language):
        from app.services.proofreading_service import ProofreadingUnavailable
        raise ProofreadingUnavailable("test backend unavailable")

    monkeypatch.setattr(service, "_tool", unavailable)
    report = service.proofread_pages([{"page": 1, "text": "A clean sentence."}], language="en")
    assert report["available"] is False
    assert report["passed"] is False


def test_unknown_proofreading_language_does_not_fall_back_to_english():
    import pytest
    from app.services.proofreading_service import ProofreadingUnavailable

    with pytest.raises(ProofreadingUnavailable, match="no configured LanguageTool locale"):
        ProofreadingService.language_code("xx")
