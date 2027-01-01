"""Mobile-first studio dashboard, PIN gate and JSON API."""
from __future__ import annotations

import hmac
import json
import os
from urllib.parse import urljoin, urlsplit
from typing import Any, Dict

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.exceptions import HTTPException

from app.services import language_policy
from app.services.job_service import JobManager
from app.services.login_throttle import LoginThrottle, ThrottleUnavailable, build_login_throttle
from app.services.studio_service import StudioError, StudioService

studio_bp = Blueprint("studio", __name__)

PUBLIC_ENDPOINTS = {"studio.login", "studio.logout", "static", "api.health"}

def _login_throttle() -> LoginThrottle:
    """One throttle per app; it shares its counter through Redis when available."""
    throttle = current_app.extensions.get("taleforge_login_throttle")
    if throttle is None:
        from app.extensions import get_redis

        throttle = build_login_throttle(
            get_redis(),
            max_attempts=int(os.getenv("STUDIO_LOGIN_MAX_ATTEMPTS", "5")),
            window_seconds=float(os.getenv("STUDIO_LOGIN_WINDOW_SECONDS", "300")),
            logger=current_app.logger,
            require_shared=str(os.getenv("TALEFORGE_REQUIRE_REDIS", "")).strip().lower()
            in {"1", "true", "yes", "on"},
            prefix=os.getenv("STUDIO_LOGIN_THROTTLE_PREFIX", "taleforge:login:"),
        )
        current_app.extensions["taleforge_login_throttle"] = throttle
    return throttle


def _service() -> StudioService:
    return StudioService()


def _jobs() -> JobManager:
    manager = current_app.extensions.get("taleforge_jobs")
    if manager is None:
        manager = JobManager(current_app._get_current_object())
        current_app.extensions["taleforge_jobs"] = manager
    return manager


def _payload() -> Dict[str, Any]:
    if request.is_json:
        return request.get_json(silent=True) or {}
    return request.form.to_dict(flat=True)


def _is_api() -> bool:
    return request.path.startswith("/api/") or request.path.startswith("/studio/api/")


def _error(exc: StudioError):
    if _is_api() or request.is_json or request.path.startswith("/studio/download"):
        return jsonify({"ok": False, "error": exc.code, "message": str(exc)}), exc.status
    flash(str(exc), "error")
    return redirect(url_for("studio.dashboard"))


@studio_bp.before_request
def require_pin():
    pin = str(current_app.config.get("TALEFORGE_ACCESS_PIN", "") or "")
    if not pin or request.endpoint in PUBLIC_ENDPOINTS:
        return None
    if session.get("studio_authenticated"):
        return None
    if _is_api() or request.is_json or request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": "pin_required", "message": "PIN required"}), 401
    return redirect(url_for("studio.login", next=request.path))


def _same_site_target(value: str) -> str:
    """Return a normalized same-site path, or "" for anything that leaves the site."""
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return ""
    parts = urlsplit(value)
    if parts.scheme or parts.netloc:
        return ""
    target = urljoin("/", parts.path)
    return f"{target}?{parts.query}" if parts.query else target


@studio_bp.route("/studio/login", methods=["GET", "POST"])
def login():
    pin = str(current_app.config.get("TALEFORGE_ACCESS_PIN", "") or "").strip()
    next_url = _same_site_target(request.values.get("next", "")) or url_for("studio.dashboard")
    if not pin:
        return redirect(next_url)
    client_key = request.remote_addr or "unknown"
    if request.method == "POST":
        try:
            allowed, waiting = _login_throttle().attempt(client_key)
        except ThrottleUnavailable:
            current_app.logger.error("Studio PIN throttle is unavailable; refusing the attempt")
            response = make_response(
                render_template(
                    "studio_login.html",
                    next_url=next_url,
                    pin_enabled=True,
                    retry_after=30,
                ),
                503,
            )
            response.headers["Retry-After"] = "30"
            return response
        if not allowed:
            current_app.logger.warning("Studio PIN throttled from %s", client_key)
            response = make_response(
                render_template(
                    "studio_login.html",
                    next_url=next_url,
                    pin_enabled=True,
                    retry_after=int(waiting) + 1,
                ),
                429,
            )
            response.headers["Retry-After"] = str(int(waiting) + 1)
            return response
        supplied = str(request.form.get("pin", "")).strip()
        if hmac.compare_digest(supplied, pin):
            # Clear the pre-authentication session so a planted session id
            # cannot survive into the authenticated state.
            session.clear()
            session["studio_authenticated"] = True
            session.permanent = True
            _login_throttle().reset(client_key)
            current_app.logger.info("Studio PIN accepted from %s", client_key)
            return redirect(next_url)
        current_app.logger.warning("Studio PIN rejected from %s", client_key)
        flash("رمز PIN غير صحيح / Invalid PIN", "error")
    return render_template("studio_login.html", next_url=next_url, pin_enabled=bool(pin))


