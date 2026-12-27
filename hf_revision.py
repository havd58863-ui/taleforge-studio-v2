"""Resolve immutable Hugging Face revisions without importing the Flask app."""
from __future__ import annotations

import os
import re
from typing import Any, Optional

_COMMIT_SHA = re.compile(r"^[0-9a-f]{40}$")
_TRUE_VALUES = {"1", "true", "yes", "on"}


def strict_mode() -> bool:
    configured = os.getenv("STRICT_PRODUCTION")
    if configured is not None:
        return configured.strip().lower() in _TRUE_VALUES
    return os.getenv("APP_ENV", "development").strip().lower() in {"production", "prod"}


def resolve_hf_revision(
    environment_key: str,
    *,
    repo_id: Optional[str] = None,
    repo_type: str = "model",
    api: Any = None,
    default: str = "main",
) -> str:
    """Resolve a Hub reference to one immutable 40-character commit SHA.

    A configured revision must already be a commit SHA. In strict production,
    an unset revision is resolved once through the Hub API and returned as a
    commit SHA, which callers must reuse for every file fetched from that repo.
    Development may fall back to a branch for convenience.
    """
    revision = os.getenv(environment_key, "").strip().lower()
    if revision:
        if _COMMIT_SHA.fullmatch(revision):
            return revision
        raise RuntimeError(f"{environment_key} must be a 40-character commit SHA")

    if strict_mode():
        if not repo_id:
            raise RuntimeError(
                f"{environment_key} must be set to a 40-character commit SHA "
                "or a repo_id must be supplied for immutable revision resolution"
            )
        try:
            if api is None:
                from huggingface_hub import HfApi

                api = HfApi(token=os.getenv("HF_TOKEN") or None)
            info = api.repo_info(repo_id=repo_id, repo_type=repo_type)
            resolved = str(getattr(info, "sha", "") or "").strip().lower()
        except Exception as exc:
            raise RuntimeError(
                f"could not resolve an immutable Hugging Face commit for {repo_id}; "
                f"set {environment_key} explicitly"
            ) from exc
        if not _COMMIT_SHA.fullmatch(resolved):
            raise RuntimeError(
                f"Hugging Face did not return a valid commit SHA for {repo_id}; "
                f"set {environment_key} explicitly"
            )
        return resolved

    return default
