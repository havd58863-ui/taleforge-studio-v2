"""Strict publication gate: KDP geometry, 300 dpi, reference and EPUB."""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw

from app.services.character_reference_service import CharacterReferenceService
from app.services.publication_gate_service import PublicationGateService
from app.services.quality_service import QualityService


def _sharp_image(path: Path, size=(1870, 2770), seed: int = 0) -> None:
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
    image.save(path)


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
    character_dir = tmp_path / "reference_assets"
    character_dir.mkdir(parents=True, exist_ok=True)
    images = {"close": [], "medium": [], "full": []}
    for view in images:
        image_path = character_dir / f"{view}.png"
        _sharp_image(image_path, size=(640, 800))
        images[view].append({"path": str(image_path), "passed": True})
    manifest = tmp_path / "reference_manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "approved": False,
                "approval": {"status": "pending_human_review"},
                "characters": [
                    {
                        "name": "Luna",
                        "passed": True,
                        "images": images,
                    }
                ],
                "sheet": {"path": str(reference), "quality": {"passed": True}},
            }
        ),
        encoding="utf-8",
    )
    if approved:
        CharacterReferenceService().approve_manifest(
            str(manifest),
            approved_by="test-reviewer",
            confirm_visual_review=True,
        )
    art_manifest = tmp_path / "art_manifest.json"
    art_manifest.write_text(
        json.dumps(
            {
                "placeholder": placeholder,
                "missing": 0,
                "provider": {"provider": "diffusers", "available": not placeholder},
            }
        ),
        encoding="utf-8",
    )
    return manifest, art_manifest


def test_gate_passes_only_when_every_check_is_green(tmp_path, monkeypatch):
    art = tmp_path / "art"
    art.mkdir()
    for name in ("page_001.png", "page_002.png", "cover_front.png"):
        _sharp_image(art / name)
    reference = art / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest, art_manifest = _write_manifests(tmp_path, reference)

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
    assert gate["passed"] is True
    assert gate["publication_ready"] is True
    assert gate["checks"]["reference_approval"] is True
    assert gate["checks"]["production_art"] is True
    assert gate["checks"]["scene_consistency"] is True

    # Production proofreading is fail-closed even if a caller tries to disable it.
    without_proofreading = PublicationGateService().evaluate(
        art_dir=str(art),
        reference_sheet=str(reference),
        reference_manifest=str(manifest),
        art_manifest=str(art_manifest),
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
    review.write_text(json.dumps({"passed": True, "failures": []}), encoding="utf-8")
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
    base = dict(
        art_dir=str(art),
        reference_sheet=str(reference),
        reference_manifest=str(manifest),
        art_manifest=str(art_manifest),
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


def test_reference_approval_is_invalidated_when_any_approved_asset_changes(tmp_path):
    art = tmp_path / "art"
    art.mkdir()
    reference = art / "reference_sheet.png"
    _sharp_image(reference, size=(2048, 2048))
    manifest, _ = _write_manifests(tmp_path, reference, approved=True)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    approved_fingerprint = data["approval"]["asset_fingerprint"]

    image_path = Path(data["characters"][0]["images"]["close"][0]["path"])
    _sharp_image(image_path, size=(640, 800), seed=7)

    result = PublicationGateService.reference_approval(
        json.loads(manifest.read_text(encoding="utf-8"))
    )
    assert result["passed"] is False
    assert "changed" in result["reason"]
    assert approved_fingerprint
