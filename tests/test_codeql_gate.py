"""The SARIF gate must fail on new high findings and only on new ones."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.codeql_gate import main


def _sarif(results, *, severity="8.8", level="error"):
    rules = sorted({result["ruleId"] for result in results})
    return {
        "runs": [
            {
                "tool": {
                    "driver": {
                        "rules": [
                            {
                                "id": rule,
                                "properties": {"security-severity": severity},
                                "defaultConfiguration": {"level": level},
                            }
                            for rule in rules
                        ]
                    }
                },
                "results": results,
            }
        ]
    }


def _result(rule="py/path-injection", uri="app/routes/api_routes.py", line=10, fingerprint="abc"):
    return {
        "ruleId": rule,
        "message": {"text": "sink reached"},
        "locations": [
            {"physicalLocation": {"artifactLocation": {"uri": uri}, "region": {"startLine": line}}}
        ],
        "partialFingerprints": {"primaryLocationLineHash": fingerprint},
    }


def _write(path: Path, payload) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_a_repeated_alert_does_not_fail_the_gate(tmp_path):
    baseline = _write(tmp_path / "base.sarif", _sarif([_result()]))
    candidate = _write(tmp_path / "head.sarif", _sarif([_result(line=99)]))

    assert main(["--baseline", str(baseline), "--candidate", str(candidate)]) == 0


def test_a_new_high_alert_fails_the_gate(tmp_path):
    baseline = _write(tmp_path / "base.sarif", _sarif([_result()]))
    candidate = _write(
        tmp_path / "head.sarif",
        _sarif([_result(), _result(rule="py/command-line-injection", uri="app/x.py", fingerprint="new")]),
    )

    assert main(["--baseline", str(baseline), "--candidate", str(candidate)]) == 1


def test_a_new_medium_alert_passes_at_the_default_threshold(tmp_path):
    baseline = _write(tmp_path / "base.sarif", _sarif([]))
    candidate = _write(tmp_path / "head.sarif", _sarif([_result()], severity="5.0", level="warning"))

    assert main(["--baseline", str(baseline), "--candidate", str(candidate)]) == 0
    assert main(["--baseline", str(baseline), "--candidate", str(candidate), "--fail-on", "medium"]) == 1


def test_the_report_records_the_new_alert(tmp_path):
    baseline = _write(tmp_path / "base.sarif", _sarif([]))
    candidate = _write(tmp_path / "head.sarif", _sarif([_result()]))
    report_path = tmp_path / "report.json"

    main(["--baseline", str(baseline), "--candidate", str(candidate), "--json-out", str(report_path)])

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["new"]["high"] == 1
    assert report["new_alerts"][0]["rule"] == "py/path-injection"
    assert report["passed"] is False


def test_a_fixed_alert_is_not_reported_as_new(tmp_path):
    baseline = _write(tmp_path / "base.sarif", _sarif([_result(), _result(fingerprint="gone")]))
    candidate = _write(tmp_path / "head.sarif", _sarif([_result()]))

    assert main(["--baseline", str(baseline), "--candidate", str(candidate)]) == 0

# --- baseline file, drift pairing and the justified allowlist --------------

from scripts.codeql_gate import classify, load_alerts, write_baseline  # noqa: E402


def _alert(**overrides):
    base = {
        "rule": "py/path-injection",
        "file": "app/routes/api_routes.py",
        "line": 10,
        "identity": "py/path-injection|app/routes/api_routes.py|abc",
        "severity": "high",
        "message": "sink reached",
    }
    base.update(overrides)
    return base


def _entry(**overrides):
    entry = {
        "rule": "py/path-injection",
        "file": "app/routes/api_routes.py",
        "line": 10,
        "identity": "py/path-injection|app/routes/api_routes.py|abc",
        "reason": "confined to a trusted root by authorize_existing",
        "owner": "maintainers",
        "expires": "2099-01-01",
    }
    entry.update(overrides)
    return entry


def _allowlist(tmp_path, entries):
    path = tmp_path / "allowlist.json"
    path.write_text(json.dumps({"entries": entries}), encoding="utf-8")
    return path


def test_a_normalised_baseline_round_trips(tmp_path):
    sarif = _write(tmp_path / "base.sarif", _sarif([_result()]))
    baseline = tmp_path / "baseline.json"
    write_baseline(load_alerts(sarif), baseline)

    alerts = load_alerts(baseline)

    assert len(alerts) == 1
    assert alerts[0]["identity"] == "py/path-injection|app/routes/api_routes.py|abc"
    assert classify(alerts, alerts)["new"] == []


def test_a_changed_fingerprint_for_the_same_rule_and_file_is_moved_not_new():
    split = classify([_alert()], [_alert(identity="py/path-injection|app/routes/api_routes.py|other")])

    assert split["new"] == []
    assert len(split["moved"]) == 1


def test_a_second_alert_in_the_same_file_is_still_new():
    baseline = [_alert()]
    candidate = [_alert(identity="py/path-injection|app/routes/api_routes.py|other"),
                 _alert(identity="py/path-injection|app/routes/api_routes.py|third", line=42)]

    assert len(classify(baseline, candidate)["new"]) == 1


def test_an_allowlisted_alert_passes_and_is_reported(tmp_path):
    baseline = _write(tmp_path / "base.sarif", _sarif([]))
    candidate = _write(tmp_path / "head.sarif", _sarif([_result()]))
    allowlist = _allowlist(tmp_path, [_entry()])
    report_path = tmp_path / "report.json"

    code = main([
        "--baseline", str(baseline), "--candidate", str(candidate),
        "--allowlist", str(allowlist), "--json-out", str(report_path),
    ])

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert code == 0
    assert report["allowed"] == ["py/path-injection|app/routes/api_routes.py|abc"]
    assert report["blocking"] == []


def test_an_expired_allowlist_entry_blocks(tmp_path):
    baseline = _write(tmp_path / "base.sarif", _sarif([]))
    candidate = _write(tmp_path / "head.sarif", _sarif([_result()]))
    allowlist = _allowlist(tmp_path, [_entry(expires="2026-01-01")])

    code = main([
        "--baseline", str(baseline), "--candidate", str(candidate),
        "--allowlist", str(allowlist), "--today", "2026-06-01",
    ])

    assert code == 1


def test_a_stale_entry_fails_only_in_strict_mode(tmp_path):
    baseline = _write(tmp_path / "base.sarif", _sarif([]))
    candidate = _write(tmp_path / "head.sarif", _sarif([]))
    allowlist = _allowlist(tmp_path, [_entry()])

    lenient = main(["--baseline", str(baseline), "--candidate", str(candidate), "--allowlist", str(allowlist)])
    strict = main([
        "--baseline", str(baseline), "--candidate", str(candidate),
        "--allowlist", str(allowlist), "--strict-allowlist",
    ])

    assert lenient == 0
    assert strict == 1


def test_a_missing_allowlist_file_is_an_error(tmp_path):
    baseline = _write(tmp_path / "base.sarif", _sarif([]))
    candidate = _write(tmp_path / "head.sarif", _sarif([]))

    with pytest.raises(FileNotFoundError):
        main([
            "--baseline", str(baseline), "--candidate", str(candidate),
            "--allowlist", str(tmp_path / "nope.json"),
        ])


def test_an_allowlist_entry_must_carry_a_reason_owner_and_expiry(tmp_path):
    baseline = _write(tmp_path / "base.sarif", _sarif([]))
    candidate = _write(tmp_path / "head.sarif", _sarif([_result()]))
    allowlist = _allowlist(tmp_path, [_entry(reason="")])

    with pytest.raises(ValueError, match="reason"):
        main(["--baseline", str(baseline), "--candidate", str(candidate), "--allowlist", str(allowlist)])
