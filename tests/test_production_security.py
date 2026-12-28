from __future__ import annotations

import pytest

from app import create_app
from app.config import TestingConfig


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
