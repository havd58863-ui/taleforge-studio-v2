from __future__ import annotations

import pytest
from PIL import Image

from app import create_app
from app.config import TestingConfig
from app.services.quality_service import QualityService


class ProductionTestConfig(TestingConfig):
    APP_ENV = "production"
    SECRET_KEY = "taleforge-test-secret-key-with-more-than-32-characters"
    TALEFORGE_ACCESS_PIN = "24681357"


def test_production_startup_rejects_default_or_short_secret_key():
    class UnsafeSecretConfig(ProductionTestConfig):
        SECRET_KEY = "dev-secret-key"

    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        create_app(UnsafeSecretConfig)


def test_production_startup_requires_operator_pin():
    class MissingPinConfig(ProductionTestConfig):
        TALEFORGE_ACCESS_PIN = ""

    with pytest.raises(RuntimeError, match="TALEFORGE_ACCESS_PIN"):
        create_app(MissingPinConfig)


def test_production_api_and_admin_require_operator_session(tmp_path):
    class AppConfig(ProductionTestConfig):
        STUDIO_DIR = str(tmp_path / "studio")
        STUDIO_JOB_DIR = str(tmp_path / "jobs")
        OUTPUT_DIR = str(tmp_path / "output")

    app = create_app(AppConfig)
    client = app.test_client()

    api = client.get("/api/stories")
    admin = client.get("/admin/")

    assert api.status_code == 401
    assert api.get_json()["error"] == "pin_required"
    assert admin.status_code == 302
    assert "/studio/login" in admin.headers["Location"]


def test_production_health_and_login_remain_public(tmp_path):
    class AppConfig(ProductionTestConfig):
        STUDIO_DIR = str(tmp_path / "studio")
        STUDIO_JOB_DIR = str(tmp_path / "jobs")
        OUTPUT_DIR = str(tmp_path / "output")

    client = create_app(AppConfig).test_client()

    assert client.get("/api/health").status_code == 200
    assert client.get("/studio/login").status_code == 200


def test_operator_login_unlocks_api_and_admin_routes(tmp_path):
    class AppConfig(ProductionTestConfig):
        STUDIO_DIR = str(tmp_path / "studio")
        STUDIO_JOB_DIR = str(tmp_path / "jobs")
        OUTPUT_DIR = str(tmp_path / "output")

    client = create_app(AppConfig).test_client()
    login = client.post(
        "/studio/login",
        data={"pin": "24681357", "next": "/dashboard"},
    )
    assert login.status_code == 302

    assert client.get("/api/stories").status_code == 200
    assert client.get("/admin/").status_code == 200



def _authenticated_quality_client(tmp_path):
    class AppConfig(ProductionTestConfig):
        OUTPUT_DIR = str(tmp_path / "output")
        STUDIO_DIR = str(tmp_path / "studio")
        STUDIO_JOB_DIR = str(tmp_path / "jobs")
        PRIVATE_DATA_DIR = str(tmp_path / "private")
        GENERATED_DIR = str(tmp_path / "generated")
        REFERENCE_DIR = str(tmp_path / "references")

    client = create_app(AppConfig).test_client()
    response = client.post(
        "/studio/login",
        data={"pin": "24681357", "next": "/dashboard"},
    )
    assert response.status_code == 302
    return client


def test_quality_image_accepts_image_beneath_an_allowed_root(tmp_path):
    client = _authenticated_quality_client(tmp_path)
    image_path = tmp_path / "output" / "quality" / "valid.png"
    image_path.parent.mkdir(parents=True)
    Image.new("RGB", (64, 96), (120, 80, 40)).save(image_path)

    response = client.post(
        "/api/quality/image",
        json={"root": "output", "image": "quality/valid.png"},
    )

    assert response.status_code == 200
    assert "metrics" in response.get_json()


@pytest.mark.parametrize(
    "image_path",
    [
        "/etc/passwd",
        "../outside.png",
        "quality\\..\\outside.png",
        "C:/private/secret.png",
        "",
    ],
)
def test_quality_image_rejects_absolute_and_parent_traversal_paths(tmp_path, image_path):
    client = _authenticated_quality_client(tmp_path)
    response = client.post(
        "/api/quality/image",
        json={"root": "output", "image": image_path},
    )
    assert response.status_code == 400
    assert response.get_json()["error"] == "invalid_image_path"


