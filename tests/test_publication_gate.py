"""Strict publication gate: KDP geometry, 300 dpi, reference and EPUB."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from PIL import Image, ImageDraw, PngImagePlugin

from app.services.page_layout_service import KDP_BLEED_MM, PageLayoutService
from app.services.publication_gate_service import PublicationGateService
from app.services.quality_service import QualityService


def _sharp_image(path: Path, size=(2588, 2625), seed: int = 0) -> None:
    image = Image.new("RGB", size, (240, 225, 190))
    draw = ImageDraw.Draw(image)
    for index in range(0, size[0], 37):
        draw.line(
            [(index, 0), (size[0] - index, size[1])],
            fill=(30 + seed, 90, 140),
            width=5,
        )
    draw.ellipse(
        [size[0] // 3, size[1] // 3, size[0] * 2 // 3, size[1] * 2 // 3],
        fill=(250, 200, 90),
        outline=(20, 20, 20),
        width=8,
    )
    marker_x = (seed * 37) % (size[0] - 80)
    marker_y = (seed * 61) % (size[1] - 100)
    draw.rectangle(
        [marker_x, marker_y, marker_x + 70, marker_y + 90],
        fill=(10, 15, 25),
    )
    image.save(path)


def _rewrite_png_metadata(path: Path) -> None:
    with Image.open(path) as source:
        image = source.copy()
    info = PngImagePlugin.PngInfo()
    info.add_text("quality-review", "metadata-updated")
    image.save(path, format="PNG", pnginfo=info)


def _passing_quality(path: str, **_kwargs) -> dict:
    index = abs(hash(Path(path).name)) % 10_000
    return {
        "file": path,
        "metrics": {
            "effective_dpi": 300.0,
            "content_hash": f"hash-{index}",
            "reference": {"similarity": 0.91},
        },
        "score": {"overall": 94.0},
        "gate": {
            "resolution_ok": True,
            "aspect_ok": True,
            "sharpness_ok": True,
            "contrast_ok": True,
            "brightness_ok": True,
            "exposure_ok": True,
            "print_score_ok": True,
            "reference_ok": True,
            "duplicate_ok": True,
        },
        "passed": True,
        "estimated_fields": [],
        "notes": ["passes the print gate"],
    }


def test_gate_requires_kdp_geometry_reference_and_demo_exclusion(tmp_path):
    art = tmp_path / "art"
    art.mkdir()
    _sharp_image(art / "page_001.png")
    _sharp_image(art / "reference_sheet.png", size=(2048, 2048))

    gate = PublicationGateService().evaluate(
        art_dir=str(art),
        reference_sheet=str(art / "reference_sheet.png"),
        demo=False,
        preflight={"interior": 0, "cover": 0},
        epub_report={"passed": True},
        proofreading_report={"available": True, "passed": True},
    )
    assert gate["checks"]["kdp_margins"] is True
    assert gate["checks"]["art_present"] is True
    assert gate["checks"]["reference_sheet"] is True
    assert gate["checks"]["dpi_300"] is True
    assert gate["checks"]["epub"] is True
    assert gate["checks"]["demo_excluded"] is True

    failed_geometry = PublicationGateService().evaluate(
        art_dir=str(art),
        reference_sheet=str(art / "reference_sheet.png"),
        demo=False,
        preflight={"interior": 1, "cover": 0},
        epub_report={"passed": True},
        proofreading_report={"available": True, "passed": True},
    )
    assert failed_geometry["checks"]["kdp_margins"] is False
    assert failed_geometry["publication_ready"] is False

    demo = PublicationGateService().evaluate(
        art_dir=str(art),
        reference_sheet=str(art / "reference_sheet.png"),
        demo=True,
        preflight={"interior": 0, "cover": 0},
        epub_report={"passed": True},
        proofreading_report={"available": True, "passed": True},
    )
    assert demo["checks"]["demo_excluded"] is False
    assert demo["publication_ready"] is False


def test_gate_blocks_when_reference_sheet_is_missing(tmp_path):
    art = tmp_path / "art"
    art.mkdir()
    _sharp_image(art / "page_001.png")

    gate = PublicationGateService().evaluate(
        art_dir=str(art),
        reference_sheet=None,
        demo=False,
        preflight={"interior": 0, "cover": 0},
        epub_report={"passed": True},
        proofreading_report={"available": True, "passed": True},
    )
    assert gate["checks"]["reference_sheet"] is False
    assert gate["checks"]["character_consistency"] is False
    assert gate["publication_ready"] is False
    assert gate["checks"]["art_complete"] is False


def _write_manifests(tmp_path, reference, approved=True, placeholder=False):
    manifest = tmp_path / "reference_manifest.json"
    character_images = {}
    for view_index, view in enumerate(("close", "medium", "full")):
        entries = []
        image_count = 4 if view == "close" else 3
        for index in range(image_count):
            image = tmp_path / f"{view}_{index}.png"
            _sharp_image(image, size=(512, 512), seed=view_index * 10 + index)
            entries.append({
                "path": str(image),
                "passed": True,
                "quality": {
                    "passed": True,
                    "metrics": {
                        "content_hash": QualityService._hashes(str(image))["content_hash"],
                        "image_sha256": hashlib.sha256(image.read_bytes()).hexdigest(),
                    },
                },
            })
        character_images[view] = entries
    manifest.write_text(
        json.dumps(
            {
                "approved": approved,
                "characters": [
                    {"name": "Luna", "passed": True, "images": character_images}
                ],
                "sheet": {
                    "path": str(reference),
                    "quality": {
                        "passed": True,
                        "metrics": {
                            "content_hash": QualityService._hashes(str(reference))["content_hash"],
                            "image_sha256": hashlib.sha256(reference.read_bytes()).hexdigest(),
                        },
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    if approved:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
        payload["approval"] = {
            "approved_by": "test-human-reviewer",
            "method": "manual_visual_review",
            "approved_at": "2026-12-28T00:00:00+00:00",
            "pack_fingerprint": PublicationGateService.reference_pack_fingerprint(payload),
        }
        manifest.write_text(json.dumps(payload), encoding="utf-8")
    style_path = tmp_path / "visual_style_bible.json"
    style_path.write_text("{}", encoding="utf-8")
    plan_path = tmp_path / "visual_story_plan.json"
    plan_path.write_text("{}", encoding="utf-8")
    art_dir = tmp_path / "art"
    art_dir.mkdir(exist_ok=True)
    story_paths = [
        str(path.resolve()) for path in sorted(art_dir.glob("page_*.png"))
    ]
    expected_pages = len(story_paths)
    story_images = []
    for page_number, image_path in enumerate(story_paths, start=1):
        outer_side = "right" if page_number % 2 == 1 else "left"
        story_images.append({
            "path": image_path,
            "page": page_number,
            "physical_page": page_number,
            "wide": False,
            "outer_side": outer_side,
            "gutter_side": "left" if outer_side == "right" else "right",
        })
    cover_paths = {}
    for side in ("front", "back"):
        cover = art_dir / f"cover_{side}.png"
        if not cover.exists():
            _sharp_image(cover)
        cover_paths[side] = str(cover.resolve())
    alignment_path = tmp_path / "scene_alignment.json"
    alignment_path.write_text("{}", encoding="utf-8")
    art_manifest = tmp_path / "art_manifest.json"
    art_manifest.write_text(
        json.dumps(
            {
                "placeholder": placeholder,
                "missing": 0,
                "expected_story_pages": expected_pages,
                "generated_story_pages": expected_pages,
                "story_images": story_images,
                "covers": cover_paths,
                "covers_complete": True,
                "scene_alignment": {"passed": True},
                "scene_alignment_path": str(alignment_path),
                "visual_style_bible": {"path": str(style_path), "passed": True},
                "shot_plan": {
                    "path": str(plan_path), "passed": True, "portrait_risks": []
                },
                "provider": {"provider": "diffusers", "available": not placeholder},
            }
        ),
        encoding="utf-8",
    )
    review = tmp_path / "visual_review.json"
    review.write_text(
        json.dumps({
            "passed": True,
            "failures": [],
            "expected_story_pages": expected_pages,
            "reviewed": expected_pages,
            "pages": [
                {
                    "page": index,
                    "passed": True,
                    "image": image_path,
                    "image_sha256": hashlib.sha256(Path(image_path).read_bytes()).hexdigest(),
                }
                for index, image_path in enumerate(story_paths, start=1)
            ],
        }),
        encoding="utf-8",
    )
    return manifest, art_manifest


def test_gate_passes_only_when_every_check_is_green(tmp_path, monkeypatch):
    art = tmp_path / "art"
    art.mkdir()
    for name in ("page_001.png", "page_002.png", "cover_front.png", "cover_back.png"):
        _sharp_image(art / name)
    reference = art / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest, art_manifest = _write_manifests(tmp_path, reference)

    monkeypatch.setenv("STRICT_PRODUCTION", "1")
    monkeypatch.setattr(QualityService, "evaluate_image", staticmethod(_passing_quality))
    gate = PublicationGateService().evaluate(
        art_dir=str(art),
        reference_sheet=str(reference),
        reference_manifest=str(manifest),
        art_manifest=str(art_manifest),
        visual_review=str(tmp_path / "visual_review.json"),
        demo=False,
        preflight={"interior": 0, "cover": 0},
        epub_report={"passed": True},
        proofreading_report={"available": True, "passed": True},
    )
    assert gate["passed"] is True
    assert gate["publication_ready"] is True
    assert gate["checks"]["reference_approval"] is True
    assert gate["checks"]["production_art"] is True
    assert gate["checks"]["scene_consistency"] is True
    assert gate["checks"]["story_page_coverage"] is True
    assert gate["checks"]["covers_complete"] is True
    assert gate["checks"]["scene_alignment"] is True
    assert gate["checks"]["visual_style_bible"] is True
    assert gate["checks"]["shot_plan"] is True
    assert gate["checks"]["strict_production"] is True

    # Production proofreading is fail-closed even if a caller tries to disable it.
    without_proofreading = PublicationGateService().evaluate(
        art_dir=str(art),
        reference_sheet=str(reference),
        reference_manifest=str(manifest),
        art_manifest=str(art_manifest),
        visual_review=str(tmp_path / "visual_review.json"),
        demo=False,
        preflight={"interior": 0, "cover": 0},
        epub_report={"passed": True},
        proofreading_required=False,
    )
    assert without_proofreading["checks"]["proofreading"] is False
    assert without_proofreading["publication_ready"] is False


def test_gate_blocks_unapproved_references_and_placeholder_art(tmp_path, monkeypatch):
    art = tmp_path / "art"
    art.mkdir()
    _sharp_image(art / "page_001.png")
    reference = art / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest, art_manifest = _write_manifests(
        tmp_path, reference, approved=False, placeholder=True
    )

    monkeypatch.setattr(QualityService, "evaluate_image", staticmethod(_passing_quality))
    gate = PublicationGateService().evaluate(
        art_dir=str(art),
        reference_sheet=str(reference),
        reference_manifest=str(manifest),
        art_manifest=str(art_manifest),
        demo=False,
        preflight={"interior": 0, "cover": 0},
        epub_report={"passed": True},
        proofreading_report={"available": True, "passed": True},
    )
    assert gate["checks"]["reference_approval"] is False
    assert gate["checks"]["production_art"] is False
    assert gate["publication_ready"] is False


def test_strict_production_requires_a_passing_visual_review(tmp_path, monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION", "1")
    art = tmp_path / "art"
    art.mkdir()
    _sharp_image(art / "page_001.png")
    reference = art / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest, art_manifest = _write_manifests(tmp_path, reference)
    monkeypatch.setattr(QualityService, "evaluate_image", staticmethod(_passing_quality))

    missing = PublicationGateService().evaluate(
        art_dir=str(art),
        reference_sheet=str(reference),
        reference_manifest=str(manifest),
        art_manifest=str(art_manifest),
        demo=False,
        preflight={"interior": 0, "cover": 0},
        epub_report={"passed": True},
        proofreading_report={"available": True, "passed": True},
    )
    assert missing["checks"]["visual_review"] is False

    review = tmp_path / "visual_review.json"
    review.write_text(json.dumps({
        "passed": True,
        "failures": [],
        "pages": [{
            "page": 1,
            "passed": True,
            "image": str((art / "page_001.png").resolve()),
            "image_sha256": hashlib.sha256((art / "page_001.png").read_bytes()).hexdigest(),
        }],
        "expected_story_pages": 1,
        "reviewed": 1,
    }), encoding="utf-8")
    passing = PublicationGateService().evaluate(
        art_dir=str(art),
        reference_sheet=str(reference),
        reference_manifest=str(manifest),
        art_manifest=str(art_manifest),
        visual_review=str(review),
        demo=False,
        preflight={"interior": 0, "cover": 0},
        epub_report={"passed": True},
        proofreading_report={"available": True, "passed": True},
    )
    assert passing["checks"]["visual_review"] is True
    assert passing["publication_ready"] is True


def test_visual_review_failure_blocks_publication(tmp_path, monkeypatch):
    art = tmp_path / "art"
    art.mkdir()
    _sharp_image(art / "page_001.png")
    reference = art / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest, art_manifest = _write_manifests(tmp_path, reference)
    review = tmp_path / "visual_review.json"
    review.write_text(
        json.dumps(
            {
                "passed": False,
                "failures": [{"page": 1, "defects": ["extra finger"]}],
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(QualityService, "evaluate_image", staticmethod(_passing_quality))
    gate = PublicationGateService().evaluate(
        art_dir=str(art),
        reference_sheet=str(reference),
        reference_manifest=str(manifest),
        art_manifest=str(art_manifest),
        visual_review=str(review),
        demo=False,
        preflight={"interior": 0, "cover": 0},
        epub_report={"passed": True},
        proofreading_report={"available": True, "passed": True},
    )
    assert gate["checks"]["visual_review"] is False
    assert gate["publication_ready"] is False


def test_strict_production_requires_a_passing_proofreading_report(tmp_path, monkeypatch):
    art = tmp_path / "art"
    art.mkdir()
    _sharp_image(art / "page_001.png")
    reference = art / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest, art_manifest = _write_manifests(tmp_path, reference)
    monkeypatch.setattr(QualityService, "evaluate_image", staticmethod(_passing_quality))
    monkeypatch.setenv("STRICT_PRODUCTION", "1")
    base = dict(
        art_dir=str(art),
        reference_sheet=str(reference),
        reference_manifest=str(manifest),
        art_manifest=str(art_manifest),
        visual_review=str(tmp_path / "visual_review.json"),
        demo=False,
        preflight={"interior": 0, "cover": 0},
        epub_report={"passed": True},
    )

    failed = PublicationGateService().evaluate(
        **base, proofreading_report={"available": True, "passed": False}, proofreading_required=True
    )
    assert failed["checks"]["proofreading"] is False
    assert failed["publication_ready"] is False

    passed = PublicationGateService().evaluate(
        **base, proofreading_report={"available": True, "passed": True}, proofreading_required=True
    )
    assert passed["checks"]["proofreading"] is True
    assert passed["publication_ready"] is True


def test_reference_approval_rejects_passed_but_missing_view_files(tmp_path):
    reference = tmp_path / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest_path, _ = _write_manifests(tmp_path, reference)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["characters"][0]["images"]["medium"][0]["path"] = ""
    result = PublicationGateService.reference_approval(manifest)
    assert result["passed"] is False


def test_reference_approval_rejects_empty_sheet_path(tmp_path):
    reference = tmp_path / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest_path, _ = _write_manifests(tmp_path, reference)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["sheet"]["path"] = ""
    assert PublicationGateService.reference_approval(manifest)["passed"] is False


def test_gate_rejects_partial_story_coverage_and_missing_cover(tmp_path, monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION", "1")
    art = tmp_path / "art"
    art.mkdir()
    _sharp_image(art / "page_001.png")
    _sharp_image(art / "page_002.png")
    _sharp_image(art / "cover_front.png")
    _sharp_image(art / "reference_sheet.png", size=(2048, 2048))
    manifest, art_manifest = _write_manifests(tmp_path, art / "reference_sheet.png")
    data = json.loads(art_manifest.read_text(encoding="utf-8"))
    data["expected_story_pages"] = 3
    data["generated_story_pages"] = 2
    data["covers_complete"] = True
    Path(data["covers"]["back"]).unlink()
    art_manifest.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(QualityService, "evaluate_image", staticmethod(_passing_quality))
    gate = PublicationGateService().evaluate(
        art_dir=str(art),
        reference_sheet=str(art / "reference_sheet.png"),
        reference_manifest=str(manifest),
        art_manifest=str(art_manifest),
        visual_review=str(tmp_path / "visual_review.json"),
        demo=False,
        preflight={"interior": 0, "cover": 0},
        epub_report={"passed": True},
        proofreading_report={"available": True, "passed": True},
    )
    assert gate["checks"]["story_page_coverage"] is False
    assert gate["checks"]["covers_complete"] is False
    assert gate["checks"]["art_complete"] is False
    assert gate["publication_ready"] is False


def test_non_demo_publication_requires_strict_production_mode(tmp_path, monkeypatch):
    monkeypatch.delenv("STRICT_PRODUCTION", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    gate = PublicationGateService().evaluate(
        art_dir=None,
        demo=False,
        preflight={"interior": 0, "cover": 0},
        epub_report={"passed": True},
        proofreading_report={"available": True, "passed": True},
    )
    assert gate["checks"]["strict_production"] is False
    assert gate["publication_ready"] is False


def test_gate_rejects_empty_visual_review_report(tmp_path, monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION", "1")
    art = tmp_path / "art"
    art.mkdir()
    _sharp_image(art / "page_001.png")
    _sharp_image(art / "reference_sheet.png", size=(2048, 2048))
    manifest, art_manifest = _write_manifests(tmp_path, art / "reference_sheet.png")
    empty_review = tmp_path / "empty_visual_review.json"
    empty_review.write_text(
        json.dumps({"passed": True, "failures": [], "pages": []}),
        encoding="utf-8",
    )
    monkeypatch.setattr(QualityService, "evaluate_image", staticmethod(_passing_quality))
    gate = PublicationGateService().evaluate(
        art_dir=str(art),
        reference_sheet=str(art / "reference_sheet.png"),
        reference_manifest=str(manifest),
        art_manifest=str(art_manifest),
        visual_review=str(empty_review),
        demo=False,
        preflight={"interior": 0, "cover": 0},
        epub_report={"passed": True},
        proofreading_report={"available": True, "passed": True},
    )
    assert gate["checks"]["visual_review"] is False
    assert gate["publication_ready"] is False


def test_visual_review_rejects_unique_but_out_of_range_page_numbers(tmp_path, monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION", "1")
    art = tmp_path / "art"
    art.mkdir()
    _sharp_image(art / "page_001.png")
    reference = art / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest, art_manifest = _write_manifests(tmp_path, reference)
    monkeypatch.setattr(QualityService, "evaluate_image", staticmethod(_passing_quality))

    review = tmp_path / "visual_review.json"
    review.write_text(
        json.dumps(
            {
                "passed": True,
                "failures": [],
                "expected_story_pages": 1,
                "reviewed": 1,
                "pages": [{"page": 2, "passed": True}],
            }
        ),
        encoding="utf-8",
    )
    gate = PublicationGateService().evaluate(
        art_dir=str(art),
        reference_sheet=str(reference),
        reference_manifest=str(manifest),
        art_manifest=str(art_manifest),
        visual_review=str(review),
        demo=False,
        preflight={"interior": 0, "cover": 0},
        epub_report={"passed": True},
        proofreading_report={"available": True, "passed": True},
    )

    assert gate["checks"]["visual_review"] is False
    assert gate["publication_ready"] is False



def test_reference_approval_rejects_nine_images_even_when_each_view_has_three(tmp_path):
    reference = tmp_path / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest_path, _ = _write_manifests(tmp_path, reference)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    character = manifest["characters"][0]
    for view in ("close", "medium", "full"):
        character["images"][view] = character["images"][view][:3]
    assert sum(len(character["images"][view]) for view in ("close", "medium", "full")) == 9
    assert character["passed"] is True

    result = PublicationGateService.reference_approval(manifest)

    assert result["passed"] is False

def test_visual_review_rejects_a_report_for_a_different_image(tmp_path, monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION", "1")
    art = tmp_path / "art"
    art.mkdir()
    _sharp_image(art / "page_001.png")
    reference = art / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest, art_manifest = _write_manifests(tmp_path, reference)
    stale_image = art / "previous_page_001.png"
    _sharp_image(stale_image, seed=7)
    review_path = tmp_path / "visual_review.json"
    review = json.loads(review_path.read_text(encoding="utf-8"))
    review["pages"][0]["image"] = str(stale_image)
    review_path.write_text(json.dumps(review), encoding="utf-8")
    monkeypatch.setattr(QualityService, "evaluate_image", staticmethod(_passing_quality))

    gate = PublicationGateService().evaluate(
        art_dir=str(art),
        reference_sheet=str(reference),
        reference_manifest=str(manifest),
        art_manifest=str(art_manifest),
        visual_review=str(review_path),
        demo=False,
        preflight={"interior": 0, "cover": 0},
        epub_report={"passed": True},
        proofreading_report={"available": True, "passed": True},
    )

    assert gate["checks"]["visual_review"] is False
    assert gate["publication_ready"] is False



def test_visual_review_rejects_changed_image_content_at_the_same_path(tmp_path, monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION", "1")
    art = tmp_path / "art"
    art.mkdir()
    page_image = art / "page_001.png"
    _sharp_image(page_image)
    reference = art / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest, art_manifest = _write_manifests(tmp_path, reference)
    review_path = tmp_path / "visual_review.json"
    review = json.loads(review_path.read_text(encoding="utf-8"))
    review["pages"][0]["image"] = str(page_image.resolve())
    review["pages"][0]["image_sha256"] = hashlib.sha256(page_image.read_bytes()).hexdigest()
    review_path.write_text(json.dumps(review), encoding="utf-8")

    # Replace the illustration without changing its path; a prior review is stale.
    _sharp_image(page_image, seed=13)
    monkeypatch.setattr(QualityService, "evaluate_image", staticmethod(_passing_quality))
    gate = PublicationGateService().evaluate(
        art_dir=str(art),
        reference_sheet=str(reference),
        reference_manifest=str(manifest),
        art_manifest=str(art_manifest),
        visual_review=str(review_path),
        demo=False,
        preflight={"interior": 0, "cover": 0},
        epub_report={"passed": True},
        proofreading_report={"available": True, "passed": True},
    )

    assert gate["checks"]["story_page_coverage"] is True
    assert gate["checks"]["visual_review"] is False
    assert gate["publication_ready"] is False



def test_reference_approval_rejects_duplicate_image_content_on_distinct_paths(tmp_path):
    reference = tmp_path / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest_path, _ = _write_manifests(tmp_path, reference)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    character = manifest["characters"][0]
    source = Path(character["images"]["close"][0]["path"])
    duplicate = Path(character["images"]["full"][0]["path"])
    duplicate.write_bytes(source.read_bytes())

    result = PublicationGateService.reference_approval(manifest)

    assert result["passed"] is False



def test_visual_review_accepts_one_image_for_both_pages_of_a_spread(tmp_path, monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION", "1")
    art = tmp_path / "art"
    art.mkdir()
    _sharp_image(art / "page_001.png")
    _sharp_image(art / "page_002.png", seed=1)
    reference = art / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest, art_manifest = _write_manifests(tmp_path, reference)
    data = json.loads(art_manifest.read_text(encoding="utf-8"))
    spread_image = data["story_images"][0]
    data["story_images"][1] = spread_image
    art_manifest.write_text(json.dumps(data), encoding="utf-8")
    review_path = tmp_path / "visual_review.json"
    review = json.loads(review_path.read_text(encoding="utf-8"))
    review["pages"][1]["image"] = spread_image
    review["pages"][1]["image_sha256"] = hashlib.sha256(Path(spread_image).read_bytes()).hexdigest()
    review_path.write_text(json.dumps(review), encoding="utf-8")
    monkeypatch.setattr(QualityService, "evaluate_image", staticmethod(_passing_quality))

    gate = PublicationGateService().evaluate(
        art_dir=str(art),
        reference_sheet=str(reference),
        reference_manifest=str(manifest),
        art_manifest=str(art_manifest),
        visual_review=str(review_path),
        demo=False,
        preflight={"interior": 0, "cover": 0},
        epub_report={"passed": True},
        proofreading_report={"available": True, "passed": True},
    )

    assert gate["checks"]["story_page_coverage"] is True
    assert gate["checks"]["visual_review"] is True



def test_reference_approval_rejects_image_replaced_after_quality_review(tmp_path):
    reference = tmp_path / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest_path, _ = _write_manifests(tmp_path, reference)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entry = manifest["characters"][0]["images"]["close"][0]
    path = Path(entry["path"])
    prior_content_hash = QualityService._hashes(str(path))["content_hash"]
    prior_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    _rewrite_png_metadata(path)
    assert QualityService._hashes(str(path))["content_hash"] == prior_content_hash
    assert hashlib.sha256(path.read_bytes()).hexdigest() != prior_sha256

    result = PublicationGateService.reference_approval(manifest)

    assert result["passed"] is False



def test_reference_approval_rejects_sheet_changed_after_quality_review(tmp_path):
    reference = tmp_path / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest_path, _ = _write_manifests(tmp_path, reference)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    prior_content_hash = QualityService._hashes(str(reference))["content_hash"]
    prior_sha256 = hashlib.sha256(reference.read_bytes()).hexdigest()
    _rewrite_png_metadata(reference)
    assert QualityService._hashes(str(reference))["content_hash"] == prior_content_hash
    assert hashlib.sha256(reference.read_bytes()).hexdigest() != prior_sha256

    result = PublicationGateService.reference_approval(manifest)

    assert result["passed"] is False



def test_reference_approval_rejects_automated_quality_gate_attestation(tmp_path):
    reference = tmp_path / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest_path, _ = _write_manifests(tmp_path, reference)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["approval"] = {
        "approved_by": "automated-quality-gate",
        "method": "automated-quality-gate",
        "approved_at": "2026-12-28T00:00:00+00:00",
        "pack_fingerprint": "a" * 64,
    }

    result = PublicationGateService.reference_approval(manifest)

    assert result["passed"] is False
    assert "human" in result["reason"].lower()


def test_reference_approval_requires_a_human_attestation_for_the_exact_assets(tmp_path):
    reference = tmp_path / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest_path, _ = _write_manifests(tmp_path, reference)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    approval = {
        "approved_by": "test-human-reviewer",
        "method": "manual_visual_review",
        "approved_at": "2026-12-28T00:00:00+00:00",
        "pack_fingerprint": "0" * 64,
    }
    manifest["approval"] = approval

    assert PublicationGateService.reference_approval(manifest)["passed"] is False

    fingerprint = PublicationGateService.reference_pack_fingerprint(manifest)
    approval["pack_fingerprint"] = fingerprint
    assert PublicationGateService.reference_approval(manifest)["passed"] is True

    changed = Path(manifest["characters"][0]["images"]["close"][0]["path"])
    _rewrite_png_metadata(changed)
    assert PublicationGateService.reference_approval(manifest)["passed"] is False



def _load_reference_approval_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "approve_reference_pack",
        Path(__file__).resolve().parent.parent / "scripts" / "approve_reference_pack.py",
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_manual_reference_approval_requires_both_human_visual_confirmations(tmp_path):
    module = _load_reference_approval_module()
    reference = tmp_path / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest_path, _ = _write_manifests(tmp_path, reference, approved=False)
    pending_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    pending_manifest["approval"] = {
        "status": "pending_human_review",
        "automated_checks_passed": True,
        "checks": {"all_characters": True, "close_medium_full": True, "sheet": True},
    }
    manifest_path.write_text(json.dumps(pending_manifest), encoding="utf-8")
    probe_path = tmp_path / "scene_probe_report.json"
    probe_path.write_text(json.dumps({
        "status": "PASS",
        "failures": 0,
        "pages": [1, 2, 8],
        "reviews": [{"page": page, "passed": True, "image": f"art/page_{page:03d}.png"}
                    for page in (1, 2, 8)],
    }), encoding="utf-8")

    try:
        module.approve_reference_pack(
            manifest_path,
            probe_path,
            reviewer="owner",
            confirm_references=False,
            confirm_scenes=True,
        )
    except ValueError as exc:
        assert "confirm" in str(exc).lower()
    else:
        raise AssertionError("reference approval must require explicit human confirmations")


def test_manual_reference_approval_binds_fingerprint_to_exact_assets(tmp_path):
    module = _load_reference_approval_module()
    reference = tmp_path / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest_path, _ = _write_manifests(tmp_path, reference, approved=False)
    pending_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    pending_manifest["approval"] = {
        "status": "pending_human_review",
        "automated_checks_passed": True,
        "checks": {"all_characters": True, "close_medium_full": True, "sheet": True},
    }
    manifest_path.write_text(json.dumps(pending_manifest), encoding="utf-8")
    art = tmp_path / "art"
    reviews = []
    for page in (1, 2, 8):
        image = art / f"page_{page:03d}.png"
        _sharp_image(image, size=(512, 512), seed=page)
        reviews.append({
            "page": page,
            "passed": True,
            "image": str(image),
            "image_sha256": hashlib.sha256(image.read_bytes()).hexdigest(),
        })
    probe_path = tmp_path / "scene_probe_report.json"
    probe_path.write_text(json.dumps({
        "status": "PASS",
        "failures": 0,
        "pages": [1, 2, 8],
        "reviews": reviews,
    }), encoding="utf-8")

    manifest = module.approve_reference_pack(
        manifest_path,
        probe_path,
        reviewer="owner-account",
        confirm_references=True,
        confirm_scenes=True,
    )

    assert manifest["approved"] is True
    assert manifest["approval"]["method"] == "manual_visual_review"
    assert manifest["approval"]["approved_by"] == "owner-account"
    assert manifest["approval"]["pack_fingerprint"]
    assert PublicationGateService.reference_approval(manifest)["passed"] is True

    changed = Path(manifest["characters"][0]["images"]["close"][0]["path"])
    _rewrite_png_metadata(changed)
    assert PublicationGateService.reference_approval(manifest)["passed"] is False


def test_manual_reference_approval_rejects_a_failed_or_incomplete_scene_probe(tmp_path):
    module = _load_reference_approval_module()
    reference = tmp_path / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest_path, _ = _write_manifests(tmp_path, reference, approved=False)
    probe_path = tmp_path / "scene_probe_report.json"
    probe_path.write_text(json.dumps({
        "status": "FAIL",
        "failures": 1,
        "pages": [1, 2, 8],
        "reviews": [
            {"page": 1, "passed": True, "image": "art/page_001.png"},
            {"page": 2, "passed": False, "image": "art/page_002.png"},
        ],
    }), encoding="utf-8")

    try:
        module.approve_reference_pack(
            manifest_path,
            probe_path,
            reviewer="owner-account",
            confirm_references=True,
            confirm_scenes=True,
        )
    except ValueError as exc:
        assert "scene" in str(exc).lower()
    else:
        raise AssertionError("failed or incomplete scene probes must block approval")


def test_publication_gate_uses_single_outer_edge_interior_geometry():
    gate = PublicationGateService()
    for side in ("left", "right"):
        expected = PageLayoutService.build_interior_layout(
            "US_8_5_X_8_5", side=side, page_type="full_bleed", bleed_mm=KDP_BLEED_MM
        ).page_box_mm
        assert gate._page_mm(Path("page_001.png"), {"outer_side": side}) == expected


def test_publication_gate_accepts_structured_story_image_records(tmp_path, monkeypatch):
    monkeypatch.setattr(QualityService, "evaluate_image", staticmethod(_passing_quality))
    art = tmp_path / "art"
    art.mkdir()
    _sharp_image(art / "page_001.png", seed=1)
    _sharp_image(art / "page_002.png", seed=2)
    reference = art / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest, art_manifest = _write_manifests(tmp_path, reference)

    data = json.loads(art_manifest.read_text(encoding="utf-8"))
    data["story_images"] = [
        {
            "page": index,
            "physical_page": index + 4,
            "outer_side": "right" if (index + 4) % 2 else "left",
            "gutter_side": "left" if (index + 4) % 2 else "right",
            "wide": False,
            "path": image_path,
        }
        for index, image_path in enumerate(data["story_images"], start=1)
    ]
    art_manifest.write_text(json.dumps(data), encoding="utf-8")

    report = PublicationGateService().evaluate(
        art_dir=str(art),
        reference_sheet=str(reference),
        reference_manifest=str(manifest),
        art_manifest=str(art_manifest),
        visual_review=str(tmp_path / "visual_review.json"),
        preflight={"interior": 0, "cover": 0},
        epub_report={"passed": True},
        proofreading_report={"available": True, "passed": True},
    )

    assert report["checks"]["story_page_coverage"] is True
    assert report["checks"]["visual_review"] is True
