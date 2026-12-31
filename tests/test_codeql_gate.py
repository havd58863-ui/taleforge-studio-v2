"""The SARIF gate must fail on new high findings and only on new ones."""
from __future__ import annotations

import json
from pathlib import Path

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