@studio_bp.route("/studio/logout", methods=["GET", "POST"])
def logout():
    session.clear()
    return redirect(url_for("studio.login"))


@studio_bp.route("/dashboard")
@studio_bp.route("/studio")
def dashboard():
    service = _service()
    base_languages = sorted(language_policy.enabled_languages())
    language_options = [
        {"code": code, "label": f"{code.upper()} · {language_policy.language_name(code)}"}
        for code in base_languages
    ]
    if "de" in base_languages and "en" in base_languages:
        language_options.append({"code": "de-en", "label": "DE-EN · Deutsch–English bilingual"})
    if "es" in base_languages and "en" in base_languages:
        language_options.append({"code": "es-en", "label": "ES-EN · Español–English bilingual"})
    return render_template(
        "studio_dashboard.html",
        projects=service.list_projects(),
        languages=base_languages,
        language_options=language_options,
        pin_enabled=bool(current_app.config.get("TALEFORGE_ACCESS_PIN")),
        app_name=current_app.config.get("APP_NAME", "TaleForge Studio"),
    )


@studio_bp.route("/studio/projects", methods=["POST"])
def create_project_form():
    try:
        project = _service().create_project(_payload())
    except StudioError as exc:
        return _error(exc)
    if request.is_json:
        return jsonify({"ok": True, "project": project}), 201
    flash("تم إنشاء المشروع / Project created", "success")
    return redirect(url_for("studio.project", project_id=project["id"]))


@studio_bp.route("/studio/projects/<project_id>")
@studio_bp.route("/studio/projects/<project_id>/pages")
@studio_bp.route("/studio/projects/<project_id>/gallery")
@studio_bp.route("/studio/projects/<project_id>/downloads")
def project(project_id: str):
    service = _service()
    try:
        data = service.get_project(project_id)
        book = service.read_book(project_id)
        gallery = service.gallery(project_id)
        downloads = service.downloads(project_id)
    except StudioError as exc:
        abort(exc.status)
    return render_template(
        "studio_project.html",
        project=data,
        book=book,
        pages=book.get("pages", []),
        gallery=gallery,
        downloads=downloads,
        jobs=_jobs().list(project_id),
        pin_enabled=bool(current_app.config.get("TALEFORGE_ACCESS_PIN")),
        app_name=current_app.config.get("APP_NAME", "TaleForge Studio"),
    )


# ------------------------------------------------------------------ JSON API
@studio_bp.route("/studio/api/projects", methods=["POST"])
@studio_bp.route("/api/studio/projects", methods=["POST"])
def api_create_project():
    try:
        project = _service().create_project(_payload())
    except StudioError as exc:
        return _error(exc)
    return jsonify({"ok": True, "project": project}), 201


@studio_bp.route("/studio/api/projects/<project_id>", methods=["GET"])
@studio_bp.route("/api/studio/projects/<project_id>", methods=["GET"])
def api_project(project_id: str):
    try:
        return jsonify({"ok": True, "project": _service().get_project(project_id)})
    except StudioError as exc:
        return _error(exc)


@studio_bp.route("/studio/api/projects/<project_id>/manuscript", methods=["POST"])
@studio_bp.route("/api/studio/projects/<project_id>/manuscript", methods=["POST"])
def api_manuscript(project_id: str):
    text = str(request.form.get("paste") or request.form.get("manuscript") or "")
    filename = ""
    upload = request.files.get("file")
    if upload and upload.filename:
        filename = upload.filename
        raw = upload.read()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("utf-8", errors="replace")
    if request.is_json:
        payload = request.get_json(silent=True) or {}
        text = json.dumps(payload, ensure_ascii=False)
    try:
        book = _service().save_manuscript(project_id, raw_text=text, filename=filename)
    except StudioError as exc:
        return _error(exc)
    return jsonify({"ok": True, "book": book, "pages": len(book.get("pages", []))})


