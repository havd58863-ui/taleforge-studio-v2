"""The completeness check derives its expectation from Git instead of a fixed tally."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "verify_upload.py"


def _tracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "-z"],
        capture_output=True, check=True,
    ).stdout.decode()
    return [name for name in out.split("\0") if name]


def _mirror_tree(destination: Path) -> list[str]:
    names = _tracked_files()
    for name in names:
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("", encoding="utf-8")
    subprocess.run(["git", "-C", str(destination), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(destination), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(destination), "-c", "user.name=t", "-c", "user.email=t@t",
         "commit", "-qm", "mirror"],
        check=True,
    )
    return names


@pytest.fixture()
def mirrored_repo(tmp_path: Path) -> tuple[Path, list[str]]:
    root = tmp_path / "mirror"
    root.mkdir()
    return root, _mirror_tree(root)


def _run(root: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--path", str(root)],
        capture_output=True, text=True, timeout=300,
    )


def test_complete_tree_reports_complete(mirrored_repo):
    root, _ = mirrored_repo
    result = _run(root)
    assert result.returncode == 0, result.stdout[-2000:]
    assert "verdict         : COMPLETE" in result.stdout
    assert "from git manifest" in result.stdout


def test_missing_tracked_file_is_named(mirrored_repo):
    root, names = mirrored_repo
    victim = next(name for name in names if name.startswith("app/"))
    (root / victim).unlink()

    result = _run(root)

    assert result.returncode == 1
    assert f"MISSING  {victim}" in result.stdout
    assert "tracked files missing" in result.stdout
