"""Regression tests for the cross-book learning and style-training loop."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from PIL import Image

from app.services.image_prompt_compiler import ImagePromptCompiler
from app.services.lora_trainer_service import (
    STYLE_CAPTION_TEMPLATE,
    LoraTrainerService,
)
from app.services.production_lessons_service import ProductionLessonsService
from scripts.references_hf import _select_pack_files


def _book() -> dict:
    return {
        "title": "The Gravity Sock Mystery",
        "idea": {"selected_gap": {"trope": "bedtime_sleep"}},
        "pages": [
            {"page": 1, "text": "Elara hears a hum under the bed."},
            {"page": 2, "text": "Glint rolls toward the door!"},
            {"page": 3, "text": "What made the sock float?"},
        ],
        "quality": {
            "warnings": [
                {"code": "repetitive_openers", "severity": "warning", "page": 1},
                {"code": "repetitive_openers", "severity": "warning", "page": 2},
            ],
            "errors": [],
        },
        "craft": {"score": 91.0, "warnings": [{"code": "spread_end_hook", "page": 2}]},
        "review": {"score": 95.0},
    }


def _release_report() -> dict:
    return {
        "status": "FAIL",
        "publication_ready": False,
        "quality_gate": {
            "passed": False,
            "details": [
                {"file": "/tmp/art/page_024.png", "passed": False, "reference_similarity": 0.54,
                 "notes": ["visual similarity to the reference sheet is 0.54"]},
                {"file": "/tmp/art/page_001.png", "passed": True, "reference_similarity": 0.62},
            ],
        },
        "visual_review": {
            "reviewed": 4,
            "failures": [
                {"page": 3, "defects": ["Character mismatch: a human girl appears instead of the jelly blob"]},
                {"page": 4, "defects": ["Missing illustration"]},
            ],
        },
    }


def test_lessons_record_visual_failures_and_success_patterns():
    entry = ProductionLessonsService.entry_from_reports(
        _book(), _release_report(), {"seconds": 123.4, "timings": {"scenes_s": 50}}
    )

    assert entry["craft_score"] == 91.0
    assert entry["editorial_score"] == 95.0
    assert entry["visual_score"] == 50.0
    assert entry["warning_counts"]["repetitive_openers"] == 2
    assert entry["visual_failure_counts"] == {
        "character_mismatch": 1,
        "missing_illustration": 1,
        "reference_drift": 1,
    }
    assert entry["art_failures"][0]["file"] == "page_024.png"
    assert "reference_drift" in entry["art_failures"][0]["codes"]
    assert "question" in entry["page_turn_patterns"]
    assert entry["opening_patterns"]
    assert entry["ending_patterns"]
    assert entry["seconds"] == 123.4


def test_lessons_summary_feeds_the_next_prompt(tmp_path):
    service = ProductionLessonsService(path=tmp_path / "lessons.json")
    service.record(ProductionLessonsService.entry_from_reports(_book(), _release_report()))

    summary = service.summary()
    assert summary["recurring_errors"] == []
    assert summary["visual_failure_rules"][0]["code"] == "character_mismatch"
    assert summary["successful_openings"]
    assert summary["page_turn_patterns"][0]["pattern"] == "question"
    prompt = " ".join(service.prompt_lines())
    assert "character_mismatch" in prompt
    assert "Successful opening patterns" in prompt


def test_image_prompt_compiler_applies_visual_lessons():
    compiled = ImagePromptCompiler(
        lessons={"visual_failure_rules": [{"code": "character_mismatch", "count": 3}]}
    ).compile(
        {"title": "Page 1", "summary": "Elara follows a humming sock."},
        {"line": "soft ink"},
        [{"name": "Elara", "consistency_token": "elara_hero"}],
    )

    assert "avoid recurring visual defects" in compiled.positive
    assert "character_mismatch" in compiled.positive


def test_reference_download_filter_keeps_only_target_characters():
    files = [
        "latest/reference_manifest.json",
        "latest/reference_sheet.png",
        "latest/elara/close_01.png",
        "latest/glint/close_01.png",
        "latest/maya/close_01.png",
        "latest/old-book/close_01.png",
    ]
    selected = _select_pack_files(files, "latest", {"elara", "glint"})

    assert selected == [
        "latest/reference_manifest.json",
        "latest/reference_sheet.png",
        "latest/elara/close_01.png",
        "latest/glint/close_01.png",
    ]


def test_style_dataset_uses_only_gate_passed_scenes(tmp_path):
    art = tmp_path / "art"
    art.mkdir()
    for name in ("page_001.png", "wide_002.png", "wide_003.png", "cover_front.png"):
        Image.new("RGB", (64, 64), "white").save(art / name)
    report = {
        "publication_ready": True,
        "quality_gate": {
            "passed": True,
            "details": [
                {"file": str(art / "page_001.png"), "passed": True},
                {"file": str(art / "wide_002.png"), "passed": True},
                {"file": str(art / "wide_003.png"), "passed": False},
                {"file": str(art / "cover_front.png"), "passed": True},
            ],
        },
    }
    report_path = tmp_path / "release_report.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    out = tmp_path / "style"
    result = subprocess.run(
        [
            sys.executable, "scripts/style_dataset.py",
            "--report", str(report_path), "--art-dir", str(art), "--out", str(out),
            "--min-images", "2",
        ],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert sorted(path.name for path in out.glob("*.png")) == ["scene_001.png", "scene_002.png"]
    manifest = json.loads((out / "style_manifest.json").read_text(encoding="utf-8"))
    assert manifest["selected"] == 2


def test_style_lora_package_uses_style_captions(tmp_path):
    images = tmp_path / "scenes"
    images.mkdir()
    for index in range(8):
        image = Image.effect_noise((640, 640), 48 + index * 4).convert("RGB")
        image.save(images / f"scene_{index:02d}.png")
    package = LoraTrainerService().prepare_training_package(
        str(images),
        str(tmp_path / "out"),
        trigger_token="taleforge_style_v1",
        character_name="TaleForge Style",
        caption_template=STYLE_CAPTION_TEMPLATE,
        min_images=8,
        max_images=20,
        lora_kind="style",
    )
    caption = next(Path(package["dataset"]["concept_dir"]).glob("*.txt")).read_text(encoding="utf-8")
    assert "TaleForge Style" in caption
    assert "consistent linework" in caption
    assert package["lora_kind"] == "style"
