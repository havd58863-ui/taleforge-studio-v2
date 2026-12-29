"""Tests for the human-approved reference-pack workflow."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_reference_approval_module():
    spec = importlib.util.spec_from_file_location(
        "approve_reference_pack", ROOT / "scripts" / "approve_reference_pack.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_main_prints_the_fingerprint_returned_by_private_upload(monkeypatch, capsys):
    module = _load_reference_approval_module()
    fingerprint = "a" * 64
    url = "https://huggingface.co/datasets/owner/references/tree/main/approved"

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "approve_reference_pack.py",
            "--source-path",
            "probes/example",
            "--reviewer",
            "owner",
            "--confirm-references",
            "--confirm-scenes",
        ],
    )
    monkeypatch.setattr(module, "_approve_and_upload", lambda _args: (url, fingerprint))

    assert module.main() == 0
    output = capsys.readouterr().out
    assert url in output
    assert f"Human-approved reference fingerprint: {fingerprint}" in output
