import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter

pytest.importorskip("torch")
pytest.importorskip("spandrel")

from app.services.image_engine_service import ImageEngineService  # noqa: E402
from app.services.quality_service import QualityService  # noqa: E402
from app.services.super_resolution_service import SuperResolutionService  # noqa: E402


def _service(tmp_path: Path, **kwargs) -> SuperResolutionService:
    return SuperResolutionService(
        model=os.getenv("TALEFORGE_SUPERRES_TEST_MODEL", "anime"),
        cache_dir=str(tmp_path / "models"),
        tile=128,
        overlap=32,
        device="cpu",
        half=False,
        **kwargs,
    )


def _soft_storybook_image(path: Path) -> None:
    image = Image.new("RGB", (192, 192), (248, 240, 222))
    draw = ImageDraw.Draw(image)
    draw.rectangle((16, 20, 176, 176), fill=(72, 132, 190), outline=(24, 36, 52), width=3)
    draw.ellipse((54, 58, 138, 142), fill=(218, 86, 64), outline=(30, 24, 20), width=4)
    draw.line((20, 150, 172, 40), fill=(240, 206, 80), width=5)
    image.filter(ImageFilter.GaussianBlur(1.4)).save(path)


def test_super_resolution_sharpens_without_tile_seams(tmp_path, monkeypatch):
    monkeypatch.setenv("TALEFORGE_SUPERRES_CACHE", str(tmp_path / "models"))
    source = tmp_path / "soft.png"
    _soft_storybook_image(source)
    before = QualityService.analyze_image(str(source))["sharpness"]

    output = tmp_path / "sharp.png"
    engine = ImageEngineService()
    engine.superres = True
    engine.superres_model = os.getenv("TALEFORGE_SUPERRES_TEST_MODEL", "anime")
    engine.superres_tile = 128
    engine.superres_overlap = 32
    info = engine._finalize_generated_image(source.read_bytes(), output, 384, 384)
    superres = info["super_resolution"]

    assert superres["backend"] == "spandrel"
    assert info["output_size"] == [384, 384]
    assert superres["output_size"] == [384, 384]
    with Image.open(output) as image:
        assert image.size == (384, 384)
    after = QualityService.analyze_image(str(output))["sharpness"]
    assert after > before * 1.5, (before, after)

    gradient = np.zeros((192, 192, 3), dtype=np.uint8)
    for y in range(192):
        gradient[y, :, 0] = 100 + y // 4
        gradient[y, :, 1] = 120 + y // 5
        gradient[y, :, 2] = 150
    gradient_path = tmp_path / "gradient.png"
    Image.fromarray(gradient).save(gradient_path)
    seam_output = tmp_path / "gradient-out.png"
    _service(tmp_path).upscale(gradient_path, 384, 384, seam_output)
    with Image.open(seam_output) as image:
        gray = np.asarray(image.convert("L"), dtype=np.float32)
    adjacent = np.abs(np.diff(gray, axis=1))
    assert float(adjacent.max()) <= 12.0, float(adjacent.max())
