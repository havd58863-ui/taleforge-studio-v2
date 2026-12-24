"""Spatial ControlNet and scene-plan guards against portrait pages."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from app.services.image_engine_service import ImageEngineService
from app.services.scene_plan_service import scene_image_plan


def test_control_image_uses_layout_not_reference(tmp_path, monkeypatch):
    monkeypatch.setenv("IMAGE_PROVIDER", "diffusers")
    reference = tmp_path / "portrait.png"
    Image.new("RGB", (256, 256), "black").save(reference)
    energy = ImageEngineService()
    control = energy._control_image(
        str(reference),
        384,
        576,
        "bottom",
        {
            "shot_type": "wide",
            "subject_mask": [0.32, 0.40, 0.68, 0.86],
            "negative_space_zone": "bottom",
        },
    )
    assert control.size == (384, 576)
    gray = control.convert("L")
    # The reserved text zone stays empty, unlike a black reference portrait.
    bottom = gray.crop((0, int(576 * 0.82), 384, 576))
    assert bottom.getextrema()[0] >= 245
    # A horizon and environment edges exist outside the reserved zone.
    upper = gray.crop((0, 0, 384, int(576 * 0.60)))
    assert upper.getextrema()[1] > 200
    assert upper.getextrema()[0] < 100


def test_scene_plan_matches_wide_and_single_page_names(tmp_path):
    pages = [
        SimpleNamespace(page=1, kind="front_matter", spread=None),
        SimpleNamespace(page=5, kind="story", spread=None),
        SimpleNamespace(page=8, kind="story", spread="left"),
        SimpleNamespace(page=9, kind="story", spread="right"),
    ]
    structure = SimpleNamespace(pages=pages)
    plan = scene_image_plan(structure, tmp_path)
    assert plan[0] is None
    assert Path(plan[1]).name == "page_001.png"
    assert Path(plan[2]).name == "wide_008.png"
    assert Path(plan[3]).name == "wide_008.png"
