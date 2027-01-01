"""TaleForge Studio — application factory."""
from __future__ import annotations

import os
import uuid

from flask import Flask, jsonify, redirect, request, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import Config
from .extensions import db, init_redis


def _is_production(config) -> bool:
    return str(config.get("APP_ENV", "development")).strip().lower() in {"production", "prod"}


def _validate_production_config(config) -> None:
    """Fail closed rather than running a production instance with development credentials."""
    if not _is_production(config):
        return
    secret_key = str(config.get("SECRET_KEY") or "")
    if (
        len(secret_key) < 32
        or secret_key in {"dev-secret-key", "change-me-in-production"}
    ):
        raise RuntimeError(
            "Production requires a non-default SECRET_KEY containing at least 32 characters"
        )
    pin = str(config.get("TALEFORGE_ACCESS_PIN") or "").strip()
    if len(pin) < 8:
        raise RuntimeError(
            "Production requires TALEFORGE_ACCESS_PIN containing at least 8 characters"
        )
    if str(config.get("MINIO_ENDPOINT") or "").strip():
        object_secret = str(config.get("MINIO_SECRET_KEY") or "").strip()
        if len(object_secret) < 12 or object_secret in {"taleforge123", "minioadmin"}:
            raise RuntimeError(
                "Production requires a non-default MINIO_SECRET_KEY of at least 12 characters"
            )


def create_app(config_object=None) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config_object or Config)
    _validate_production_config(app.config)
    # Tailscale Serve forwards X-Forwarded-Proto/Host; trusting them keeps URLs
    # and secure-cookie decisions correct behind the local proxy. X-Forwarded-For
    # is trusted only up to TRUSTED_PROXY_HOPS, because the PIN throttle keys on
    # remote_addr and a client-supplied header must not choose its own bucket.
    hops = max(0, int(app.config.get("TRUSTED_PROXY_HOPS") or 0))
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=1, x_host=1)

    _ensure_directories(app.config)

    db.init_app(app)
    init_redis(app)

    from .routes import register_blueprints

    register_blueprints(app)
    register_error_handlers(app)
    register_security_headers(app)

    @app.before_request
    def require_production_operator_session():
        """Protect operational API/admin blueprints beyond the Studio blueprint boundary."""
        if not _is_production(app.config):
            return None
        path = request.path
        is_api = path == "/api" or path.startswith("/api/")
        is_admin = path == "/admin" or path.startswith("/admin/")
        if not (is_api or is_admin) or path == "/api/health":
            return None
        if session.get("studio_authenticated"):
            return None
        if is_api:
            return jsonify({
                "ok": False,
                "error": "pin_required",
                "message": "PIN required",
            }), 401
        return redirect(url_for("studio.login", next=path))

    with app.app_context():
        db.create_all()

    return app


def _ensure_directories(config) -> None:
    keys = (
        "OUTPUT_DIR",
        "PRIVATE_DATA_DIR",
        "LORA_DIR",
        "REFERENCE_DIR",
        "DATASET_DIR",
        "GENERATED_DIR",
        "STUDIO_DIR",
        "STUDIO_JOB_DIR",
    )
    for key in keys:
        path = config.get(key)
        if path:
            os.makedirs(path, exist_ok=True)


def register_error_handlers(app: Flask) -> None:
    from werkzeug.exceptions import HTTPException

    @app.errorhandler(HTTPException)
    def http_error(error: HTTPException):
        """Preserve the original status code (404, 405, 413 ...) as JSON."""
        return (
            jsonify(
                {
                    "error": error.name.lower().replace(" ", "_"),
                    "status": error.code,
                    "message": error.description,
                }
            ),
            error.code,
        )

    @app.errorhandler(Exception)
    def unhandled(error):  # pragma: no cover - defensive
        db.session.rollback()
        error_id = uuid.uuid4().hex[:12]
        app.logger.exception("Unhandled error [%s]: %s", error_id, error)
        payload = {
            "error": "internal_server_error",
            "error_id": error_id,
            "message": "The request could not be completed.",
        }
        return jsonify(payload), 500


def register_security_headers(app: Flask) -> None:
    """Attach defensive response headers to every response."""

    @app.after_request
    def apply_security_headers(response):
        if not app.config.get("SECURITY_HEADERS_ENABLED", True):
            return response
        headers = {
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
            "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
            "Cross-Origin-Opener-Policy": "same-origin",
            "Content-Security-Policy": app.config.get(
                "CONTENT_SECURITY_POLICY",
                "default-src 'self'; img-src 'self' data: blob:; "
                "style-src 'self' 'unsafe-inline'; script-src 'self'; "
                "connect-src 'self'; font-src 'self' data:; object-src 'none'; "
                "frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
            ),
        }
        for name, value in headers.items():
            response.headers.setdefault(name, value)
        if request.is_secure or app.config.get("SESSION_COOKIE_SECURE"):
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        return response
