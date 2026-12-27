"""Resolve immutable Hugging Face model/dataset revisions for production loads."""
from __future__ import annotations

import os
import re

from app.config import strict_production_enabled

_COMMIT_SHA = re.compile(r"^[0-9a-f]{40}$")


def resolve_hf_revision(environment_key: str, *, default: str = "main") -> str:
    """Return a pinned Hub commit or a development default.

    Strict production must use a full immutable commit SHA. Development may
    fall back to a moving branch for convenience, but an explicitly supplied
    non-SHA revision is rejected so it cannot be mistaken for a pin.
    """
    revision = os.getenv(environment_key, "").strip().lower()
    if revision and _COMMIT_SHA.fullmatch(revision):
        return revision
    if strict_production_enabled():
        raise RuntimeError(
            f"{environment_key} must be set to a 40-character commit SHA "
            "for strict production Hugging Face downloads"
        )
    if revision:
        raise RuntimeError(
            f"{environment_key} must be a 40-character commit SHA, not a branch or tag"
        )
    return default
