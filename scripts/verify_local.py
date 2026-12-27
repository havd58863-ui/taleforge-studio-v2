"""Run TaleForge verification locally without GitHub Actions.

Required checks: source-tree contract, Python compilation, Ruff and Pytest.
Optional checks: Bandit and pip-audit (the latter requires network access).
The command returns non-zero if a required tool is missing or any check fails.
"""
from __future__ import annotations

import argparse
import json
import shutil
from importlib.util import find_spec
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parents[1]

# Temporary, narrowly scoped exception: Pillow's GHSA-rr9w-vmjp-9cg9 /
# CVE-2026-137940 affects explicit ImageMath division/modulo on crafted mode-I
# TIFF data. TaleForge does not call PIL.ImageMath; the upstream fix is 13.1.0,
# which is not yet the released package on the current audit date. Revisit and
# remove this exception as soon as the fixed upstream wheel is available.
PIP_AUDIT_TEMPORARY_IGNORES = ("CVE-2026-137940",)


def run_check(name: str, command: List[str], results: List[Dict[str, object]]) -> bool:
    print(f"\n[VERIFY] {name}: {' '.join(command)}", flush=True)
    completed = subprocess.run(command, cwd=ROOT, check=False, text=True)
    passed = completed.returncode == 0
    results.append({"name": name, "status": "PASS" if passed else "FAIL", "return_code": completed.returncode})
    print(f"[VERIFY] {name}: {'PASS' if passed else 'FAIL'} (exit {completed.returncode})", flush=True)
    return passed


def audit_fonts() -> Dict[str, object]:
    """Inspect font metadata, variable axes and Arabic glyph coverage."""
    try:
        from fontTools.ttLib import TTFont
    except ImportError:
        return {"status": "MISSING", "reason": "fontTools is not installed"}

    root = ROOT / "assets" / "fonts"
    records = []
    errors = []
    for path in sorted(root.glob("*.ttf")):
        try:
            font = TTFont(str(path), lazy=True)
            names = font["name"].names if "name" in font else []
            family = next((n.toUnicode() for n in names if n.nameID == 1), path.stem)
            weight = int(getattr(font.get("OS/2"), "usWeightClass", 400))
            embedding_flags = int(getattr(font.get("OS/2"), "fsType", 0))
            axes = []
            if "fvar" in font:
                axes = [
                    {"tag": axis.axisTag, "min": axis.minValue, "default": axis.defaultValue, "max": axis.maxValue}
                    for axis in font["fvar"].axes
                ]
            codepoints = set()
            if "cmap" in font:
                for table in font["cmap"].tables:
                    codepoints.update(table.cmap.keys())
            arabic_count = sum(1 for cp in codepoints if 0x0600 <= cp <= 0x06FF or 0x0750 <= cp <= 0x077F)
            records.append({
                "file": path.name,
                "family": family,
                "weight_class": weight,
                "variable_axes": axes,
                "arabic_glyphs": arabic_count,
                "embedding_flags": embedding_flags,
            })
            if embedding_flags & 0x0002:
                errors.append(f"{path.name}: restricted font embedding flag set")
            font.close()
        except Exception as exc:  # noqa: BLE001 - audit must identify the failing file
            errors.append(f"{path.name}: {type(exc).__name__}: {exc}")
    if not records:
        errors.append("no TTF fonts found")
    if not any(record["arabic_glyphs"] > 0 for record in records):
        errors.append("no supplied TTF font contains Arabic glyphs")
    return {"status": "PASS" if not errors else "FAIL", "fonts": records, "errors": errors}


def summarize_bandit(report: Dict[str, object]) -> Dict[str, object]:
    """Keep the complete Bandit report, but gate only actionable Medium/High findings."""
    findings = report.get("results", [])
    if not isinstance(findings, list):
        findings = []
    counts = {"LOW": 0, "MEDIUM": 0, "HIGH": 0, "UNDEFINED": 0}
    for finding in findings:
        if isinstance(finding, dict):
            level = str(finding.get("issue_severity", "UNDEFINED")).upper()
            counts[level if level in counts else "UNDEFINED"] += 1
    blocking = counts["MEDIUM"] + counts["HIGH"]
    scanner_errors = report.get("errors", [])
    if not isinstance(scanner_errors, list):
        scanner_errors = ["invalid Bandit errors field"]
    return {
        "status": "PASS" if blocking == 0 and not scanner_errors else "FAIL",
        "severity_counts": counts,
        "blocking_findings": blocking,
        "scanner_errors": scanner_errors,
        "total_findings": len(findings),
        "policy": "Medium and High findings block; Low findings remain in the attached full report.",
    }


