"""API file paths must remain inside explicitly configured storage roots."""

from __future__ import annotations

from pathlib import Path

import pytest
from flask import Flask

from app.routes.api_routes import _resolve_api_path, api_bp


def _test_app(tmp_path: Path) -> Flask:
    app = Flask(__name__)
    for key in ("OUTPUT_DIR", "STUDIO_DIR", "PRIVATE_DATA_DIR", "GENERATED_DIR", "REFERENCE_DIR"):
        root = tmp_path / key.lower()
        root.mkdir(parents=True, exist_ok=True)
        app.config[key] = str(root)
    app.register_blueprint(api_bp, url_prefix="/api")
    return app


def test_api_path_accepts_only_files_inside_the_selected_trusted_root(tmp_path):
    app = _test_app(tmp_path)
    root = Path(app.config["OUTPUT_DIR"])
    inside = root / "art" / "page.png"
    inside.parent.mkdir()
    inside.write_bytes(b"image")

    with app.app_context():
        assert _resolve_api_path("art/page.png", "output", "source_image", must_exist=True) == str(inside)
        assert _resolve_api_path(str(inside), "output", "source_image", must_exist=True) == str(inside)


@pytest.mark.parametrize(
    "value",
    [
        "../outside.png",
        "../../etc/passwd",
        "/etc/passwd",
        "art/../../outside.png",
    ],
)
def test_api_path_rejects_traversal_and_absolute_paths_outside_root(tmp_path, value):
    app = _test_app(tmp_path)
    with app.app_context(), pytest.raises(ValueError):
        _resolve_api_path(value, "output", "source_image", must_exist=True)


def test_api_path_rejects_symlinks_that_escape_trusted_root(tmp_path):
    app = _test_app(tmp_path)
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"not an image")
    root = Path(app.config["OUTPUT_DIR"])
    (root / "escape.png").symlink_to(outside)

    with app.app_context(), pytest.raises(ValueError):
        _resolve_api_path("escape.png", "output", "source_image", must_exist=True)


def test_api_output_path_creates_parent_only_inside_trusted_root(tmp_path):
    app = _test_app(tmp_path)
    with app.app_context():
        result = _resolve_api_path(
            "generated/book/page.png", "output", "output_path", must_exist=False
        )
    assert Path(result).parent.is_dir()
    assert Path(result).is_relative_to(Path(app.config["OUTPUT_DIR"]))


@pytest.mark.parametrize(
    ("route", "payload"),
    [
        ("/api/images/fit", {"source_image": "../../etc/passwd"}),
        ("/api/images/cmyk", {"source_image": "/etc/passwd"}),
        ("/api/print/prepare", {"source_image": "../outside.png"}),
        ("/api/coloring/page", {"source_image": "../../outside.png"}),
        ("/api/render/story", {"page_images": ["../../etc/passwd"]}),
        ("/api/export/bundle", {"files": ["../../etc/passwd"]}),
        ("/api/export/print-bundle", {"files": ["/etc/passwd"]}),
        ("/api/images/generate", {"prompt": "a lantern", "reference_image_path": "/etc/passwd"}),
    ],
)
def test_api_routes_reject_external_file_paths_before_processing(tmp_path, route, payload):
    app = _test_app(tmp_path)
    response = app.test_client().post(route, json=payload)
    assert response.status_code == 400


@pytest.mark.parametrize(
    ("route", "payload"),
    [
        ("/api/render/cover", {"output_name": "../../outside.pdf"}),
        ("/api/render/story", {"output_name": "../outside.pdf"}),
        ("/api/render/wrap-cover", {"output_name": "/tmp/outside.pdf"}),
    ],
)
def test_render_api_rejects_output_filenames_with_path_segments(tmp_path, route, payload):
    app = _test_app(tmp_path)
    response = app.test_client().post(route, json=payload)
    assert response.status_code == 400


def test_render_service_rejects_output_filename_path_traversal(tmp_path):
    from app.services.render_service import RenderService

    service = RenderService(str(tmp_path / "render"))
    with pytest.raises(ValueError, match="simple filename"):
        service._safe_output_path("../outside.pdf")


def test_export_service_sanitizes_product_names_and_contains_sources(tmp_path):
    from app.services.export_service import ExportService

    root = tmp_path / "output"
    root.mkdir()
    source = root / "interior.pdf"
    source.write_bytes(b"pdf")
    service = ExportService(str(root))

    target = Path(service.create_bundle("../../escape", [str(source)]))

    assert target.is_relative_to(root.resolve())
    assert (target / "interior.pdf").is_file()
    with pytest.raises(ValueError, match="source must remain inside"):
        service.create_bundle("safe", [str(tmp_path / "outside.pdf")])


def test_prompt_compilation_rejects_external_reference_image_paths(tmp_path):
    app = _test_app(tmp_path)
    response = app.test_client().post(
        "/api/prompts/compile",
        json={"scene": {"summary": "A lantern in a forest"}, "reference_image_path": "../../etc/passwd"},
    )
    assert response.status_code == 400
