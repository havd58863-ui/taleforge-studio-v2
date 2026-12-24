"""Art-direction contracts: one style, one identity, one shot plan per book."""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image

from app.services.art_pipeline_service import ArtPipelineService
from app.services.character_consistency_service import CharacterConsistencyService
from app.services.image_engine_service import ImageEngineService
from app.services.scene_director_service import SceneDirectionService
from app.services.scene_quality_service import SceneQualityService
from app.services.visual_style_bible_service import VisualStyleBibleService
from app.services.visual_review_service import VisualReviewService


def _image(path: Path, colour: str = "#AABBCC") -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (512, 768), colour).save(path, dpi=(300, 300))
    return str(path)


def _book() -> dict:
    return {
        "title": "The Lantern Forest",
        "brief": {"age_band": "4-8", "style_bible": {"palette": ["#20343a", "#d9a441", "#f2e4c9"]}},
        "characters": [
            {
                "name": "Luna",
                "slug": "luna",
                "role": "young explorer",
                "hair": "curly chestnut hair",
                "outfit": "forest-green pinafore dress",
                "visual_summary": "a six-year-old girl with curly chestnut hair and a forest-green pinafore dress",
            },
            {
                "name": "Pip",
                "slug": "pip",
                "role": "lantern spirit",
                "species": "lantern spirit",
                "visual_summary": "a palm-sized round lantern spirit with amber glow and moth wings",
            },
        ],
        "pages": [
            {
                "page": 1,
                "scene": "a wide establishing view of the lantern forest at dawn, Luna and Pip small beneath the trees",
                "text": "Luna stepped into the lantern forest.",
                "beat": "opening",
            },
            {
                "page": 2,
                "scene": "close on Luna's worried face as Pip's light pulses across her cheeks",
                "text": "The light flickered.",
                "beat": "first_attempt",
            },
            {
                "page": 3,
                "scene": "medium two-shot of Luna and Pip at the cottage door",
                "text": "They knocked together.",
                "beat": "resolution",
            },
        ],
    }


def _manifest(tmp_path: Path) -> dict:
    return {
        "approved": True,
        "sheet": {"path": _image(tmp_path / "references" / "sheet.png", "#DDCCBB")},
        "characters": [
            {
                "name": "Luna",
                "slug": "luna",
                "approved": True,
                "images": {
                    "close": [{"path": _image(tmp_path / "references" / "luna_close.png", "#CC9977"), "passed": True}],
                    "full": [{"path": _image(tmp_path / "references" / "luna_full.png", "#996633"), "passed": True}],
                },
            },
            {
                "name": "Pip",
                "slug": "pip",
                "approved": True,
                "images": {
                    "close": [{"path": _image(tmp_path / "references" / "pip_close.png", "#EEDD66"), "passed": True}],
                    "full": [{"path": _image(tmp_path / "references" / "pip_full.png", "#AA8833"), "passed": True}],
                },
            },
        ],
    }


def test_style_bible_is_one_valid_fingerprinted_contract():
    service = VisualStyleBibleService()
    first = service.build(_book())
    second = service.build(_book())
    assert first["fingerprint"] == second["fingerprint"]
    assert first["prompt_clause"].count("palette") == 0  # palette is a separate scene segment
    assert VisualStyleBibleService.validate(first) == []


def test_consistency_uses_view_anchor_and_clean_cast_composite(tmp_path):
    manifest = _manifest(tmp_path)
    consistency = CharacterConsistencyService().build(
        _book(), manifest, manifest["sheet"]["path"], tmp_path / "art"
    )
    service = CharacterConsistencyService()
    wide = service.resolve_page(_book(), ["Luna"], "wide", consistency, tmp_path / "art")
    close = service.resolve_page(_book(), ["Luna"], "close_up", consistency, tmp_path / "art")
    cast = service.resolve_page(_book(), ["Luna", "Pip"], "wide", consistency, tmp_path / "art")
    assert wide["path"].endswith("luna_full.png")
    assert close["path"].endswith("luna_close.png")
    assert cast["kind"] == "cast_composite"
    assert Path(cast["path"]).exists()
    with Image.open(cast["path"]) as composite:
        assert composite.width > composite.height


