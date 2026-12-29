"""Archive safety tests for the Kaggle training kernels."""

from __future__ import annotations

import importlib.util
import stat
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_training_kernel(job: str):
    path = ROOT / "kaggle" / "jobs" / job / "main.py"
    spec = importlib.util.spec_from_file_location(f"{job.replace('-', '_')}_kernel", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("job", ["train-lora", "train-writer"])
def test_training_kernel_rejects_windows_style_traversal(tmp_path, job):
    module = _load_training_kernel(job)
    archive = tmp_path / f"{job}.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(r"..\..\escaped.txt", "outside")

    with pytest.raises(ValueError):
        module._safe_extract_zip(archive, tmp_path / f"{job}-extract")


@pytest.mark.parametrize("job", ["train-lora", "train-writer"])
def test_training_kernel_rejects_symlink_members(tmp_path, job):
    module = _load_training_kernel(job)
    archive = tmp_path / f"{job}-symlink.zip"
    info = zipfile.ZipInfo("escape")
    info.create_system = 3
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(info, "../../outside.txt")

    with pytest.raises(ValueError):
        module._safe_extract_zip(archive, tmp_path / f"{job}-symlink-extract")


@pytest.mark.parametrize("job", ["train-lora", "train-writer"])
def test_training_kernel_extracts_safe_archive_members(tmp_path, job):
    module = _load_training_kernel(job)
    archive = tmp_path / f"{job}-safe.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("scripts/train.py", "print('safe')")

    destination = tmp_path / f"{job}-safe-extract"
    module._safe_extract_zip(archive, destination)

    assert (destination / "scripts" / "train.py").read_text(encoding="utf-8") == "print('safe')"
