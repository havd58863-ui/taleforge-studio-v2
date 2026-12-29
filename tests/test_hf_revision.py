from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from hf_revision import resolve_hf_revision


class _FakeHubApi:
    def repo_info(self, **kwargs):
        return SimpleNamespace(sha="a" * 40)


def test_strict_hf_revision_accepts_an_explicit_commit_sha(monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION", "true")
    monkeypatch.setenv("HF_REFERENCES_REVISION", "b" * 40)

    assert resolve_hf_revision(
        "HF_REFERENCES_REVISION",
        repo_id="owner/references",
        repo_type="dataset",
    ) == "b" * 40


def test_strict_hf_revision_resolves_latest_repo_state_to_immutable_sha(monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION", "true")
    monkeypatch.delenv("HF_REFERENCES_REVISION", raising=False)

    assert resolve_hf_revision(
        "HF_REFERENCES_REVISION",
        repo_id="owner/references",
        repo_type="dataset",
        api=_FakeHubApi(),
    ) == "a" * 40


def test_strict_hf_revision_rejects_mutable_branch_names(monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION", "true")
    monkeypatch.setenv("HF_REFERENCES_REVISION", "main")

    with pytest.raises(RuntimeError, match="40-character commit SHA"):
        resolve_hf_revision(
            "HF_REFERENCES_REVISION",
            repo_id="owner/references",
            repo_type="dataset",
            api=_FakeHubApi(),
        )


def test_non_strict_hf_revision_keeps_development_default(monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION", "false")
    monkeypatch.delenv("HF_REFERENCES_REVISION", raising=False)

    assert resolve_hf_revision(
        "HF_REFERENCES_REVISION",
        repo_id="owner/references",
        repo_type="dataset",
        default="main",
    ) == "main"


@pytest.mark.parametrize(
    "script",
    ["scripts/approve_reference_pack.py", "scripts/kaggle_runner.py"],
)
def test_every_huggingface_snapshot_download_is_revision_pinned(script):
    root = Path(__file__).resolve().parents[1]
    tree = ast.parse((root / script).read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "snapshot_download"
    ]

    assert calls, f"{script} must download a Hugging Face snapshot"
    assert all(
        any(keyword.arg == "revision" for keyword in call.keywords)
        for call in calls
    ), f"{script} contains an unpinned snapshot_download"
