#!/usr/bin/env python3
"""Fail when a dependency advisory is unlisted, expired or no longer applies.

``pip-audit`` reports every advisory it knows about, including ones with no
fixed release, so a green build is impossible without a decision record. This
gate reads a pip-audit JSON report and compares it with
``security/dependency-allowlist.json``:

* an advisory nobody listed blocks;
* a listed advisory past its expiry blocks;
* a listed advisory that no longer appears is reported, and blocks with
  ``--strict-allowlist``, so an entry cannot outlive the problem it described.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence


def _key(package: str, advisory: str) -> str:
    return f"{package.lower()}|{advisory.upper()}"


def read_report(path: Path) -> Dict[str, Dict[str, Any]]:
    """Flatten a pip-audit JSON report into ``package|advisory`` records."""
    with path.open("r", encoding="utf-8") as handle:
        document = json.load(handle)
    found: Dict[str, Dict[str, Any]] = {}
    for dependency in document.get("dependencies", []):
        package = str(dependency.get("name") or "")
        version = str(dependency.get("version") or "")
        for advisory in dependency.get("vulns", []) or []:
            identifier = str(advisory.get("id") or "")
            if not identifier:
                continue
            found[_key(package, identifier)] = {
                "package": package,
                "version": version,
                "id": identifier,
                "fix_versions": advisory.get("fix_versions") or [],
                "description": (advisory.get("description") or "")[:400],
            }
    return found


def load_allowlist(path: Path) -> List[Dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(f"allowlist not found: {path}")
    with path.open("r", encoding="utf-8") as handle:
        document = json.load(handle)
    entries = document.get("entries", [])
    for entry in entries:
        for field in ("package", "id", "reason", "owner", "expires"):
            if not entry.get(field):
                raise ValueError(f"allowlist entry is missing {field}: {entry}")
    return entries


def decide(
    found: Dict[str, Dict[str, Any]], entries: Sequence[Dict[str, Any]], today: date
) -> Dict[str, Any]:
    allowed: List[Dict[str, Any]] = []
    expired: List[Dict[str, Any]] = []
    used: set[int] = set()
    remaining = dict(found)
    for index, entry in enumerate(entries):
        key = _key(str(entry["package"]), str(entry["id"]))
        advisory = remaining.get(key)
        if advisory is None:
            continue
        used.add(index)
        remaining.pop(key)
        if date.fromisoformat(str(entry["expires"])) < today:
            expired.append(advisory)
            continue
        allowed.append(advisory)
    stale = [entry for index, entry in enumerate(entries) if index not in used]
    return {
        "allowed": allowed,
        "blocking": list(remaining.values()),
        "expired": expired,
        "stale": stale,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", required=True, type=Path, help="pip-audit JSON output")
    parser.add_argument("--allowlist", type=Path, default=Path("security/dependency-allowlist.json"))
    parser.add_argument("--strict-allowlist", action="store_true")
    parser.add_argument("--today", default=None, help="override today's date (YYYY-MM-DD)")
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args(argv)

    found = read_report(args.report)
    entries = load_allowlist(args.allowlist)
    today = date.fromisoformat(args.today) if args.today else date.today()
    decision = decide(found, entries, today)
    stale_blocking = decision["stale"] if args.strict_allowlist else []
    passed = not (decision["blocking"] or decision["expired"] or stale_blocking)

    print(f"advisories found : {len(found)}")
    print(f"allowlisted      : {len(decision['allowed'])}")
    for advisory in decision["blocking"]:
        print(f"  BLOCKING {advisory['package']} {advisory['version']} {advisory['id']}")
    for advisory in decision["expired"]:
        print(f"  EXPIRED  {advisory['package']} {advisory['version']} {advisory['id']}")
    for entry in stale_blocking:
        print(f"  STALE ENTRY {entry['package']} {entry['id']}: {entry['reason']}")
    print(f"gate             : {'PASS' if passed else 'FAIL'}")

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps({**decision, "passed": passed}, indent=2), encoding="utf-8")
    return 0 if passed else 1


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    sys.exit(main())
