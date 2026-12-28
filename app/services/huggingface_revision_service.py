"""Resolve mutable Hugging Face refs to immutable commit SHAs before downloads."""
from __future__ import annotations

import re
from typing import Any, Optional

_COMMIT_SHA = re.compile(r"^[0-9a-f]{40}$")


def resolve_hf_revision(
    repo_id: str,
    *,
    repo_type: str = "model",
    token: Optional[str] = None,
    api: Any = None,
) -> str:
    """Return the current immutable repository commit SHA or fail closed."""
    normalized = str(repo_id or "").strip()
    if not normalized:
        raise ValueError("Hugging Face repo_id is required to resolve a pinned revision")
    if api is None:
        try:
            from huggingface_hub import HfApi
        except ImportError as exc:
            raise RuntimeError("huggingface_hub is required to pin model/data revisions") from exc
        api = HfApi(token=token or None)

    info = api.repo_info(repo_id=normalized, repo_type=repo_type)
    revision = str(getattr(info, "sha", "") or "").strip().lower()
    if not _COMMIT_SHA.fullmatch(revision):
        raise RuntimeError(
            f"Hugging Face did not return an immutable commit SHA for {normalized}"
        )
    return revision
