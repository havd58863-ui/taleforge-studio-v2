"""The lock checker must follow ``-r`` includes, or a bump inside one hides.

CI installs the hashed locks, so a version bump that was not re-locked would
silently keep installing the old release. ``requirements-dev.txt`` only lists
``-r requirements-lite.txt`` and ``-r requirements-orchestration.txt``, which is
exactly where the orchestration pins live.
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

from check_locks import check  # noqa: E402


def _tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "requirements/locks").mkdir(parents=True)
    (root / "requirements-lite.txt").write_text("Flask==3.1.3\n", encoding="utf-8")
    (root / "requirements-orchestration.txt").write_text("prefect==3.9.9\n", encoding="utf-8")
    (root / "requirements-dev.txt").write_text(
        "-r requirements-lite.txt\n-r requirements-orchestration.txt\npytest==9.0.3\n",
        encoding="utf-8",
    )
    (root / "requirements/locks/lite.txt").write_text("Flask==3.1.3 \\\n", encoding="utf-8")
    (root / "requirements/locks/dev.txt").write_text(
        "Flask==3.1.3 \\\nprefect==3.9.9 \\\npytest==9.0.3 \\\n", encoding="utf-8"
    )
    return root


def _problems(root: Path) -> dict[str, list[str]]:
    return {name: found for name, found in check(root)}


def test_a_consistent_tree_passes(tmp_path):
    assert _problems(_tree(tmp_path)) == {"requirements/locks/lite.txt": [], "requirements/locks/dev.txt": []}


def test_a_bump_in_an_included_file_is_detected(tmp_path):
    root = _tree(tmp_path)
    (root / "requirements-orchestration.txt").write_text("prefect==3.10.0\n", encoding="utf-8")

    dev = _problems(root)["requirements/locks/dev.txt"]

    assert dev, "the bump inside an included file must be reported"
    assert "prefect" in " ".join(dev)


def test_a_bump_in_a_directly_listed_file_is_detected(tmp_path):
    root = _tree(tmp_path)
    (root / "requirements-dev.txt").write_text(
        "-r requirements-lite.txt\n-r requirements-orchestration.txt\npytest==9.1.0\n",
        encoding="utf-8",
    )

    dev = _problems(root)["requirements/locks/dev.txt"]

    assert any("pytest" in problem for problem in dev)


def test_a_missing_include_is_reported(tmp_path):
    root = _tree(tmp_path)
    (root / "requirements-dev.txt").write_text("-r requirements-nowhere.txt\n", encoding="utf-8")

    dev = _problems(root)["requirements/locks/dev.txt"]

    assert any("requirements-nowhere.txt" in problem for problem in dev)


def test_an_include_cycle_terminates(tmp_path):
    root = _tree(tmp_path)
    (root / "requirements-a.txt").write_text("-r requirements-b.txt\n", encoding="utf-8")
    (root / "requirements-b.txt").write_text("-r requirements-a.txt\n", encoding="utf-8")
    (root / "requirements-dev.txt").write_text(
        "-r requirements-lite.txt\n-r requirements-orchestration.txt\n-r requirements-a.txt\n",
        encoding="utf-8",
    )

    assert _problems(root)["requirements/locks/dev.txt"] == []
