#!/usr/bin/env python3
"""Fail when a CodeQL run introduces a security alert the baseline did not have.

CodeQL's own pull-request analysis reports *all* alerts, so a repository that
already carries findings can never turn the check green. This gate compares two
SARIF files — the base branch and the candidate — and fails only on alerts that
are new, which is the property a merge actually needs.

Identity is the rule, the file and CodeQL's ``primaryLocationLineHash`` when the
run provides one, so an unrelated edit that shifts line numbers does not read as
a new alert. Suppressions are not supported on purpose: a new high or medium
finding must be fixed, not muted.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

HIGH = "high"
MEDIUM = "medium"
LOW = "low"
_ORDER = {HIGH: 3, MEDIUM: 2, LOW: 1}

_SEVERITY_THRESHOLDS = ((7.0, HIGH), (4.0, MEDIUM))


def _rule_severity(rule: Dict[str, Any]) -> str:
    properties = rule.get("properties") or {}
    raw = properties.get("security-severity")
    try:
        score = float(str(raw))
    except (TypeError, ValueError):
        score = None
    if score is not None:
        for threshold, label in _SEVERITY_THRESHOLDS:
            if score >= threshold:
                return label
    level = str(rule.get("defaultConfiguration", {}).get("level", "")).lower()
    if level == "error":
        return HIGH
    if level == "warning":
        return MEDIUM
    return LOW


def _rules_by_id(sarif: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    rules: Dict[str, Dict[str, Any]] = {}
    for run in sarif.get("runs", []) or []:
        for rule in (run.get("tool", {}) or {}).get("driver", {}).get("rules", []) or []:
            identifier = rule.get("id")
            if identifier:
                rules.setdefault(identifier, rule)
    return rules


def _location(result: Dict[str, Any]) -> Tuple[str, int, Optional[str]]:
    locations = result.get("locations") or []
    if not locations:
        return "", 0, None
    physical = (locations[0].get("physicalLocation") or {})
    uri = (physical.get("artifactLocation") or {}).get("uri", "")
    line = int((physical.get("region") or {}).get("startLine", 0) or 0)
    fingerprints = result.get("partialFingerprints") or {}
    return uri, line, fingerprints.get("primaryLocationLineHash")


def _identity(result: Dict[str, Any], rule_id: str) -> Tuple[str, str, str]:
    uri, line, line_hash = _location(result)
    anchor = line_hash or f"line:{line}"
    return rule_id, uri, str(anchor)


def collect(sarif: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Flatten a SARIF document into one record per alert."""
    rules = _rules_by_id(sarif)
    alerts: List[Dict[str, Any]] = []
    for run in sarif.get("runs", []) or []:
        for result in run.get("results", []) or []:
            rule_id = str(result.get("ruleId") or "")
            uri, line, line_hash = _location(result)
            alerts.append(
                {
                    "rule": rule_id,
                    "file": uri,
                    "line": line,
                    "identity": _identity(result, rule_id),
                    "severity": _rule_severity(rules.get(rule_id, {})),
                    "message": (result.get("message") or {}).get("text", ""),
                }
            )
    return alerts


def new_alerts(baseline: Iterable[Dict[str, Any]], candidate: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen = {alert["identity"] for alert in baseline}
    return [alert for alert in candidate if alert["identity"] not in seen]


def _counts(alerts: Iterable[Dict[str, Any]]) -> Dict[str, int]:
    counts = {HIGH: 0, MEDIUM: 0, LOW: 0}
    for alert in alerts:
        counts[alert["severity"]] += 1
    return counts


def _load(path: Path) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, type=Path, help="SARIF from the base branch")
    parser.add_argument("--candidate", required=True, type=Path, help="SARIF from the change")
    parser.add_argument(
        "--fail-on",
        default=HIGH,
        choices=(HIGH, MEDIUM, LOW),
        help="lowest severity that fails the gate (default: high)",
    )
    parser.add_argument("--json-out", type=Path, default=None, help="write the report here")
    args = parser.parse_args(argv)

    baseline = collect(_load(args.baseline))
    candidate = collect(_load(args.candidate))
    introduced = new_alerts(baseline, candidate)
    threshold = _ORDER[args.fail_on]
    blocking = [alert for alert in introduced if _ORDER[alert["severity"]] >= threshold]

    report = {
        "baseline": _counts(baseline),
        "candidate": _counts(candidate),
        "new": _counts(introduced),
        "fail_on": args.fail_on,
        "blocking": blocking,
        "new_alerts": introduced,
        "passed": not blocking,
    }

    print(f"baseline alerts : {report['baseline']}")
    print(f"candidate alerts: {report['candidate']}")
    print(f"new alerts      : {report['new']}")
    for alert in introduced:
        print(f"  [{alert['severity']}] {alert['rule']} {alert['file']}:{alert['line']}")
    print(f"gate            : {'PASS' if report['passed'] else 'FAIL'} (fail-on={args.fail_on})")

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    return 0 if report["passed"] else 1


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    sys.exit(main())