@studio_bp.route("/studio/api/projects/<project_id>/ingest", methods=["POST"])
@studio_bp.route("/api/studio/projects/<project_id>/ingest", methods=["POST"])
def api_ingest(project_id: str):
    payload = _payload()
    text = str(payload.get("story_text") or payload.get("paste") or payload.get("text") or "")
    filename = str(payload.get("filename", "") or "")
    raw = None
    upload = request.files.get("file") or request.files.get("story")
    if upload and upload.filename:
        filename = upload.filename
        raw = upload.read()
    character_images = []
    for item in request.files.getlist("character_images") + request.files.getlist("character_image"):
        if item and item.filename:
            character_images.append((item.filename, item.read()))
    raw_names = payload.get("character_names") or payload.get("character_names_json") or ""
    if isinstance(raw_names, str):
        raw_names = raw_names.strip()
        if raw_names.startswith("["):
            try:
                raw_names = json.loads(raw_names)
            except ValueError:
                raw_names = [part.strip() for part in raw_names.split(",") if part.strip()]
        else:
            raw_names = [part.strip() for part in raw_names.split(",") if part.strip()]
    character_names = [str(name).strip() for name in raw_names] if isinstance(raw_names, list) else []
    try:
        result = _service().ingest_story(
            project_id,
            raw_text=text,
            filename=filename,
            raw_bytes=raw,
            characters=payload.get("characters") or payload.get("characters_json"),
            title=str(payload.get("title", "") or ""),
            language=str(payload.get("language", "") or ""),
            language_secondary=str(payload.get("language_secondary", "") or ""),
            secondary_text=str(payload.get("secondary_text", "") or ""),
            character_images=character_images,
            character_names=character_names,
        )
    except StudioError as exc:
        return _error(exc)
    return jsonify({"ok": True, **result, "pages": len(result["book"].get("pages", []))})


@studio_bp.route("/studio/api/projects/<project_id>/market", methods=["POST"])
@studio_bp.route("/api/studio/projects/<project_id>/market", methods=["POST"])
def api_market(project_id: str):
    try:
        market = _service().run_market_research(project_id)
    except StudioError as exc:
        return _error(exc)
    return jsonify({"ok": True, "market_brief": market})


@studio_bp.route("/studio/api/projects/<project_id>/pages", methods=["POST"])
@studio_bp.route("/api/studio/projects/<project_id>/pages", methods=["POST"])
def api_pages(project_id: str):
    try:
        book = _service().update_pages(project_id, _payload())
    except StudioError as exc:
        return _error(exc)
    return jsonify({"ok": True, "book": book, "pages": len(book.get("pages", []))})


@studio_bp.route("/studio/api/projects/<project_id>/approve", methods=["POST"])
@studio_bp.route("/api/studio/projects/<project_id>/approve", methods=["POST"])
def api_approve(project_id: str):
    try:
        result = _service().approve_manuscript(project_id)
    except StudioError as exc:
        return _error(exc)
    return jsonify({"ok": True, **result})


@studio_bp.route("/studio/api/projects/<project_id>/upload", methods=["POST"])
@studio_bp.route("/api/studio/projects/<project_id>/upload", methods=["POST"])
def api_upload(project_id: str):
    kind = str(request.form.get("kind", "reference")).lower()
    files = request.files.getlist("files") or request.files.getlist("file")
    if not files:
        return _error(StudioError("files_required", "no image was uploaded"))
    try:
        service = _service()
        if kind == "reference" and len(files) == 1:
            result = service.save_reference(project_id, files[0])
        else:
            result = service.save_images(project_id, files, kind=kind)
    except StudioError as exc:
        return _error(exc)
    return jsonify({"ok": True, **result})


@studio_bp.route("/studio/api/projects/<project_id>/gallery", methods=["GET"])
@studio_bp.route("/api/studio/projects/<project_id>/gallery", methods=["GET"])
def api_gallery(project_id: str):
    try:
        return jsonify({"ok": True, **_service().gallery(project_id)})
    except StudioError as exc:
        return _error(exc)


@studio_bp.route("/studio/api/projects/<project_id>/downloads", methods=["GET"])
@studio_bp.route("/api/studio/projects/<project_id>/downloads", methods=["GET"])
def api_downloads(project_id: str):
    try:
        return jsonify({"ok": True, **_service().downloads(project_id)})
    except StudioError as exc:
        return _error(exc)


@studio_bp.route("/studio/projects/<project_id>/art/<path:filename>", methods=["GET"])
def art_file(project_id: str, filename: str):
    try:
        project_dir = _service()._project_dir(project_id)
        target = (project_dir / "art" / filename).resolve()
        if not target.is_relative_to((project_dir / "art").resolve()) or not target.is_file():
            raise StudioError("artifact_not_found", "image not found", 404)
    except StudioError as exc:
        return _error(exc)
    return send_file(target)


@studio_bp.route("/studio/projects/<project_id>/reference", methods=["GET"])
def reference_file(project_id: str):
    try:
        project_dir = _service()._project_dir(project_id)
        target = (project_dir / "reference_sheet.png").resolve()
        if not target.is_relative_to(project_dir.resolve()) or not target.is_file():
            raise StudioError("artifact_not_found", "reference sheet not found", 404)
    except StudioError as exc:
        return _error(exc)
    return send_file(target)


@studio_bp.route("/studio/download/<project_id>/<path:relative>", methods=["GET"])
def download(project_id: str, relative: str):
    try:
        target = _service().artifact(project_id, relative)
    except StudioError as exc:
        return _error(exc)
    return send_file(target, as_attachment=True, download_name=target.name)


