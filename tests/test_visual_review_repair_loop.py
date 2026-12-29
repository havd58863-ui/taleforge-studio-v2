"""The visual review gate automatically repairs flagged pages once."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]


def _load_visual_review_script():
    path = ROOT / "scripts" / "visual_review.py"
    spec = importlib.util.spec_from_file_location("visual_review_script", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_visual_review_repair_round_archives_failure_and_regenerates_only_flagged_page(
    monkeypatch, tmp_path
):
    module = _load_visual_review_script()
    art_dir = tmp_path / "art"
    art_dir.mkdir()
    image = art_dir / "page_001.png"
    Image.new("RGB", (64, 64), (10, 20, 30)).save(image)

    book_path = tmp_path / "book.json"
    book_path.write_text(
        json.dumps({"title": "Test", "trim_size": "US_6_X_9", "pages": [{"page": 1, "scene": "Maya holds a lantern"}]}),
        encoding="utf-8",
    )
    manifest_path = tmp_path / "scene_prompts.json"
    manifest_path.write_text(
        json.dumps({
            "engine": "sdxl",
            "seed_base": 1234,
            "items": [{
                "page": 1,
                "filename": "page_001.png",
                "characters": ["Maya"],
                "shot_spec": {"shot_type": "wide", "focal_point": "Maya holds a lantern"},
            }],
        }),
        encoding="utf-8",
    )
    reference_manifest = tmp_path / "reference_manifest.json"
    sheet = tmp_path / "reference_sheet.png"
    Image.new("RGB", (32, 32), (30, 40, 50)).save(sheet)
    reference_manifest.write_text(
        json.dumps({"approved": True, "sheet": {"path": str(sheet)}}),
        encoding="utf-8",
    )
    output_path = tmp_path / "visual_review.json"
    review = {
        "passed": False,
        "failures": [{
            "page": 1,
            "image": str(image),
            "defects": ["anatomy_ok failed"],
            "observed_shot_type": "wide",
        }],
    }

    class _FakeService:
        def review_book(self, book, root, out_path, scene_manifest):
            return {"passed": True, "reviewed": 1, "failures": [], "pages": [{"page": 1, "passed": True}]}

    output_path.write_text(json.dumps(review), encoding="utf-8")
    commands = []
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda command, **kwargs: commands.append((command, kwargs)) or SimpleNamespace(returncode=0),
    )
    from app.services.studio_service import StudioService
    monkeypatch.setattr(StudioService, "unload_ollama", staticmethod(lambda log: log("unloaded")))

    updated = module._repair_failed_pages(
        review=review,
        book=json.loads(book_path.read_text(encoding="utf-8")),
        book_path=book_path,
        art_dir=art_dir,
        scene_manifest_path=manifest_path,
        reference_manifest_path=reference_manifest,
        output_path=output_path,
        service=_FakeService(),
        round_number=1,
        max_retries=3,
    )

    assert updated["passed"] is True
    assert commands
    command = commands[0][0]
    assert "--only-page" in command and "1" in command
    assert "--repair-plan" in command
    assert "--reference-manifest" in command
    assert (art_dir / ".rejected" / "round_01" / "page_001.png").is_file()
    assert (tmp_path / "visual_review.round_01.json").is_file()


def test_visual_review_does_not_repair_without_approved_reference_manifest(tmp_path):
    module = _load_visual_review_script()
    art_dir = tmp_path / "art"
    art_dir.mkdir()
    book_path = tmp_path / "book.json"
    book_path.write_text("{}", encoding="utf-8")
    manifest_path = tmp_path / "scene_prompts.json"
    manifest_path.write_text(json.dumps({"items": []}), encoding="utf-8")
    reference_manifest = tmp_path / "reference_manifest.json"
    reference_manifest.write_text(json.dumps({"approved": False}), encoding="utf-8")

    result = module._repair_failed_pages(
        review={"passed": False, "failures": [{"page": 1, "defects": ["anatomy"]}]},
        book={},
        book_path=book_path,
        art_dir=art_dir,
        scene_manifest_path=manifest_path,
        reference_manifest_path=reference_manifest,
        output_path=tmp_path / "visual_review.json",
        service=object(),
        round_number=1,
        max_retries=3,
    )

    assert result is None
