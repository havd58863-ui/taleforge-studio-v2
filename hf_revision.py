"""Resolve immutable Hugging Face revisions for reproducible production downloads."""
from __future__ import annotations

import os
import re
from typing import Any, Optional

_COMMIT_SHA = re.compile(r"^[0-9a-f]{40}$")
_TRUE_VALUES = {"1", "true", "yes", "on"}


def strict_mode() -> bool:
    """Return whether production requires immutable external model/data references."""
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
    """Return an immutable commit SHA in strict mode, or the dev default.

    Explicit revisions must be full 40-character SHAs. In strict production an
    unset variable is resolved once through the Hub API and the resulting SHA
    is then passed to every download from that repository.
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
        except Exception as exc:  # noqa: BLE001 - fail closed when resolution is unavailable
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