def test_quality_image_rejects_symlink_escape(tmp_path):
    client = _authenticated_quality_client(tmp_path)
    outside = tmp_path / "outside.png"
    Image.new("RGB", (64, 96), (120, 80, 40)).save(outside)
    root = tmp_path / "output"
    root.mkdir(parents=True, exist_ok=True)
    (root / "escape.png").symlink_to(outside)

    response = client.post(
        "/api/quality/image",
        json={"root": "output", "image": "escape.png"},
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == "invalid_image_path"


@pytest.mark.parametrize(
    "root_name,image_path",
    [
        ("unknown", "valid.png"),
        ("output", "missing.png"),
        ("output", "folder"),
        ("output", "notes.txt"),
    ],
)
def test_quality_image_rejects_missing_non_image_and_directory_paths(
    tmp_path, root_name, image_path
):
    client = _authenticated_quality_client(tmp_path)
    (tmp_path / "output" / "folder").mkdir(parents=True, exist_ok=True)

    response = client.post(
        "/api/quality/image",
        json={"root": root_name, "image": image_path},
    )

    assert response.status_code == 400
    assert response.get_json()["error"] in {"invalid_image_root", "invalid_image_path"}



def test_quality_service_resolves_relative_images_only_inside_the_trusted_root(tmp_path):
    root = tmp_path / "output"
    root.mkdir()
    valid = root / "valid.png"
    Image.new("RGB", (64, 96), (120, 80, 40)).save(valid)

    result = QualityService.evaluate_image_from_root(
        "valid.png",
        allowed_root=str(root),
    )
    assert result["metrics"]["image_sha256"]

    outside = tmp_path / "outside.png"
    Image.new("RGB", (64, 96), (120, 80, 40)).save(outside)
    with pytest.raises(ValueError, match="invalid_image_path"):
        QualityService.evaluate_image_from_root(
            "../outside.png",
            allowed_root=str(root),
        )

    backslash_name = root / "single\\slash.png"
    Image.new("RGB", (64, 96), (120, 80, 40)).save(backslash_name)
    with pytest.raises(ValueError, match="invalid_image_path"):
        QualityService.evaluate_image_from_root(
            "single\\slash.png",
            allowed_root=str(root),
        )

    (root / "escape.png").symlink_to(outside)
    with pytest.raises(ValueError, match="invalid_image_path"):
        QualityService.evaluate_image_from_root(
            "escape.png",
            allowed_root=str(root),
        )



def test_production_internal_error_response_does_not_leak_exception_details(tmp_path):
    class AppConfig(ProductionTestConfig):
        STUDIO_DIR = str(tmp_path / "studio")
        STUDIO_JOB_DIR = str(tmp_path / "jobs")
        OUTPUT_DIR = str(tmp_path / "output")

    app = create_app(AppConfig)

    def trigger_internal_error():
        raise RuntimeError("private filesystem path: /srv/taleforge/private")

    app.add_url_rule(
        "/test/internal-error",
        endpoint="test_internal_error",
        view_func=trigger_internal_error,
    )
    response = app.test_client().get("/test/internal-error")

    assert response.status_code == 500
    assert response.get_json()["message"] == "An unexpected error occurred"
    assert "/srv/taleforge/private" not in response.get_data(as_text=True)



def test_quality_service_rechecks_root_after_file_path_is_resolved(tmp_path, monkeypatch):
    root = tmp_path / "output"
    root.mkdir()
    image_path = root / "candidate.png"
    Image.new("RGB", (1800, 1800), (120, 80, 40)).save(image_path)
    outside = tmp_path / "outside.png"
    Image.new("RGB", (1800, 1800), (80, 120, 40)).save(outside)

    original = QualityService.evaluate_image

    def swap_to_external_symlink_before_open(path, *args, **kwargs):
        target = Path(path)
        target.unlink()
        target.symlink_to(outside)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(
        QualityService,
        "evaluate_image",
        staticmethod(swap_to_external_symlink_before_open),
    )

    with pytest.raises(ValueError, match="outside the allowed storage root"):
        QualityService.evaluate_image_from_root(
            "candidate.png",
            allowed_root=str(root),
        )
