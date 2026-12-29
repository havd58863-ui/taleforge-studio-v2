"""Hugging Face repository defaults must resolve to the authenticated owner."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class _FakeHfApi:
    def __init__(self, token: str):
        assert token == "test-token"

    def whoami(self):
        return {"name": "verified-owner"}


def test_writer_data_cli_resolves_auto_repo_to_authenticated_owner():
    module = _load_module("writer_data_hf", ROOT / "scripts" / "writer_data_hf.py")

    assert module._resolve_repo_id(_FakeHfApi("test-token"), "auto") == (
        "verified-owner/taleforge-writer-data"
    )
    assert module._resolve_repo_id(
        _FakeHfApi("test-token"), "another-owner/custom-dataset"
    ) == "another-owner/custom-dataset"


def test_writer_kernel_resolves_auto_feedback_repo_before_download(monkeypatch, tmp_path):
    module = _load_module(
        "train_writer_kernel",
        ROOT / "kaggle" / "jobs" / "train-writer" / "main.py",
    )
    remote = tmp_path / "writer_feedback.jsonl"
    remote.write_text('{"approved": true}\n', encoding="utf-8")
    requested = {}

    def fake_download(**kwargs):
        requested.update(kwargs)
        return str(remote)

    fake_hub = SimpleNamespace(
        HfApi=_FakeHfApi,
        hf_hub_download=fake_download,
    )
    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_hub)
    monkeypatch.setenv("HF_TOKEN", "test-token")
    monkeypatch.setenv("HF_WRITER_DATA_REPO", "auto")
    monkeypatch.setattr(module, "DATA", tmp_path / "local_feedback.jsonl")

    module.download_feedback()

    assert requested["repo_id"] == "verified-owner/taleforge-writer-data"
    assert module.DATA.read_text(encoding="utf-8") == remote.read_text(encoding="utf-8")
