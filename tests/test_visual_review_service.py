"""Fail-closed visual review tests for anatomy, identity and exact cast counts."""

from __future__ import annotations

import base64
from io import BytesIO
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
        self.image_bytes = b""

    def complete_vision(self, *args, **kwargs):
        self.calls += 1
        if len(args) > 2:
            self.image_bytes = base64.b64decode(args[2])
        if len(args) > 1:
            self.user_prompt = str(args[1])
        else:
            self.user_prompt = str(kwargs.get("user_prompt", ""))
        payload = self.payload.pop(0) if isinstance(self.payload, list) else self.payload
        return SimpleNamespace(text=json.dumps(payload), model="test-vision", latency_ms=1)


def _valid_payload(**overrides):
    payload = {
        "passed": True,
        "severity": "none",
        "identity_match": True,
        "anatomy_ok": True,
        "clothing_ok": True,
        "scene_match": True,
        "text_area_clear": True,
        "environment_visible": True,
        "focal_point_present": True,
        "style_match": True,
        "composition_ok": True,
        "gutter_clear": True,
        "character_count": 2,
        "observed_shot_type": "wide",
        "face_area_ratio": 0.08,
        "subject_area_ratio": 0.18,
        "defects": [],
        "notes": [],
    }
    payload.update(overrides)
    return payload


def _image(path: Path, color=(120, 80, 40)) -> Path:
    Image.new("RGB", (96, 96), color).save(path)
    return path


