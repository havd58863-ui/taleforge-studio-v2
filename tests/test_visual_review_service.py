"""Fail-closed visual review tests for anatomy, identity and exact cast counts."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from app.services.visual_review_service import VisualReviewService


class _FakeVisionLLM:
    available = True

    def __init__(self, payload):
        self.payload = payload
        self.user_prompt = ""
        self.calls = 0

    def complete_vision(self, *args, **kwargs):
        self.calls += 1
        if len(args) > 1:
            self.user_prompt = str(args[1])
        else:
            self.user_prompt = str(kwargs.get("user_prompt", ""))
        return SimpleNamespace(text=json.dumps(self.payload), model="test-vision", latency_ms=1)


def _valid_payload(**overrides):
    payload = {
        "passed": True,
        "identity_match": True,
        "anatomy_ok": True,
        "clothing_ok": True,
        "scene_match": True,
        "text_area_clear": True,
        "environment_visible": True,
        "focal_point_present": True,
        "style_match": True,
        "composition_ok": True,
        "character_count": 2,
        "observed_shot_type": "wide",
        "face_area_ratio": 0.08,
        "subject_area_ratio": 0.18,
        "defects": [],
        "notes": [],
    }
    payload.update(overrides)
    return payload


def _image(path: Path) -> Path:
    Image.new("RGB", (96, 96), (120, 80, 40)).save(path)
    return path


def test_visual_review_rejects_anatomy_failure_even_when_model_claims_passed(tmp_path):
    service = VisualReviewService(llm=_FakeVisionLLM(_valid_payload(anatomy_ok=False)))
    result = service.review_page(
        _image(tmp_path / "page.png"),
        {
            "page": 1,
            "scene": "Maya and Noor cross the forest bridge",
            "expected_characters": ["Maya", "Noor"],
            "shot_spec": {"shot_type": "wide", "subject_scale_target": 0.18},
        },
        prompt={"positive": "storybook forest bridge"},
    )

    assert result["passed"] is False
    assert any("anatomy_ok" in defect for defect in result["defects"])


def test_visual_review_rejects_missing_required_boolean_checks(tmp_path):
    payload = _valid_payload()
    payload.pop("identity_match")
    result = VisualReviewService(llm=_FakeVisionLLM(payload)).review_page(
        _image(tmp_path / "page.png"),
        {
            "page": 1,
            "scene": "Maya crosses the forest bridge",
            "expected_characters": ["Maya"],
            "shot_spec": {"shot_type": "wide", "subject_scale_target": 0.18},
        },
        prompt={"positive": "storybook forest bridge"},
    )

    assert result["passed"] is False
    assert any("identity_match" in defect for defect in result["defects"])


def test_visual_review_rejects_wrong_character_count(tmp_path):
    result = VisualReviewService(
        llm=_FakeVisionLLM(_valid_payload(character_count=1))
    ).review_page(
        _image(tmp_path / "page.png"),
        {
            "page": 1,
            "scene": "Maya and Noor cross the forest bridge",
            "expected_characters": ["Maya", "Noor"],
            "shot_spec": {"shot_type": "wide", "subject_scale_target": 0.18},
        },
        prompt={"positive": "storybook forest bridge"},
    )

    assert result["passed"] is False
    assert result["expected_character_count"] == 2
    assert result["observed_character_count"] == 1


def test_visual_review_requires_expected_cast_and_exact_shot_metadata(tmp_path):
    payload = _valid_payload()
    payload.pop("observed_shot_type")
    result = VisualReviewService(llm=_FakeVisionLLM(payload)).review_page(
        _image(tmp_path / "page.png"),
        {
            "page": 1,
            "scene": "Maya crosses the forest bridge",
            "shot_spec": {"shot_type": "wide", "subject_scale_target": 0.18},
        },
        prompt={"positive": "storybook forest bridge"},
    )

    assert result["passed"] is False
    assert any("expected character" in defect.lower() for defect in result["defects"])
    assert any("observed_shot_type" in defect for defect in result["defects"])


def test_review_book_uses_scene_manifest_cast_as_expected_characters(tmp_path):
    art_dir = tmp_path / "art"
    art_dir.mkdir()
    _image(art_dir / "page_001.png")
    manifest = {
        "items": [
            {
                "page": 1,
                "filename": "page_001.png",
                "characters": ["Maya", "Noor"],
                "shot_spec": {"shot_type": "wide", "subject_scale_target": 0.18},
                "spec": {"positive": "storybook forest bridge"},
            }
        ]
    }
    manifest_path = tmp_path / "scene_prompts.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    llm = _FakeVisionLLM(_valid_payload())
    result = VisualReviewService(llm=llm).review_book(
        {"title": "Forest Bridge", "pages": [{"page": 1, "scene": "Maya and Noor cross"}]},
        art_dir,
        scene_manifest=manifest_path,
    )

    assert result["passed"] is True
    assert result["pages"][0]["expected_character_count"] == 2
    assert "Maya, Noor" in llm.user_prompt



def test_spread_visual_review_uses_one_call_and_the_union_of_both_pages_cast(tmp_path):
    art_dir = tmp_path / "art"
    art_dir.mkdir()
    _image(art_dir / "spread_001_002.png")
    manifest = {
        "items": [
            {
                "page": 1,
                "filename": "spread_001_002.png",
                "characters": ["Maya"],
                "shot_spec": {"shot_type": "wide", "subject_scale_target": 0.18},
                "spec": {"positive": "Maya opens the lantern"},
            },
            {
                "page": 2,
                "filename": "spread_001_002.png",
                "reuse_page": 1,
                "characters": ["Maya", "Noor"],
                "spec": {"positive": "Noor joins Maya"},
            },
        ]
    }
    manifest_path = tmp_path / "scene_prompts.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    llm = _FakeVisionLLM(_valid_payload())
    result = VisualReviewService(llm=llm).review_book(
        {
            "title": "Lantern",
            "pages": [
                {"page": 1, "scene": "Maya opens the lantern", "text": "Maya opens it."},
                {"page": 2, "scene": "Noor joins Maya", "text": "Noor joins her."},
            ],
        },
        art_dir,
        scene_manifest=manifest_path,
    )

    assert result["passed"] is True
    assert result["reviewed"] == 2
    assert len(result["pages"]) == 2
    assert llm.calls == 1
    assert all(page["expected_character_count"] == 2 for page in result["pages"])
    assert all(page["spread_pages"] == [1, 2] for page in result["pages"])
    assert "Maya opens the lantern" in llm.user_prompt
    assert "Noor joins Maya" in llm.user_prompt


def test_visual_review_rejects_portrait_scale_in_a_planned_wide_scene(tmp_path):
    payload = _valid_payload(face_area_ratio=0.62, subject_area_ratio=0.74)
    result = VisualReviewService(llm=_FakeVisionLLM(payload)).review_page(
        _image(tmp_path / "page.png"),
        {
            "page": 1,
            "scene": "Maya and Noor cross the forest bridge",
            "expected_characters": ["Maya", "Noor"],
            "shot_spec": {"shot_type": "wide", "subject_scale_target": 0.18},
        },
        prompt={"positive": "wide forest bridge scene"},
    )

    assert result["passed"] is False
    assert any("portrait guard" in defect for defect in result["defects"])
    assert any("subject too dominant" in defect for defect in result["defects"])