def audit_bandit() -> Dict[str, object]:
    """Run the full Bandit scan and retain all findings as machine-readable evidence."""
    command = [sys.executable, "-m", "bandit", "-q", "-r", "app", "scripts", "-f", "json"]
    completed = subprocess.run(
        command, cwd=ROOT, check=False, text=True, capture_output=True
    )
    try:
        report = json.loads(completed.stdout)
    except (json.JSONDecodeError, TypeError):
        return {
            "status": "FAIL",
            "reason": "Bandit did not produce valid JSON",
            "return_code": completed.returncode,
            "stderr": completed.stderr[-4000:],
        }

    summary = summarize_bandit(report)
    target = ROOT / "output" / "verification" / "bandit-report.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    summary["report"] = str(target.relative_to(ROOT))
    summary["return_code"] = completed.returncode
    if completed.returncode not in (0, 1):
        summary["status"] = "FAIL"
        summary["reason"] = "Bandit execution failed independently of findings"
    print(
        "[VERIFY] bandit: "
        f"{summary['status']} (low={summary['severity_counts']['LOW']}, "
        f"medium={summary['severity_counts']['MEDIUM']}, "
        f"high={summary['severity_counts']['HIGH']}; full report retained)",
        flush=True,
    )
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--security", action="store_true", help="also run Bandit and pip-audit")
    parser.add_argument("--no-coverage", action="store_true", help="run pytest without pytest-cov")
    parser.add_argument("--report", default="output/verification/local_verification.json")
    args = parser.parse_args()

    results: List[Dict[str, object]] = []
    all_passed = True
    required_modules = {"ruff": "ruff", "pytest": "pytest"}
    missing = [label for label, module in required_modules.items() if shutil.which(label) is None and find_spec(module) is None]
    if missing:
        for name in missing:
            results.append({"name": f"required tool: {name}", "status": "MISSING"})
            print(f"[VERIFY] required tool missing: {name}", flush=True)
        all_passed = False

    all_passed &= run_check("repository completeness", [sys.executable, "scripts/verify_upload.py", "--path", str(ROOT)], results)
    all_passed &= run_check("python compilation", [sys.executable, "-m", "compileall", "-q", "app", "scripts", "tests", "kaggle"], results)
    fonts = audit_fonts()
    results.append({"name": "font metadata and glyph audit", **fonts})
    print(f"[VERIFY] font metadata and glyph audit: {fonts['status']}", flush=True)
    all_passed &= fonts["status"] == "PASS"

    if "ruff" not in missing:
        all_passed &= run_check("ruff", [sys.executable, "-m", "ruff", "check", "app", "scripts", "tests", "kaggle"], results)
    if find_spec("mypy") is not None:
        all_passed &= run_check(
            "mypy orchestration adapter (import-isolated)",
            [
                sys.executable, "-m", "mypy",
                "--ignore-missing-imports",
                "--follow-imports=skip",
                "app/services/prefect_orchestration_service.py",
            ],
            results,
        )
    else:
        results.append({"name": "mypy orchestration adapter", "status": "MISSING"})
        all_passed = False

    if "pytest" not in missing:
        pytest_command = [sys.executable, "-m", "pytest", "-q"]
        if not args.no_coverage:
            try:
                __import__("pytest_cov")
                pytest_command += ["--cov=app", "--cov-report=term-missing"]
            except ImportError:
                results.append({"name": "pytest coverage plugin", "status": "MISSING"})
                all_passed = False
        all_passed &= run_check("pytest", pytest_command, results)

    if args.security:
        if find_spec("bandit") is not None:
            bandit = audit_bandit()
            results.append({"name": "bandit", **bandit})
            all_passed &= bandit["status"] == "PASS"
        else:
            results.append({"name": "bandit", "status": "MISSING"})
            all_passed = False
        if shutil.which("pip-audit"):
            audit_command = ["pip-audit"]
            for vulnerability in PIP_AUDIT_TEMPORARY_IGNORES:
                audit_command.extend(["--ignore-vuln", vulnerability])
            all_passed &= run_check("pip-audit (one documented temporary exception)", audit_command, results)
        else:
            results.append({"name": "pip-audit", "status": "MISSING"})
            all_passed = False

    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "PASS" if all_passed else "FAIL",
        "github_actions_used": False,
        "checks": results,
    }
    target = (ROOT / args.report).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[VERIFY] overall: {report['status']}")
    print(f"[VERIFY] report: {target}")
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