def test_prompt_keeps_scene_identity_and_style_in_the_clip_budget():
    compiled = ArtPipelineService(strict=False).compile_scene_prompts(_book())
    wide = compiled["items"][0]["spec"]["positive"]
    close = compiled["items"][1]["spec"]["positive"]
    for positive in (wide, close):
        assert "[luna_ref]" in positive
        assert "soft watercolour" in positive
        assert len(positive.split()) > 12
        assert compiled["items"][0]["spec"]["tokens_estimate"] <= 80
    assert "wide shot" in wide
    assert "close-up" in close
    assert compiled["shot_plan"]["distribution"]["extreme_wide"] >= 1


def test_directed_repair_pulls_back_a_portrait_and_adds_a_negative():
    review = {
        "passed": False,
        "failures": [{
            "page": 1,
            "observed_shot_type": "close_up",
            "defects": ["portrait guard: face fills 80% of a wide frame"],
        }],
    }
    manifest = {
        "items": [{
            "page": 1,
            "shot_spec": {
                "shot_type": "wide",
                "camera_angle": "eye_level",
                "focal_point": "the lantern",
            },
        }],
    }
    plan = SceneQualityService().repair_plan(review, manifest, _book())
    assert plan[1]["shot_type"] in ("extreme_wide", "wide")
    assert plan[1]["shot_type"] != "wide"
    assert "portrait" in plan[1]["negative_extra"]
    assert plan[1]["seed_offset"] > 0


def test_control_guide_follows_the_shot_not_a_fixed_landscape():
    engine = ImageEngineService()
    wide = engine._control_image(
        None, 400, 600, "bottom",
        {"shot_type": "wide", "subject_mask": [0.34, 0.46, 0.66, 0.86], "setting": "exterior forest"},
    )
    close = engine._control_image(
        None, 400, 600, "bottom",
        {"shot_type": "close_up", "subject_mask": [0.18, 0.05, 0.82, 0.72], "setting": "interior room"},
    )
    assert wide.size == close.size == (400, 600)
    assert list(wide.getdata()) != list(close.getdata())
    assert wide.getpixel((200, 100)) != close.getpixel((200, 100))


def test_shot_plan_has_establishing_variety_and_close_budget():
    plan = SceneDirectionService().plan_book(_book()["pages"], page_count=3)
    distribution = plan["distribution"]
    assert distribution["extreme_wide"] >= 1
    assert distribution["close_up"] <= 3
    assert sum(1 for count in distribution.values() if count) >= 3
    assert plan["passed"] is True


class _VisionLLM:
    available = True

    def complete_vision(self, *_args, **_kwargs):
        class _Result:
            text = json.dumps({
                "passed": True,
                "identity_match": True,
                "anatomy_ok": True,
                "clothing_ok": True,
                "scene_match": True,
                "text_area_clear": True,
                "environment_visible": True,
                "face_area_ratio": 0.8,
                "observed_shot_type": "close_up",
                "focal_point_present": True,
                "style_match": True,
                "composition_ok": True,
                "defects": [],
            })
            model = "test-vision"
            latency_ms = 1

        return _Result()

    def complete_json(self, **_kwargs):
        return {
            "passed": True,
            "identity_match": True,
            "anatomy_ok": True,
            "clothing_ok": True,
            "scene_match": True,
            "text_area_clear": True,
            "environment_visible": True,
            "face_area_ratio": 0.8,
            "observed_shot_type": "close_up",
            "focal_point_present": True,
            "style_match": True,
            "composition_ok": True,
            "defects": [],
        }


def test_visual_review_rejects_a_portrait_on_a_wide_page(tmp_path):
    image = tmp_path / "page_001.png"
    Image.new("RGB", (200, 300), "#CCBBAA").save(image)
    review = VisualReviewService(llm=_VisionLLM()).review_page(
        image,
        {"page": 1, "scene": "a wide establishing view", "shot_spec": {"shot_type": "wide"}},
        {"positive": "wide shot"},
    )
    assert review["passed"] is False
    assert any("portrait" in defect or "shot mismatch" in defect for defect in review["defects"])
