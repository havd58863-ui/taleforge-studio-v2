"""The HTTP boundary must reject filesystem paths outside TaleForge storage.

Each test drives a real route through the Flask test client with a hostile
payload and asserts a 4xx with a stable error code. The matching positive test
proves the same route still works for a file inside the trusted root.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from app import create_app
from app.config import TestingConfig


@pytest.fixture()
def storage(tmp_path):
    roots = {
        "OUTPUT_DIR": tmp_path / "output",
        "STUDIO_DIR": tmp_path / "studio",
        "STUDIO_JOB_DIR": tmp_path / "jobs",
        "PRIVATE_DATA_DIR": tmp_path / "private",
        "LORA_DIR": tmp_path / "private" / "loras",
        "REFERENCE_DIR": tmp_path / "private" / "references",
        "DATASET_DIR": tmp_path / "private" / "datasets",
        "GENERATED_DIR": tmp_path / "private" / "generated",
    }
    for path in roots.values():
        path.mkdir(parents=True, exist_ok=True)
    return roots


@pytest.fixture()
def app(storage):
    class _Config(TestingConfig):
        TESTING = True

    for key, value in storage.items():
        setattr(_Config, key, str(value))
    return create_app(_Config)


@pytest.fixture()
def client(app):
    return app.test_client()


def _artwork(path: Path, size=(700, 1000)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", size, (235, 220, 195))
    draw = ImageDraw.Draw(image)
    for step in range(0, size[0], 40):
        draw.line([(step, 0), (size[0] - step, size[1])], fill=(60 + step % 150, 90, 120), width=6)
    image.save(path)
    return path


@pytest.mark.parametrize(
    "endpoint,payload",
    [
        ("/api/print/prepare", {"source_image": "/etc/passwd"}),
        ("/api/print/prepare", {"source_image": "../../etc/passwd"}),
        ("/api/print/prepare", {"source_image": "C:\\Windows\\win.ini"}),
        ("/api/coloring/page", {"source_image": "/etc/passwd"}),
        ("/api/images/fit", {"source_image": "/etc/passwd"}),
        ("/api/images/cmyk", {"source_image": "/etc/passwd"}),
        ("/api/ebook", {"cover_image": "/etc/passwd", "base_story": {"title": "x"}}),
        ("/api/export/bundle", {"product_name": "x", "files": ["/etc/passwd"]}),
        ("/api/export/bundle", {"product_name": "x", "files": ["../../etc/passwd"]}),
        ("/api/export/print-bundle", {"product_name": "x", "files": ["/etc/passwd"]}),
        (
            "/api/export/print-bundle",
            {"product_name": "x", "files": [], "output_dir": "/tmp/elsewhere"},
        ),
        ("/api/render/cover", {"title": "x", "output_name": "../../escape.pdf"}),
        ("/api/render/story", {"pages": ["a"], "output_name": "/tmp/escape.pdf"}),
    ],
)
def test_routes_reject_paths_outside_storage(client, endpoint, payload):
    response = client.post(endpoint, json=payload)

    assert response.status_code == 400, (endpoint, response.status_code, response.get_data(as_text=True))
    body = response.get_json()
    assert body["error"] == "path_not_allowed"
    assert "/etc/passwd" not in json.dumps(body)
    assert "win.ini" not in json.dumps(body)


def test_print_prepare_still_works_inside_output_dir(client, storage):
    source = _artwork(storage["OUTPUT_DIR"] / "art" / "page.png")

    response = client.post(
        "/api/print/prepare",
        json={
            "source_image": str(source),
            "output_path": str(storage["OUTPUT_DIR"] / "art" / "page.print.png"),
            "trim_size": "US_6_X_9",
            "page_type": "full_bleed",
        },
    )

    assert response.status_code == 200, response.get_data(as_text=True)
    body = response.get_json()
    assert body["passed"] in {True, False}
    assert set(body["gate"]) >= {"resolution_ok", "sharpness_ok", "exposure_ok", "print_score_ok"}
    assert Path(body["output"]).is_relative_to(storage["OUTPUT_DIR"].resolve())


def test_export_bundle_copies_only_authorized_files(client, storage):
    source = storage["OUTPUT_DIR"] / "interior.pdf"
    source.write_bytes(b"%PDF-1.4 test")

    response = client.post(
        "/api/export/bundle",
        json={"product_name": "luna", "files": [str(source)], "zip": False},
    )

    assert response.status_code == 200, response.get_data(as_text=True)
    body = response.get_json()
    bundle = Path(body["path"]).resolve()
    assert bundle.is_relative_to(storage["OUTPUT_DIR"].resolve())
    assert (bundle / "interior.pdf").read_bytes() == b"%PDF-1.4 test"


def test_export_bundle_product_name_cannot_escape_output_dir(client, storage):
    source = storage["OUTPUT_DIR"] / "interior.pdf"
    source.write_bytes(b"%PDF-1.4 test")

    response = client.post(
        "/api/export/bundle",
        json={"product_name": "../../../escaped", "files": [str(source)], "zip": False},
    )

    assert response.status_code == 200, response.get_data(as_text=True)
    bundle = Path(response.get_json()["path"]).resolve()
    assert bundle.is_relative_to(storage["OUTPUT_DIR"].resolve())


def test_images_fit_writes_only_inside_output_dir(client, storage):
    source = _artwork(storage["OUTPUT_DIR"] / "art" / "fit.png", size=(200, 300))

    response = client.post(
        "/api/images/fit",
        json={
            "source_image": str(source),
            "output_image": str(storage["OUTPUT_DIR"] / "art" / "fitted.png"),
        },
    )

    assert response.status_code == 200, response.get_data(as_text=True)
    assert Path(response.get_json()["path"]).is_relative_to(storage["OUTPUT_DIR"].resolve())


def test_render_cover_accepts_plain_output_name(client, storage):
    response = client.post(
        "/api/render/cover",
        json={"title": "Luna", "output_name": "cover_ok.pdf", "trim_size": "US_6_X_9"},
    )

    assert response.status_code == 200, response.get_data(as_text=True)
    produced = Path(response.get_json()["path"]).resolve()
    assert produced.is_relative_to(storage["OUTPUT_DIR"].resolve())
    assert produced.name == "cover_ok.pdf"


def test_export_bundle_is_repeatable_for_the_same_product(tmp_path):
    """A second export must not be rejected just because the bundle dir exists."""
    from app.services.export_service import ExportService

    out = tmp_path / "out"
    out.mkdir()
    source = out / "cover.pdf"
    source.write_bytes(b"%PDF-1.4\n%stub\n")

    exporter = ExportService(str(out))
    first = exporter.create_bundle("Luna and the Lantern Forest", [str(source)], metadata={"run": 1})
    second = exporter.create_bundle("Luna and the Lantern Forest", [str(source)], metadata={"run": 2})

    assert Path(first) == Path(second)
    assert (Path(second) / "metadata.json").exists()


# ---------------------------------------------------------------- print roots
def test_print_prepare_accepts_source_and_target_in_different_roots(client, storage):
    """Artwork may live in the reference tree while the page lands in output."""
    source = _artwork(storage["REFERENCE_DIR"] / "art" / "page.png")
    target = storage["OUTPUT_DIR"] / "art" / "page.print.png"

    response = client.post(
        "/api/print/prepare",
        json={
            "source_image": str(source),
            "output_path": str(target),
            "trim_size": "US_6_X_9",
            "page_type": "full_bleed",
        },
    )

    assert response.status_code == 200, response.get_data(as_text=True)
    assert Path(response.get_json()["output"]).is_relative_to(storage["OUTPUT_DIR"].resolve())


def test_print_prepare_rejects_a_target_outside_every_root(client, storage, tmp_path):
    source = _artwork(storage["OUTPUT_DIR"] / "art" / "page.png")
    outside = tmp_path / "elsewhere"
    outside.mkdir()

    response = client.post(
        "/api/print/prepare",
        json={"source_image": str(source), "output_path": str(outside / "page.png")},
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == "path_not_allowed"


def test_print_prepare_rejects_a_source_symlink_that_escapes_the_root(client, storage, tmp_path):
    secret = _artwork(tmp_path / "secret.png")
    link = storage["REFERENCE_DIR"] / "linked.png"
    link.symlink_to(secret)

    response = client.post("/api/print/prepare", json={"source_image": str(link)})

    assert response.status_code == 400
    assert response.get_json()["error"] == "path_not_allowed"


def test_print_prepare_rejects_a_target_through_a_symlinked_directory(client, storage, tmp_path):
    source = _artwork(storage["OUTPUT_DIR"] / "art" / "page.png")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (storage["OUTPUT_DIR"] / "escape").symlink_to(outside, target_is_directory=True)

    response = client.post(
        "/api/print/prepare",
        json={"source_image": str(source), "output_path": str(storage["OUTPUT_DIR"] / "escape" / "page.png")},
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == "path_not_allowed"


def test_prepare_service_needs_a_root_for_both_sides(storage):
    """One root is not enough when the source and the target live in different trees."""
    from app.services.page_layout_service import PageLayoutService
    from app.services.print_image_service import PrintImageService
    from app.services.storage_paths import PathNotAllowed

    source = _artwork(storage["REFERENCE_DIR"] / "art" / "page.png")
    target = storage["OUTPUT_DIR"] / "art" / "page.print.png"
    layout = PageLayoutService.build_layout(trim_size="US_6_X_9", page_type="full_bleed")

    with pytest.raises(PathNotAllowed):
        PrintImageService().prepare(
            str(source), layout, str(target), allowed_roots=(str(storage["REFERENCE_DIR"]),)
        )

    result = PrintImageService().prepare(
        str(source),
        layout,
        str(target),
        allowed_roots=(str(storage["REFERENCE_DIR"]), str(storage["OUTPUT_DIR"])),
    )
    assert Path(result["output"]) == target.resolve()