@studio_bp.route("/studio/api/projects/<project_id>/jobs", methods=["GET", "POST"])
@studio_bp.route("/api/studio/projects/<project_id>/jobs", methods=["GET", "POST"])
def project_jobs(project_id: str):
    try:
        _service().get_project(project_id)
    except StudioError as exc:
        return _error(exc)
    if request.method == "GET":
        return jsonify({"ok": True, "items": _jobs().list(project_id)})
    payload = _payload()
    action = str(payload.get("action", "")).strip()
    if action not in {"market", "ingest", "write", "art", "produce", "full_auto", "noop"}:
        return _error(StudioError(
            "invalid_action",
            "action must be market, ingest, write, art, produce, full_auto or noop",
        ))
    params = payload.get("params") if isinstance(payload.get("params"), dict) else payload
    job = _jobs().submit(action, project_id, params=params)
    return jsonify({"ok": True, "job": job}), 202


@studio_bp.route("/studio/api/jobs", methods=["GET", "POST"])
@studio_bp.route("/api/studio/jobs", methods=["GET", "POST"])
def api_jobs():
    if request.method == "GET":
        return jsonify({"ok": True, "items": _jobs().list(request.args.get("project_id"))})
    payload = _payload()
    project_id = str(payload.get("project_id", "")).strip()
    action = str(payload.get("action", "")).strip()
    try:
        _service().get_project(project_id)
    except StudioError as exc:
        return _error(exc)
    if action not in {"market", "ingest", "write", "art", "produce", "full_auto", "noop"}:
        return _error(StudioError(
            "invalid_action",
            "action must be market, ingest, write, art, produce, full_auto or noop",
        ))
    params = payload.get("params") if isinstance(payload.get("params"), dict) else payload
    job = _jobs().submit(action, project_id, params=params)
    return jsonify({"ok": True, "job": job}), 202


@studio_bp.route("/studio/api/jobs/<job_id>", methods=["GET"])
@studio_bp.route("/api/studio/jobs/<job_id>", methods=["GET"])
def api_job(job_id: str):
    job = _jobs().get(job_id)
    if job is None:
        return jsonify({"ok": False, "error": "job_not_found"}), 404
    return jsonify({"ok": True, "job": job})


@studio_bp.route("/studio/api/projects/<project_id>/regenerate", methods=["POST"])
@studio_bp.route("/api/studio/projects/<project_id>/regenerate", methods=["POST"])
def api_regenerate(project_id: str):
    payload = _payload()
    try:
        page = int(payload.get("page", 0))
        book = _service().read_book(project_id)
    except (ValueError, StudioError) as exc:
        return _error(exc if isinstance(exc, StudioError) else StudioError("invalid_page", "invalid page"))
    if page < 1 or page > len(book.get("pages", [])):
        return _error(StudioError("invalid_page", "page is outside the manuscript"))
    target = page
    page_data = book["pages"][page - 1]
    if page_data.get("spread") == "right" and page > 1:
        target = page - 1
    params = {
        "demo": str(payload.get("demo", "")).lower() in {"1", "true", "yes", "on"},
        "only_pages": [target],
        "action": "art",
    }
    job = _jobs().submit("art", project_id, params=params)
    return jsonify({"ok": True, "job": job, "page": page}), 202


@studio_bp.errorhandler(HTTPException)
def http_error(error: HTTPException):
    if _is_api():
        return jsonify({"ok": False, "error": "http_error", "status": error.code, "message": error.description}), error.code
    return error


# Friendly form aliases: the browser uses the JSON API, but plain HTML forms and
# integrations can post to the project workspace URLs directly.
@studio_bp.route("/studio/projects/<project_id>/manuscript", methods=["POST"])
def project_manuscript_form(project_id: str):
    return api_manuscript(project_id)


@studio_bp.route("/studio/projects/<project_id>/ingest", methods=["POST"])
def project_ingest_form(project_id: str):
    return api_ingest(project_id)


@studio_bp.route("/studio/projects/<project_id>/market", methods=["POST"])
def project_market_form(project_id: str):
    return api_market(project_id)


@studio_bp.route("/studio/projects/<project_id>/pages", methods=["POST"])
def project_pages_form(project_id: str):
    return api_pages(project_id)


@studio_bp.route("/studio/projects/<project_id>/approve", methods=["POST"])
def project_approve_form(project_id: str):
    return api_approve(project_id)


@studio_bp.route("/studio/projects/<project_id>/upload", methods=["POST"])
def project_upload_form(project_id: str):
    return api_upload(project_id)


@studio_bp.route("/studio/projects/<project_id>/regenerate", methods=["POST"])
def project_regenerate_form(project_id: str):
    return api_regenerate(project_id)


@studio_bp.route("/studio/projects/<project_id>/jobs", methods=["GET", "POST"])
def project_jobs_form(project_id: str):
    return project_jobs(project_id)