def test_visual_review_rejects_anatomy_failure_even_when_model_claims_passed(tmp_path):
    service = VisualReviewService(llm=_FakeVisionLLM(_valid_payload(anatomy_ok=False)))
    result = service.review_page(
        _image(tmp_path / "page.png"),
        {
            "page": 1,
            "reference_image_path": str(_image(tmp_path / "standalone-approved-reference.png")),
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
            "reference_image_path": str(_image(tmp_path / "standalone-approved-reference.png")),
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
            "reference_image_path": str(_image(tmp_path / "standalone-approved-reference.png")),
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
            "reference_image_path": str(_image(tmp_path / "standalone-approved-reference.png")),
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
    reference_root = tmp_path / "references"
    reference_root.mkdir(exist_ok=True)
    reference = _image(reference_root / "approved-reference.png")
    manifest = {
        "items": [
            {
                "page": 1,
                "filename": "page_001.png",
                "characters": ["Maya", "Noor"],
                "reference_image_path": str(reference),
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
    reference_root = tmp_path / "references"
    reference_root.mkdir(exist_ok=True)
    reference = _image(reference_root / "approved-reference.png")
    manifest = {
        "items": [
            {
                "page": 1,
                "filename": "spread_001_002.png",
                "characters": ["Maya"],
                "reference_image_path": str(reference),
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
            "reference_image_path": str(_image(tmp_path / "standalone-approved-reference.png")),
            "scene": "Maya and Noor cross the forest bridge",
            "expected_characters": ["Maya", "Noor"],
            "shot_spec": {"shot_type": "wide", "subject_scale_target": 0.18},
        },
        prompt={"positive": "wide forest bridge scene"},
    )

    assert result["passed"] is False
    assert any("portrait guard" in defect for defect in result["defects"])
    assert any("subject too dominant" in defect for defect in result["defects"])



def test_review_book_checks_candidates_until_first_visual_pass_and_selects_it(tmp_path):
    art_dir = tmp_path / "art"
    art_dir.mkdir()
    final_image = art_dir / "page_001.png"
    candidate_one = art_dir / ".candidates" / "page_001" / "candidate_01.png"
    candidate_two = art_dir / ".candidates" / "page_001" / "candidate_02.png"
    candidate_one.parent.mkdir(parents=True)
    Image.new("RGB", (96, 96), (200, 20, 20)).save(candidate_one)
    Image.new("RGB", (96, 96), (20, 200, 20)).save(candidate_two)
    Image.new("RGB", (96, 96), (10, 10, 10)).save(final_image)
    reference_root = tmp_path / "references"
    reference_root.mkdir(exist_ok=True)
    reference = _image(reference_root / "approved-reference.png")
    manifest = {
        "items": [
            {
                "page": 1,
                "filename": "page_001.png",
                "characters": ["Maya", "Noor"],
                "reference_image_path": str(reference),
                "shot_spec": {"shot_type": "wide", "subject_scale_target": 0.18},
                "spec": {"positive": "Maya and Noor cross the forest bridge"},
                "attempts": [
                    {
                        "attempt": 1,
                        "path": str(candidate_one),
                        "passed": True,
                        "score": 92,
                        "quality": {"file": str(candidate_one), "passed": True, "score": {"overall": 92}, "metrics": {}},
                        "result": {"path": str(candidate_one), "seed": 1001, "meta": {}},
                    },
                    {
                        "attempt": 2,
                        "path": str(candidate_two),
                        "passed": True,
                        "score": 84,
                        "quality": {"file": str(candidate_two), "passed": True, "score": {"overall": 84}, "metrics": {}},
                        "result": {"path": str(candidate_two), "seed": 1002, "meta": {}},
                    },
                ],
            }
        ]
    }
    manifest_path = tmp_path / "scene_prompts.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    llm = _FakeVisionLLM([
        _valid_payload(anatomy_ok=False),
        _valid_payload(),
    ])

    result = VisualReviewService(llm=llm).review_book(
        {
            "title": "Forest Bridge",
            "pages": [{"page": 1, "scene": "Maya and Noor cross", "text": "They cross together."}],
        },
        art_dir,
        scene_manifest=manifest_path,
    )

    updated_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert result["passed"] is True
    assert llm.calls == 2
    assert final_image.read_bytes() == candidate_two.read_bytes()
    assert result["pages"][0]["selected_candidate"] == str(candidate_two)
    assert result["pages"][0]["candidate_count_reviewed"] == 2
    assert updated_manifest["items"][0]["selected_candidate"] == str(candidate_two)
    assert updated_manifest["items"][0]["quality"]["file"] == str(final_image)
    assert updated_manifest["items"][0]["result"]["path"] == str(final_image)
    assert updated_manifest["items"][0]["result"]["seed"] == 1002
    assert updated_manifest["items"][0]["result"]["meta"]["candidate_path"] == str(candidate_two)



def test_review_book_fails_closed_when_all_numeric_candidates_were_rejected(tmp_path):
    art_dir = tmp_path / "art"
    art_dir.mkdir()
    _image(art_dir / "page_001.png")
    reference_root = tmp_path / "references"
    reference_root.mkdir(exist_ok=True)
    reference = _image(reference_root / "approved-reference.png")
    manifest = {
        "items": [
            {
                "page": 1,
                "filename": "page_001.png",
                "characters": ["Maya"],
                "reference_image_path": str(reference),
                "shot_spec": {"shot_type": "wide"},
                "attempts": [
                    {"attempt": 1, "path": "/missing/candidate_01.png", "passed": False},
                    {"attempt": 2, "path": "/missing/candidate_02.png", "passed": False},
                ],
            }
        ]
    }
    manifest_path = tmp_path / "scene_prompts.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    llm = _FakeVisionLLM(_valid_payload())
    result = VisualReviewService(llm=llm).review_book(
        {"pages": [{"page": 1, "scene": "Maya crosses the bridge"}]},
        art_dir,
        scene_manifest=manifest_path,
    )

    assert result["passed"] is False
    assert llm.calls == 0
    assert "no numeric quality-passing image candidate is available" in result["failures"][0]["defects"]


def test_visual_review_rejects_critical_content_in_binding_gutter(tmp_path):
    result = VisualReviewService(
        llm=_FakeVisionLLM(_valid_payload(gutter_clear=False))
    ).review_page(
        _image(tmp_path / "page.png"),
        {
            "page": 1,
            "reference_image_path": str(_image(tmp_path / "standalone-approved-reference.png")),
            "scene": "Maya discovers a glowing seed",
            "expected_characters": ["Maya", "Noor"],
            "shot_spec": {"shot_type": "wide", "subject_scale_target": 0.18},
            "gutter_side": "left",
        },
        prompt={"positive": "storybook forest scene"},
    )

    assert result["passed"] is False
    assert any("gutter_clear" in defect for defect in result["defects"])


def test_visual_review_rejects_critical_content_on_spread_center_fold(tmp_path):
    result = VisualReviewService(
        llm=_FakeVisionLLM(_valid_payload(gutter_clear=False))
    ).review_page(
        _image(tmp_path / "spread.png"),
        {
            "page": 1,
            "reference_image_path": str(_image(tmp_path / "standalone-approved-reference.png")),
            "scene": "Maya and Noor cross the forest bridge",
            "expected_characters": ["Maya", "Noor"],
            "shot_spec": {"shot_type": "wide", "subject_scale_target": 0.18},
            "gutter_side": "center",
        },
        prompt={"positive": "panoramic picture-book spread"},
    )

    assert result["passed"] is False
    assert any("gutter_clear" in defect for defect in result["defects"])



def test_visual_review_rejects_major_or_critical_defects_even_if_model_claims_passed(tmp_path):
    payload = _valid_payload(
        severity="critical",
        defects=["extra fingers on the main character"],
    )
    result = VisualReviewService(llm=_FakeVisionLLM(payload)).review_page(
        _image(tmp_path / "page.png"),
        {
            "page": 1,
            "reference_image_path": str(_image(tmp_path / "standalone-approved-reference.png")),
            "scene": "Maya and Noor cross the forest bridge",
            "expected_characters": ["Maya", "Noor"],
            "shot_spec": {"shot_type": "wide", "subject_scale_target": 0.18},
        },
        prompt={"positive": "storybook forest bridge"},
    )

    assert result["passed"] is False
    assert any("critical visual severity" in defect for defect in result["defects"])


def test_visual_review_rejects_missing_or_unknown_severity(tmp_path):
    payload = _valid_payload()
    payload.pop("severity")
    result = VisualReviewService(llm=_FakeVisionLLM(payload)).review_page(
        _image(tmp_path / "page.png"),
        {
            "page": 1,
            "reference_image_path": str(_image(tmp_path / "standalone-approved-reference.png")),
            "scene": "Maya and Noor cross the forest bridge",
            "expected_characters": ["Maya", "Noor"],
            "shot_spec": {"shot_type": "wide", "subject_scale_target": 0.18},
        },
        prompt={"positive": "storybook forest bridge"},
    )

    assert result["passed"] is False
    assert any("severity" in defect for defect in result["defects"])



def test_visual_review_compares_approved_reference_and_generated_page_side_by_side(tmp_path):
    art_dir = tmp_path / "art"
    art_dir.mkdir()
    generated = _image(art_dir / "page_001.png", color=(210, 30, 30))
    reference_root = tmp_path / "references"
    reference_root.mkdir(exist_ok=True)
    reference = _image(reference_root / "approved-luna-reference.png", color=(20, 40, 210))
    manifest = {
        "items": [
            {
                "page": 1,
                "filename": generated.name,
                "characters": ["Maya", "Noor"],
                "reference_image_path": str(reference),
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

    comparison = Image.open(BytesIO(llm.image_bytes)).convert("RGB")
    assert result["passed"] is True
    assert comparison.width > generated.width * 2
    assert comparison.width >= 2 * comparison.height
    assert comparison.getpixel((comparison.width // 4, comparison.height // 2)) == (20, 40, 210)
    assert comparison.getpixel((3 * comparison.width // 4, comparison.height // 2)) == (210, 30, 30)
    assert "LEFT PANEL is the approved character reference" in llm.user_prompt



def test_review_book_fails_closed_when_approved_reference_image_is_missing(tmp_path):
    art_dir = tmp_path / "art"
    art_dir.mkdir()
    _image(art_dir / "page_001.png")
    manifest_path = tmp_path / "scene_prompts.json"
    manifest_path.write_text(
        json.dumps({
            "items": [{
                "page": 1,
                "filename": "page_001.png",
                "characters": ["Maya"],
                "shot_spec": {"shot_type": "wide"},
            }]
        }),
        encoding="utf-8",
    )
    llm = _FakeVisionLLM(_valid_payload())
    result = VisualReviewService(llm=llm).review_book(
        {"pages": [{"page": 1, "scene": "Maya crosses the bridge"}]},
        art_dir,
        scene_manifest=manifest_path,
    )

    assert result["passed"] is False
    assert llm.calls == 0
    assert any(
        "approved character reference image is missing" in defect
        for defect in result["failures"][0]["defects"]
    )


def test_standalone_visual_review_fails_closed_without_reference_image(tmp_path):
    llm = _FakeVisionLLM(_valid_payload())
    result = VisualReviewService(llm=llm).review_page(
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
    assert llm.calls == 0
    assert any("approved character reference image is required" in defect for defect in result["defects"])



def test_review_book_rejects_reference_images_outside_the_approved_reference_root(tmp_path):
    art_dir = tmp_path / "art"
    references_dir = tmp_path / "references"
    art_dir.mkdir()
    references_dir.mkdir()
    _image(art_dir / "page_001.png")
    external_reference = _image(tmp_path / "private-outside-root.png")
    manifest_path = tmp_path / "scene_prompts.json"
    manifest_path.write_text(
        json.dumps({
            "items": [{
                "page": 1,
                "filename": "page_001.png",
                "characters": ["Maya"],
                "reference_image_path": str(external_reference),
                "shot_spec": {"shot_type": "wide"},
            }]
        }),
        encoding="utf-8",
    )
    llm = _FakeVisionLLM(_valid_payload())

    result = VisualReviewService(llm=llm).review_book(
        {"pages": [{"page": 1, "scene": "Maya crosses the bridge"}]},
        art_dir,
        scene_manifest=manifest_path,
    )

    assert result["passed"] is False
    assert llm.calls == 0
    assert any(
        "approved character reference image is missing" in defect
        for defect in result["failures"][0]["defects"]
    )



def test_review_book_resolves_relative_references_inside_approved_root(tmp_path):
    art_dir = tmp_path / "art"
    reference_root = tmp_path / "references"
    art_dir.mkdir()
    (reference_root / "characters").mkdir(parents=True)
    _image(art_dir / "page_001.png")
    _image(reference_root / "characters" / "maya.png")
    manifest_path = tmp_path / "scene_prompts.json"
    manifest_path.write_text(
        json.dumps({
            "items": [{
                "page": 1,
                "filename": "page_001.png",
                "characters": ["Maya"],
                "reference_image_path": "characters/maya.png",
                "shot_spec": {"shot_type": "wide"},
            }]
        }),
        encoding="utf-8",
    )
    llm = _FakeVisionLLM(_valid_payload(character_count=1))
    result = VisualReviewService(llm=llm).review_book(
        {"pages": [{"page": 1, "scene": "Maya crosses the bridge"}]},
        art_dir,
        scene_manifest=manifest_path,
    )

    assert result["passed"] is True
    assert result["pages"][0]["reference_image"] == str(
        (reference_root / "characters" / "maya.png").resolve()
    )



def test_review_book_rejects_manifest_art_paths_that_escape_the_art_root(tmp_path):
    reference_root = tmp_path / "references"
    reference_root.mkdir()
    reference = _image(reference_root / "maya.png")
    private_image = _image(tmp_path / "private.png")

    for index, filename in enumerate(("../private.png", "escape.png")):
        art_dir = tmp_path / f"art-{index}"
        art_dir.mkdir()
        if filename == "escape.png":
            (art_dir / filename).symlink_to(private_image)
        manifest_path = tmp_path / f"scene-prompts-{index}.json"
        manifest_path.write_text(
            json.dumps({
                "items": [{
                    "page": 1,
                    "filename": filename,
                    "characters": ["Maya"],
                    "reference_image_path": str(reference),
                    "shot_spec": {"shot_type": "wide"},
                }]
            }),
            encoding="utf-8",
        )
        llm = _FakeVisionLLM(_valid_payload(character_count=1))
        result = VisualReviewService(llm=llm).review_book(
            {"pages": [{"page": 1, "scene": "Maya crosses the bridge"}]},
            art_dir,
            scene_manifest=manifest_path,
        )

        assert result["passed"] is False
        assert llm.calls == 0
        assert any(
            "missing illustration" in defect
            for defect in result["failures"][0]["defects"]
        )



def test_review_book_ignores_passing_candidate_paths_outside_the_art_root(tmp_path):
    art_dir = tmp_path / "art"
    reference_root = tmp_path / "references"
    art_dir.mkdir()
    reference_root.mkdir()
    _image(art_dir / "page_001.png")
    reference = _image(reference_root / "maya.png")
    private_candidate = _image(tmp_path / "private-candidate.png")
    manifest_path = tmp_path / "scene_prompts.json"
    manifest_path.write_text(
        json.dumps({
            "items": [{
                "page": 1,
                "filename": "page_001.png",
                "characters": ["Maya"],
                "reference_image_path": str(reference),
                "shot_spec": {"shot_type": "wide"},
                "attempts": [{
                    "attempt": 1,
                    "path": "../private-candidate.png",
                    "passed": True,
                    "score": 100,
                }],
            }]
        }),
        encoding="utf-8",
    )
    llm = _FakeVisionLLM(_valid_payload(character_count=1))

    result = VisualReviewService(llm=llm).review_book(
        {"pages": [{"page": 1, "scene": "Maya crosses the bridge"}]},
        art_dir,
        scene_manifest=manifest_path,
    )

    assert result["passed"] is False
    assert llm.calls == 0
    assert any(
        "no numeric quality-passing image candidate" in defect
        for defect in result["failures"][0]["defects"]
    )
