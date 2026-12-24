"""Phase 1 — per-scene character references, dynamic IP-Adapter scale, isolation."""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image

from app.services.art_pipeline_service import ArtPipelineService
from app.services.character_card_service import CharacterCardService
from app.services.image_engine_service import ImageEngineService
from app.services.writer_feedback_service import WriterFeedbackService


def _image(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), "#AABBCC").save(path)
    return str(path)


def _book() -> dict:
    return {
        "title": "The Lantern Moth",
        "brief": {"style_bible": {"palette": ["#112233", "#EEDDCC"]}},
        "characters": [
            {
                "name": "Elara",
                "slug": "elara",
                "role": "young mapmaker",
                "pronouns": "she/her",
                "visual_summary": "red coat, black curls, brass compass",
            },
            {
                "name": "Fable",
                "slug": "fable",
                "role": "lantern moth",
                "pronouns": "he/him",
                "visual_summary": "pale gold wings, moss-green fur",
            },
        ],
        "pages": [
            {
                "page": 1,
                "text": "Elara lifts the compass.",
                "scene": "a wide establishing view of the lantern forest",
                "camera": "wide establishing",
                "beat": "opening",
            },
            {
                "page": 2,
                "text": "Fable lands on her sleeve.",
                "scene": "close-up of the moth's face",
                "camera": "close-up",
                "beat": "discovery",
            },
            {
                "page": 3,
                "text": "Elara and Fable cross the bridge together.",
                "scene": "medium two-shot at the bridge",
                "camera": "medium",
                "beat": "choice",
            },
        ],
    }


def _manifest(tmp_path: Path) -> tuple[Path, dict]:
    sheet = _image(tmp_path / "references" / "sheet.png")
    elara = _image(tmp_path / "references" / "elara_full.png")
    fable = _image(tmp_path / "references" / "fable_full.png")
    payload = {
        "approved": True,
        "sheet": {"path": sheet},
        "characters": [
            {
                "name": "Elara",
                "slug": "elara",
                "images": {"full": [{"path": elara, "passed": True}]},
            },
            {
                "name": "Fable",
                "slug": "fable",
                "images": {"full": [{"path": fable, "passed": True}]},
            },
        ],
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path, payload


def test_each_scene_gets_its_own_character_reference_and_scale(tmp_path):
    manifest_path, payload = _manifest(tmp_path)
    service = ArtPipelineService(strict=False)
    compiled = service.compile_scene_prompts(
        _book(),
        reference_sheet_path=payload["sheet"]["path"],
        reference_manifest=payload,
    )
    first, second, third = compiled["items"]

    assert first["reference_image_path"] == payload["characters"][0]["images"]["full"][0]["path"]
    assert second["reference_image_path"] == payload["characters"][1]["images"]["full"][0]["path"]
    assert third["reference_image_path"] == payload["sheet"]["path"]

    assert first["ip_adapter_scale"] == 0.45
    assert second["ip_adapter_scale"] == 0.60
    assert third["ip_adapter_scale"] == 0.50
    assert "elara_ref" in first["spec"]["positive"]
    assert "fable_ref" not in first["spec"]["positive"]
    assert "fable_ref" in second["spec"]["positive"]
    assert "elara_ref" not in second["spec"]["positive"]
    assert "elara_ref" in third["spec"]["positive"] and "fable_ref" in third["spec"]["positive"]


class _IsolatedEngine(ImageEngineService):
    def __init__(self) -> None:
        super().__init__()
        self.provider = "fake"
        self.model = "fake"

    @property
    def available(self) -> bool:
        return True

    @property
    def trigger_words(self):
        return []

    def status(self):
        return {"provider": "fake", "available": True, "model": self.model}

    def generate_with_quality(self, prompt, output_path, **kwargs):
        if Path(output_path).name == "page_001.png":
            raise RuntimeError("page one exploded")
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (128, 192), "#CCBBAA").save(output_path)
        return {
            "result": {"path": str(output_path), "provider": "fake"},
            "quality": {"passed": True},
            "attempts": [{"attempt": 1}],
        }


def test_one_failed_page_does_not_abort_the_remaining_pages(tmp_path):
    manifest_path, _ = _manifest(tmp_path)
    service = ArtPipelineService(engine=_IsolatedEngine(), strict=False)
    result = service.generate_book_art(
        _book(),
        str(tmp_path / "out"),
        reference_manifest_path=str(manifest_path),
        generate_covers=False,
        max_retries=0,
    )
    assert result["generated"] is True
    assert result["failed_pages"] == [1]
    first, second, third = result["items"]
    assert first["image"] is None and "page one exploded" in first["error"]
    assert second["image"] is not None
    assert third["image"] is not None


def test_character_cards_are_normalised_and_approved():
    cards = CharacterCardService.approve(
        [{"name": "Elara", "role": "young mapmaker", "pronouns": "she/her",
          "visual_summary": "red coat, black curls"}]
    )
    assert cards[0]["approved"] is True
    assert cards[0]["slug"] == "elara"
    assert "red coat" in CharacterCardService.prompt_block(cards)


def test_writer_feedback_round_trip(tmp_path):
    service = WriterFeedbackService(path=tmp_path / "feedback.jsonl")
    service.record_repair(
        page=4,
        system="system",
        user="editor note",
        rejected="weak line",
        accepted="stronger line",
        issues=["no_sensory_detail"],
        character_cards=[{"name": "Elara"}],
        book="The Lantern Moth",
    )
    records = service.records()
    assert len(records) == 1
    assert records[0]["assistant"] == "stronger line"
    assert service.best_examples(limit=3)[0]["assistant"] == "stronger line"


def test_writer_feedback_examples_stay_compact_when_editor_notes_nest(tmp_path):
    service = WriterFeedbackService(path=tmp_path / "feedback.jsonl")
    service.record_repair(
        page=4,
        system="system",
        user="x" * 50000,
        rejected="weak line",
        accepted="stronger line",
        issues=["no_sensory_detail"],
        character_cards=[{"name": "Elara"}],
        book="The Lantern Moth",
    )
    text = WriterFeedbackService.format_examples(service.best_examples(limit=1))
    assert "stronger line" in text
    assert len(text) < 2000
