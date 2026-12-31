"""Check that the hashed lock files still satisfy the requirement files.

The lock files in ``requirements/locks`` are what CI installs, so a version
bump in ``requirements-*.txt`` that was not followed by
``pip-compile --generate-hashes`` would silently keep installing the old
release. This check is hermetic: it compares the declared requirements with
the pinned versions already in the lock and never touches the network.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Dict, Iterator, List, Tuple

from packaging.requirements import InvalidRequirement, Requirement
from packaging.version import InvalidVersion, Version

ROOT = Path(__file__).resolve().parents[1]
LOCK_PAIRS = (
    ("requirements-lite.txt", "requirements/locks/lite.txt"),
    ("requirements-dev.txt", "requirements/locks/dev.txt"),
)
_PIN = re.compile(r"^(?P<name>[A-Za-z0-9_.\-]+)(?:\[[^\]]*\])?==(?P<version>[^\s\\;]+)")


def declared_requirements(path: Path) -> Iterator[Requirement]:
    """Yield the top-level requirements, ignoring includes, comments and blanks."""
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        try:
            yield Requirement(line)
        except InvalidRequirement as exc:  # pragma: no cover - defensive
            raise SystemExit(f"{path}: cannot parse requirement {line!r}: {exc}") from exc


def locked_versions(path: Path) -> Dict[str, str]:
    versions: Dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        match = _PIN.match(raw.strip())
        if match:
            versions[match.group("name").lower().replace("_", "-")] = match.group("version")
    return versions


def drift(requirement_file: Path, lock_file: Path) -> List[str]:
    """Return one message per declared requirement the lock no longer satisfies."""
    problems: List[str] = []
    locked = locked_versions(lock_file)
    for requirement in declared_requirements(requirement_file):
        name = requirement.name.lower().replace("_", "-")
        version = locked.get(name)
        if version is None:
            problems.append(f"{requirement.name}: missing from {lock_file.name}")
            continue
        try:
            parsed = Version(version)
        except InvalidVersion:
            problems.append(f"{requirement.name}: unparseable locked version {version!r}")
            continue
        if requirement.specifier and parsed not in requirement.specifier:
            problems.append(
                f"{requirement.name}: lock has {version}, which does not satisfy {requirement.specifier}"
            )
    return problems


def check(root: Path = ROOT) -> List[Tuple[str, List[str]]]:
    results: List[Tuple[str, List[str]]] = []
    for requirement_name, lock_name in LOCK_PAIRS:
        requirement_file = root / requirement_name
        lock_file = root / lock_name
        if not lock_file.is_file():
            results.append((lock_name, [f"{lock_name} is missing; run pip-compile --generate-hashes"]))
            continue
        results.append((lock_name, drift(requirement_file, lock_file)))
    return results


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(ROOT))
    args = parser.parse_args(argv)
    failures = 0
    for lock_name, problems in check(Path(args.root)):
        if problems:
            failures += len(problems)
            print(f"FAIL {lock_name}")
            for problem in problems:
                print(f"  - {problem}")
        else:
            print(f"PASS {lock_name}")
    if failures:
        print("Lock files are stale: regenerate them with pip-compile --generate-hashes.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
