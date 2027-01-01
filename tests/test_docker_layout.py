"""The image must not reference files the repository does not ship.

A COPY of a missing path fails the build minutes in, after the base image and
the dependency layer have already been pulled.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def _copy_sources(dockerfile: Path) -> list[str]:
    sources: list[str] = []
    for line in dockerfile.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped.upper().startswith("COPY "):
            continue
        if "--from=" in stripped:
            continue
        parts = [part for part in stripped.split()[1:] if not part.startswith("--")]
        sources.extend(parts[:-1])
    return sources


def test_every_copied_path_exists():
    sources = _copy_sources(ROOT / "Dockerfile")

    assert sources, "the Dockerfile copies nothing"
    missing = [source for source in sources if not (ROOT / source).exists()]
    assert missing == []


def test_the_image_installs_a_layer_that_pulls_the_production_core():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    installed = re.search(r"pip install[^\n]*-r (\S+\.txt)", text)

    assert installed, "the Dockerfile installs no requirements layer"
    layer = ROOT / installed.group(1)
    assert layer.is_file()
    assert "-r requirements.txt" in layer.read_text(encoding="utf-8")


def test_compose_env_file_is_optional_for_a_fresh_clone():
    document = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))

    for name, service in document["services"].items():
        for entry in service.get("env_file", []):
            if isinstance(entry, dict) and entry.get("path") == ".env":
                assert entry.get("required") is False, f"{name} requires .env to exist"
