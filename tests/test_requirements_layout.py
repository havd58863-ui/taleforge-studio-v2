"""The requirement layers must stay installable and honest.

The production core has to install on every supported interpreter (3.11 in the
image, 3.13 in CI and Kaggle). Anything without a wheel for all of them belongs
in the optional layer, and the lock files must pin what the layers declare.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REQUIRED_LAYERS = (
    "requirements-lite.txt",
    "requirements-optional.txt",
    "requirements-orchestration.txt",
    "requirements.txt",
    "requirements-full.txt",
    "requirements-dev.txt",
)


def _lines(name: str) -> list[str]:
    text = (ROOT / name).read_text(encoding="utf-8")
    return [line.split("#", 1)[0].strip() for line in text.splitlines()]


def _includes(name: str) -> set[str]:
    return {line[2:].strip() for line in _lines(name) if line.startswith("-r ")}


def _pins(name: str) -> dict[str, str]:
    pins: dict[str, str] = {}
    for line in _lines(name):
        if not line or line.startswith("-"):
            continue
        match = re.match(r"^([A-Za-z0-9_.\-]+)==([^\s;]+)", line)
        if match:
            pins[match.group(1).lower()] = match.group(2)
    return pins


def test_every_layer_file_exists():
    for name in REQUIRED_LAYERS:
        assert (ROOT / name).is_file(), name


def test_includes_resolve_to_real_files():
    for name in REQUIRED_LAYERS:
        for target in _includes(name):
            assert (ROOT / target).is_file(), f"{name} includes missing {target}"


def test_production_core_excludes_optional_extras():
    assert _includes("requirements.txt") == {"requirements-lite.txt", "requirements-orchestration.txt"}


def test_full_layer_combines_core_and_extras():
    assert _includes("requirements-full.txt") == {"requirements.txt", "requirements-optional.txt"}


def test_optional_extras_stay_out_of_ci_and_kaggle_layers():
    for name in ("requirements-lite.txt", "requirements-dev.txt"):
        assert "requirements-optional.txt" not in _includes(name)


def test_faiss_pin_has_a_cp313_wheel():
    """1.8.0 stopped at cp312; anything older breaks `pip install` on 3.13."""
    pins = _pins("requirements-optional.txt")
    assert pins.get("faiss-cpu") == "1.9.0.post1"


def test_no_package_is_pinned_to_two_versions():
    seen: dict[str, tuple[str, str]] = {}
    for name in REQUIRED_LAYERS:
        for package, version in _pins(name).items():
            previous = seen.get(package)
            assert previous is None or previous[1] == version, (
                f"{package}=={version} in {name} conflicts with {previous[1]} in {previous[0]}"
            )
            seen[package] = (name, version)


@pytest.mark.parametrize("lock", ["requirements.lock.txt", "requirements-dev.lock.txt"])
def test_lock_files_pin_every_package_with_hashes(lock):
    lines = (ROOT / lock).read_text(encoding="utf-8").splitlines()
    packages = [line for line in lines if re.match(r"^[A-Za-z0-9_.\-]+==", line)]
    hashes = [line for line in lines if "--hash=sha256:" in line]
    assert packages, f"{lock} declares no packages"
    assert len(hashes) >= len(packages), f"{lock} has {len(packages)} pins but {len(hashes)} hashes"


@pytest.mark.parametrize("lock,source", [
    ("requirements.lock.txt", "requirements.txt"),
    ("requirements-dev.lock.txt", "requirements-dev.txt"),
])
def test_lock_matches_the_declared_pins(lock, source):
    locked = _pins(lock)
    for package, version in _pins(source).items():
        assert locked.get(package) == version, f"{lock} does not pin {package}=={version}"
