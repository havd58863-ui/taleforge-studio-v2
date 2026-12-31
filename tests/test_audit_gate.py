"""A dependency advisory must be decided, not forgotten.

The allowlist is a decision record: an entry that expires, or that no longer
matches anything, has to fail the gate so nobody can leave a stale exemption
behind after the dependency was upgraded.
"""
from __future__ import annotations

import json

import pytest

from scripts.audit_gate import decide, main, read_report


def _report(path, vulns):
    path.write_text(json.dumps({"dependencies": vulns}), encoding="utf-8")
    return path


def _allowlist(path, entries):
    path.write_text(json.dumps({"entries": entries}), encoding="utf-8")
    return path


def _entry(**overrides):
    entry = {
        "package": "pillow",
        "id": "CVE-2026-137940",
        "reason": "no fixed release; decoding sits behind the studio PIN",
        "owner": "maintainers",
        "expires": "2099-01-01",
    }
    entry.update(overrides)
    return entry


def _vuln(name="pillow", version="13.0.0", identifier="CVE-2026-137940"):
    return {"name": name, "version": version, "vulns": [{"id": identifier, "fix_versions": []}]}


def test_an_unlisted_advisory_blocks(tmp_path):
    report = _report(tmp_path / "audit.json", [_vuln()])
    allowlist = _allowlist(tmp_path / "allow.json", [])

    assert main(["--report", str(report), "--allowlist", str(allowlist)]) == 1


def test_a_listed_advisory_passes(tmp_path):
    report = _report(tmp_path / "audit.json", [_vuln()])
    allowlist = _allowlist(tmp_path / "allow.json", [_entry()])

    assert main(["--report", str(report), "--allowlist", str(allowlist), "--strict-allowlist"]) == 0


def test_an_expired_entry_blocks(tmp_path):
    report = _report(tmp_path / "audit.json", [_vuln()])
    allowlist = _allowlist(tmp_path / "allow.json", [_entry(expires="2026-01-01")])

    code = main([
        "--report", str(report), "--allowlist", str(allowlist), "--today", "2026-12-31",
    ])

    assert code == 1


def test_a_stale_entry_fails_only_in_strict_mode(tmp_path):
    report = _report(tmp_path / "audit.json", [])
    allowlist = _allowlist(tmp_path / "allow.json", [_entry()])

    lenient = main(["--report", str(report), "--allowlist", str(allowlist)])
    strict = main(["--report", str(report), "--allowlist", str(allowlist), "--strict-allowlist"])

    assert lenient == 0
    assert strict == 1


def test_the_report_is_flattened_per_package_and_advisory(tmp_path):
    report = _report(
        tmp_path / "audit.json",
        [_vuln(), _vuln(name="orjson", identifier="CVE-2026-0001")],
    )

    found = read_report(report)

    assert set(found) == {"pillow|CVE-2026-137940", "orjson|CVE-2026-0001"}


def test_an_entry_needs_a_reason_owner_and_expiry(tmp_path):
    report = _report(tmp_path / "audit.json", [_vuln()])
    allowlist = _allowlist(tmp_path / "allow.json", [_entry(reason="")])

    with pytest.raises(ValueError, match="reason"):
        main(["--report", str(report), "--allowlist", str(allowlist)])


def test_a_missing_allowlist_is_an_error(tmp_path):
    report = _report(tmp_path / "audit.json", [_vuln()])

    with pytest.raises(FileNotFoundError):
        main(["--report", str(report), "--allowlist", str(tmp_path / "nope.json")])


def test_decide_separates_allowed_blocking_and_expired():
    from datetime import date

    found = read_report(_report(__import__("pathlib").Path("/tmp/_audit_probe.json"), [_vuln()]))
    decision = decide(found, [_entry(expires="2026-01-01")], date(2026, 12, 31))

    assert decision["allowed"] == []
    assert decision["expired"]
    assert decision["blocking"] == []
