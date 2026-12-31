"""Production responses must not leak internals, and must carry security headers."""
from __future__ import annotations

import pytest

from app import create_app
from app.config import Config, TestingConfig

SECRET = "/srv/app/private/tokens.py token=super-secret-value"


@pytest.fixture()
def client():
    app = create_app(TestingConfig)
    with app.test_client() as test_client:
        yield test_client


def _boom_app(tmp_path, **overrides):
    class _Config(Config):
        TESTING = False
        APP_ENV = "production"
        SECRET_KEY = "x" * 48
        TALEFORGE_ACCESS_PIN = "12345678"
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'boom.db'}"
        OUTPUT_DIR = str(tmp_path / "output")
        PRIVATE_DATA_DIR = str(tmp_path / "private")
        LORA_DIR = str(tmp_path / "private" / "loras")
        REFERENCE_DIR = str(tmp_path / "private" / "references")
        DATASET_DIR = str(tmp_path / "private" / "datasets")
        GENERATED_DIR = str(tmp_path / "private" / "generated")
        STUDIO_DIR = str(tmp_path / "studio")
        STUDIO_JOB_DIR = str(tmp_path / "jobs")

    for key, value in overrides.items():
        setattr(_Config, key, value)

    app = create_app(_Config)

    @app.route("/boom")
    def boom():  # pragma: no cover - raised on purpose
        raise RuntimeError(SECRET)

    return app


def test_production_hides_internal_error_detail(tmp_path):
    app = _boom_app(tmp_path)
    response = app.test_client().get("/boom")

    assert response.status_code == 500
    body = response.get_json()
    assert body["error"] == "internal_server_error"
    assert body["message"] == "The request could not be completed."
    assert "super-secret-value" not in response.get_data(as_text=True)
    assert "tokens.py" not in response.get_data(as_text=True)
    assert body["error_id"]


def test_development_and_tests_keep_the_detail(tmp_path):
    app = create_app(TestingConfig)

    @app.route("/boom")
    def boom():  # pragma: no cover - raised on purpose
        raise RuntimeError(SECRET)

    response = app.test_client().get("/boom")

    assert response.status_code == 500
    assert "super-secret-value" in response.get_json()["message"]


def test_security_headers_on_normal_response(client):
    response = client.get("/api/health")

    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    policy = response.headers["Content-Security-Policy"]
    assert "default-src 'self'" in policy
    assert "frame-ancestors 'none'" in policy
    assert "object-src 'none'" in policy


def test_hsts_only_over_https(tmp_path):
    app = _boom_app(tmp_path, SECURITY_HEADERS_ENABLED=True)
    app.add_url_rule("/ok", "ok", lambda: ("ok", 200))
    client = app.test_client()

    plain = client.get("/ok")
    secure = client.get("/ok", base_url="https://taleforge.example")

    assert "Strict-Transport-Security" not in plain.headers
    assert secure.headers["Strict-Transport-Security"].startswith("max-age=31536000")


def test_headers_can_be_disabled_for_embedded_proxies(tmp_path):
    app = _boom_app(tmp_path, SECURITY_HEADERS_ENABLED=False)
    app.add_url_rule("/ok", "ok", lambda: ("ok", 200))

    response = app.test_client().get("/ok")

    assert "X-Frame-Options" not in response.headers


@pytest.mark.parametrize("marker", ["TODO", "FIXME"])
def test_production_does_not_echo_payload_in_error(marker):
    """Guard against a future handler interpolating request data into errors."""
    from app.services.error_reporting import public_error_message

    assert public_error_message(RuntimeError(marker), config={"APP_ENV": "production"}) == (
        "The request could not be completed."
    )
