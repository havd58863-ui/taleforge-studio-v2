"""Decide how much of an exception a client may see.

Internal details — absolute paths, SQL, provider responses, stack fragments —
must not cross the HTTP boundary in production. Development and tests keep the
detail because it is what makes a failure debuggable.
"""
from __future__ import annotations

import os
from typing import Mapping, Optional

from flask import current_app, has_app_context

_TRUTHY = {"1", "true", "yes", "on"}


def expose_error_details(config: Optional[Mapping] = None) -> bool:
    if config is None:
        config = current_app.config if has_app_context() else {}
    if config.get("TESTING") or config.get("DEBUG"):
        return True
    if str(config.get("EXPOSE_ERROR_DETAILS", "")).strip().lower() in _TRUTHY:
        return True
    return False


def public_error_message(
    error: BaseException,
    fallback: str = "The request could not be completed.",
    *,
    config: Optional[Mapping] = None,
) -> str:
    """Return the internal message only when details are explicitly allowed."""
    if expose_error_details(config) or str(os.getenv("EXPOSE_ERROR_DETAILS", "")).strip().lower() in _TRUTHY:
        return str(error) or fallback
    return fallback
