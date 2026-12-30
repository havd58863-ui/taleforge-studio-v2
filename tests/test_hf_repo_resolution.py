"""Hugging Face repository defaults must resolve to the authenticated owner."""

from __future__ import annotations

import importlib.util
import json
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



def test_reference_download_latest_resolves_auto_environment_repo(monkeypatch, tmp_path):
    module = _load_module("references_hf_latest", ROOT / "scripts" / "references_hf.py")
    requested = {}
    manifest = tmp_path / "reference_manifest.json"
    manifest.write_text(
        json.dumps({"approved": True, "characters": [{"slug": "luna"}]}),
        encoding="utf-8",
    )
    character_image = tmp_path / "front.png"
    character_image.write_bytes(b"reference-view")

    class _Api(_FakeHfApi):
        def list_repo_files(self, **kwargs):
            requested.update(kwargs)
            return [
                "approved/reference_manifest.json",
                "approved/luna/front.png",
            ]

    def fake_download(**kwargs):
        requested["download_repo"] = kwargs["repo_id"]
        requested["download_file"] = kwargs["filename"]
        return str(manifest if kwargs["filename"].endswith("reference_manifest.json") else character_image)

    monkeypatch.setenv("HF_TOKEN", "test-token")
    monkeypatch.setenv("HF_REFERENCES_REPO", "auto")
    monkeypatch.setattr(module, "_api", lambda _token: _Api("test-token"))
    monkeypatch.setattr(module, "_resolve_hf_revision", lambda *args, **kwargs: "resolved-revision")
    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(hf_hub_download=fake_download))

    out = tmp_path / "references"
    args = SimpleNamespace(repo="auto", out=str(out), characters="", require_approved=True)
    assert module.download_latest(args) == 0

    assert requested["repo_id"] == "verified-owner/taleforge-references"
    assert requested["download_repo"] == "verified-owner/taleforge-references"
    assert (out / "reference_manifest.json").is_file()
    assert (out / "luna" / "front.png").read_bytes() == b"reference-view"


def test_style_download_resolves_auto_environment_repo(monkeypatch, tmp_path):
    module = _load_module("references_hf_style", ROOT / "scripts" / "references_hf.py")
    requested = {}
    report_name = "runs/20261230T120000Z/release_report.json"
    scene_name = "runs/20261230T120000Z/scene_prompts.json"
    art_name = "runs/20261230T120000Z/art/page_001.png"
    report = tmp_path / "release_report.json"
    report.write_text(json.dumps({"publication_ready": True}), encoding="utf-8")
    scene = tmp_path / "scene_prompts.json"
    scene.write_text("{}", encoding="utf-8")
    art = tmp_path / "page_001.png"
    art.write_bytes(b"approved-art")
    local_files = {
        report_name: report,
        scene_name: scene,
        art_name: art,
    }

    class _Api(_FakeHfApi):
        def list_repo_files(self, **kwargs):
            requested.update(kwargs)
            return [report_name, scene_name, art_name]

    def fake_download(**kwargs):
        requested["download_repo"] = kwargs["repo_id"]
        return str(local_files[kwargs["filename"]])

    monkeypatch.setenv("HF_TOKEN", "test-token")
    monkeypatch.setenv("HF_REPO_ID", "auto")
    monkeypatch.setattr(module, "_api", lambda _token: _Api("test-token"))
    monkeypatch.setattr(module, "_resolve_hf_revision", lambda *args, **kwargs: "resolved-revision")
    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(hf_hub_download=fake_download))

    out = tmp_path / "style"
    args = SimpleNamespace(repo="auto", out=str(out))
    assert module.download_style(args) == 0

    assert requested["repo_id"] == "verified-owner/taleforge-outputs"
    assert requested["download_repo"] == "verified-owner/taleforge-outputs"
    assert (out / "scene_prompts.json").is_file()
    assert (out / "art" / "page_001.png").read_bytes() == b"approved-art"
