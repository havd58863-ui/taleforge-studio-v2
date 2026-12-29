"""Image-first visual review service tests."""
from __future__ import annotations

import hashlib
import json

from PIL import Image

from app.services.llm_client import LLMResult
from app.services.visual_review_service import VisualReviewService


class FakeVisionLLM:
    available = True

    def complete_vision(self, system, user, image_b64, *, max_tokens=1120):
        assert "IMAGE FIRST" in system
        assert image_b64
        assert max_tokens == 1120
        return LLMResult(
            text=json.dumps(
                {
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
                    "character_count": 1,
                    "observed_shot_type": "wide",
                    "face_area_ratio": 0.08,
                    "subject_area_ratio": 0.18,
                    "severity": "none",
                    "defects": [],
                    "notes": "clean",
                }
            ),
            model="fake-vision",
            provider="ollama",
            latency_ms=12,
        )


def test_visual_review_returns_compact_verdict(tmp_path):
    image = tmp_path / "page_001.png"
    Image.new("RGB", (64, 64), "white").save(image)
    service = VisualReviewService(llm=FakeVisionLLM(), max_visual_tokens=1120)
    review = service.review_page(image, {"page": 1, "text": "Luna lifts the lantern.", "expected_characters": ["Luna"], "shot_spec": {"shot_type": "wide", "subject_scale_target": 0.18}})
    assert review["passed"] is True
    assert review["token_budget"] == 1120
    assert review["page"] == 1
    assert review["image"] == str(image.resolve())
    assert review["image_sha256"] == hashlib.sha256(image.read_bytes()).hexdigest()


def test_visual_review_ignores_front_matter_without_art(tmp_path):
    image = tmp_path / "page_002.png"
    Image.new("RGB", (64, 64), "white").save(image)
    book = {
        "pages": [
            {"page": 1, "text": "Title page"},
            {"page": 2, "text": "Luna lifts the lantern.", "scene": "a lantern", "expected_characters": ["Luna"]},
        ]
    }
    review = VisualReviewService(llm=FakeVisionLLM()).review_book(book, tmp_path)
    assert review["passed"] is True
    assert review["reviewed"] == 1


def test_visual_review_skips_without_a_model(tmp_path):
    image = tmp_path / "page_001.png"
    Image.new("RGB", (64, 64), "white").save(image)
    review = VisualReviewService(llm=None).review_page(image, {"page": 1})
    assert review["passed"] is None
    assert review["skipped"] is True


def test_visual_review_maps_wide_spread_art_to_both_pages(tmp_path):
    Image.new("RGB", (128, 96), "white").save(tmp_path / "wide_008.png")
    manifest = tmp_path / "scene_prompts.json"
    manifest.write_text(
        json.dumps(
            {
                "items": [
                    {
                        "page": 4,
                        "physical_page": 8,
                        "filename": "wide_008.png",
                        "characters": ["Elara"],
                        "shot_spec": {"shot_type": "wide", "subject_scale_target": 0.18},
                    },
                    {
                        "page": 5,
                        "physical_page": 9,
                        "reuse_page": 8,
                        "filename": None,
                        "characters": ["Elara"],
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    book = {
        "pages": [
            {"page": 4, "text": "Elara finds the sock.", "scene": "a sock", "expected_characters": ["Elara"]},
            {"page": 5, "text": "It floats.", "scene": "the sock floats", "expected_characters": ["Elara"]},
        ]
    }
    review = VisualReviewService(llm=FakeVisionLLM()).review_book(
        book, tmp_path, scene_manifest=manifest
    )
    assert review["passed"] is True
    assert review["reviewed"] == 2
    assert all(item["image"].endswith("wide_008.png") for item in review["pages"])
    assert review["pages"][0]["image_sha256"] == review["pages"][1]["image_sha256"]


class StringBoolVisionLLM(FakeVisionLLM):
    def complete_vision(self, system, user, image_b64, *, max_tokens=1120):
        return LLMResult(
            text=json.dumps(
                {
                    "passed": "false",
                    "identity_match": "true",
                    "anatomy_ok": "true",
                    "clothing_ok": "true",
                    "scene_match": "false",
                    "text_area_clear": "true",
                    "environment_visible": "false",
                    "severity": "critical",
                    "defects": ["portrait instead of scene"],
                    "notes": "failed",
                }
            ),
            model="fake-vision",
            provider="ollama",
            latency_ms=12,
        )


def test_visual_review_treats_string_false_as_a_failure(tmp_path):
    image = tmp_path / "page_001.png"
    Image.new("RGB", (64, 64), "white").save(image)
    service = VisualReviewService(llm=StringBoolVisionLLM())
    review = service.review_page(image, {"page": 1, "scene": "a backyard"})
    assert review["passed"] is False
    assert review["scene_match"] is False
    book = {"pages": [{"page": 1, "text": "Tessa waits.", "scene": "a backyard"}]}
    report = service.review_book(book, tmp_path)
    assert report["passed"] is False
    assert len(report["failures"]) == 1


def test_visual_review_never_passes_an_empty_book(tmp_path):
    review = VisualReviewService(llm=FakeVisionLLM()).review_book({"pages": []}, tmp_path)
    assert review["passed"] is False
    assert review["expected_story_pages"] == 0
    assert review["reviewed"] == 0


def test_visual_review_requires_every_story_page_to_be_present(tmp_path):
    image = tmp_path / "page_001.png"
    Image.new("RGB", (64, 64), "white").save(image)
    book = {
        "pages": [
            {"page": 1, "text": "A story page.", "scene": "a meadow", "expected_characters": ["Luna"]},
            {"page": 2, "text": "Another story page.", "scene": "a river"},
        ]
    }
    report = VisualReviewService(llm=FakeVisionLLM()).review_book(book, tmp_path)
    assert report["passed"] is False
    assert report["expected_story_pages"] == 2
    assert report["reviewed"] == 1
    assert len(report["failures"]) == 1
