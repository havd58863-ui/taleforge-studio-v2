"""Decide how much of an exception a client may see.

Exception text is never returned to a client. It routinely carries absolute
paths, SQL, provider payloads and stack fragments, and an analyzer cannot tell
a harmless message from a leaky one. Every failure is logged with its traceback
under a correlation id, and the response carries only that id, a stable code and
a fixed sentence, so an operator can still join the two.
"""
from __future__ import annotations

import logging
import os
import uuid
from typing import Mapping, Optional

from flask import current_app, has_app_context

_TRUTHY = {"1", "true", "yes", "on"}
_PRODUCTION = {"production", "prod"}


def _config(config: Optional[Mapping] = None) -> Mapping:
    if config is not None:
        return config
    return current_app.config if has_app_context() else {}


def is_production(config: Optional[Mapping] = None) -> bool:
    settings = _config(config)
    env = str(settings.get("APP_ENV") or settings.get("ENV") or "").strip().lower()
    return env in _PRODUCTION


def expose_error_details(config: Optional[Mapping] = None) -> bool:
    """True only outside production, and only when a switch asks for detail."""
    settings = _config(config)
    if is_production(settings):
        return False
    if settings.get("TESTING") or settings.get("DEBUG"):
        return True
    if str(settings.get("EXPOSE_ERROR_DETAILS", "")).strip().lower() in _TRUTHY:
        return True
    return str(os.getenv("EXPOSE_ERROR_DETAILS", "")).strip().lower() in _TRUTHY


def public_error_message(
    error: BaseException,
    fallback: str = "The request could not be completed.",
    *,
    config: Optional[Mapping] = None,
) -> str:
    """Return a fixed sentence; the exception text stays in the log.

    ``error`` and ``config`` stay in the signature so handlers keep one call
    shape; neither may reintroduce the exception text into a response.
    """
    del error, config
    return fallback


def report_error(
    error: BaseException,
    code: str,
    *,
    config: Optional[Mapping] = None,
    fallback: str = "The request could not be completed.",
) -> dict:
    """Log the failure under a correlation id and build the client-facing body.

    The response carries the id and a safe message; the log carries the id and
    the exception, so an operator can join the two without the detail ever
    reaching the client.
    """
    error_id = uuid.uuid4().hex[:12]
    logger = current_app.logger if has_app_context() else logging.getLogger(__name__)
    logger.error("Request failed [%s] code=%s: %s", error_id, code, error, exc_info=error)
    return {
        "error": code,
        "error_id": error_id,
        "message": public_error_message(error, fallback, config=config),
    }
