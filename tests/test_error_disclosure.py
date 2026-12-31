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


def test_every_environment_hides_the_detail(tmp_path, caplog):
    """The exception text is a log artefact, never a response field.

    Development used to echo it. A handler cannot tell a harmless message from
    one that carries a path or a token, so the rule is now the same everywhere
    and the correlation id is the only bridge to the log.
    """
    import logging

    app = create_app(TestingConfig)
    app.config["PROPAGATE_EXCEPTIONS"] = False

    @app.route("/boom")
    def boom():  # pragma: no cover - raised on purpose
        raise RuntimeError(SECRET)

    with caplog.at_level(logging.ERROR):
        response = app.test_client().get("/boom")

    body = response.get_json()
    assert response.status_code == 500
    assert body["message"] == "The request could not be completed."
    assert "super-secret-value" not in response.get_data(as_text=True)
    assert "tokens.py" not in response.get_data(as_text=True)
    assert body["error_id"] in caplog.text


def test_api_handler_never_echoes_the_exception_value(tmp_path):
    """A validation error that carries a path must still answer generically."""
    from flask import jsonify

    from app.services.error_reporting import report_error

    app = _boom_app(tmp_path)

    @app.route("/handler/leaky")
    def leaky():
        try:
            raise ValueError(f"cannot read {SECRET}")
        except ValueError as exc:
            return jsonify(report_error(exc, "invalid_request")), 400

    response = app.test_client().get("/handler/leaky")
    body = response.get_json()

    assert response.status_code == 400
    assert body["message"] == "The request could not be completed."
    assert "super-secret-value" not in response.get_data(as_text=True)
    assert "tokens.py" not in response.get_data(as_text=True)
    assert body["error_id"]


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


def _api_boom_app(tmp_path, **overrides):
    """An app whose API handler catches the failure the way the routes do."""
    from flask import jsonify

    from app.services.error_reporting import report_error

    app = _boom_app(tmp_path, **overrides)

    @app.route("/handler/boom")
    def api_boom():
        try:
            raise RuntimeError(SECRET)
        except RuntimeError as exc:
            return jsonify(report_error(exc, "provider_failed")), 400

    return app


def test_api_failure_returns_a_correlation_id_and_logs_the_detail(tmp_path, caplog):
    import logging

    app = _api_boom_app(tmp_path)
    with caplog.at_level(logging.ERROR):
        response = app.test_client().get("/handler/boom")

    body = response.get_json()
    assert response.status_code == 400
    assert body["error"] == "provider_failed"
    assert len(body["error_id"]) == 12
    assert body["message"] == "The request could not be completed."
    assert "super-secret-value" not in response.get_data(as_text=True)
    logged = " ".join(record.getMessage() for record in caplog.records)
    assert body["error_id"] in logged
    assert "super-secret-value" in logged


def test_two_failures_do_not_share_an_id(tmp_path):
    app = _api_boom_app(tmp_path)
    client = app.test_client()

    first = client.get("/handler/boom").get_json()["error_id"]
    second = client.get("/handler/boom").get_json()["error_id"]

    assert first != second


def test_a_stray_expose_flag_cannot_open_production(tmp_path, monkeypatch):
    monkeypatch.setenv("EXPOSE_ERROR_DETAILS", "1")
    app = _boom_app(tmp_path, EXPOSE_ERROR_DETAILS="1")

    response = app.test_client().get("/boom")

    body = response.get_json()
    assert body["message"] == "The request could not be completed."
    assert "super-secret-value" not in response.get_data(as_text=True)
