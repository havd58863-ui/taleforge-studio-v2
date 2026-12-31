"""The quality gate must accept bytes from an authorized caller and never
resolve a request-supplied path itself."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from app.services.quality_service import QualityService


def _png_bytes(size=(600, 900), colour=(120, 90, 60)) -> bytes:
    buffer = io.BytesIO()
    image = Image.new("RGB", size, colour)
    for x in range(0, size[0], 40):
        for y in range(0, size[1], 40):
            image.putpixel((x, y), (10, 10, 10))
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def test_bytes_mode_matches_path_mode(tmp_path):
    data = _png_bytes()
    source = tmp_path / "page.png"
    source.write_bytes(data)

    from_bytes = QualityService.evaluate_image("page.png", image_bytes=data)
    from_path = QualityService.evaluate_image("page.png", allowed_root=str(tmp_path))

    bytes_metrics = from_bytes["metrics"]
    path_metrics = from_path["metrics"]
    assert bytes_metrics["image_sha256"] == path_metrics["image_sha256"]
    assert bytes_metrics["perceptual_hash"] == path_metrics["perceptual_hash"]
    assert bytes_metrics["width_px"] == path_metrics["width_px"] == 600
    assert from_bytes["passed"] == from_path["passed"]
    assert set(path_metrics) <= set(bytes_metrics)


def test_bytes_mode_rejects_empty_payload():
    with pytest.raises(ValueError):
        QualityService.evaluate_image("page.png", image_bytes=b"")


def test_bytes_mode_still_requires_a_trusted_root_for_paths(tmp_path):
    (tmp_path / "page.png").write_bytes(_png_bytes())
    with pytest.raises(ValueError):
        QualityService.evaluate_image("page.png")


def test_path_mode_still_rejects_traversal(tmp_path):
    (tmp_path / "page.png").write_bytes(_png_bytes())
    with pytest.raises(ValueError):
        QualityService.evaluate_image("../page.png", allowed_root=str(tmp_path))
