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



def run_bandit_audit(results: List[Dict[str, object]]) -> bool:
    """Store the complete Bandit report and gate medium/high-severity findings."""
    report_dir = ROOT / "output" / "verification"
    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / "bandit_full.json"
    report_command = [
        "bandit", "-q", "-r", "app", "scripts",
        "-f", "json", "-o", str(report_path), "--exit-zero",
    ]
    print(f"\\n[VERIFY] bandit full report: {' '.join(report_command)}", flush=True)
    report_run = subprocess.run(report_command, cwd=ROOT, check=False, text=True)
    if report_run.returncode != 0 or not report_path.is_file():
        results.append({
            "name": "bandit full report",
            "status": "FAIL",
            "return_code": report_run.returncode,
        })
        return False

    try:
        payload = json.loads(report_path.read_text(encoding="utf-8"))
        metrics = payload.get("metrics", {}).get("_totals", {})
        counts = {
            severity.lower(): int(metrics.get(severity, 0))
            for severity in ("SEVERITY.HIGH", "SEVERITY.MEDIUM", "SEVERITY.LOW")
        }
    except (OSError, ValueError, TypeError, AttributeError):
        results.append({"name": "bandit full report", "status": "FAIL", "reason": "invalid JSON report"})
        return False

    results.append({
        "name": "bandit severity policy",
        "status": "DOCUMENTED",
        "policy": "docs/SECURITY_BANDIT_TRIAGE.md",
    })
    results.append({
        "name": "bandit full report",
        "status": "REPORT",
        "report": str(report_path.relative_to(ROOT)),
        "counts": counts,
    })
    print(
        "[VERIFY] bandit full report: "
        f"high={counts['severity.high']}, medium={counts['severity.medium']}, "
        f"low={counts['severity.low']} (see {report_path})",
        flush=True,
    )

    # Low-severity observations remain in the full report; medium/high findings block CI.
    return run_check(
        "bandit medium/high security gate",
        ["bandit", "-q", "-r", "app", "scripts", "-ll"],
        results,
    )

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
        # Keep this check at the orchestration adapter boundary. Importing app/__init__.py
        # otherwise expands mypy into the entire Flask application and unrelated modules.
        all_passed &= run_check(
            "mypy orchestration adapter",
            [sys.executable, "-m", "mypy", "--ignore-missing-imports", "--follow-imports=silent", "app/services/prefect_orchestration_service.py"],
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
        all_passed &= run_check(
            "pip dependency consistency",
            [sys.executable, "-m", "pip", "check"],
            results,
        )
        if shutil.which("bandit"):
            all_passed &= run_bandit_audit(results)
        else:
            results.append({"name": "bandit", "status": "MISSING"})
            all_passed = False
        if shutil.which("pip-audit"):
            results.append({
                "name": "pip-audit scoped exception CVE-2026-137940",
                "status": "ACCEPTED_RISK",
                "reason": "No patched Pillow release; ImageMath is not used by app/scripts. See docs/SECURITY_DEPENDENCY_EXCEPTIONS.md.",
            })
            print(
                "[VERIFY] pip-audit: excluding only CVE-2026-137940 under "
                "docs/SECURITY_DEPENDENCY_EXCEPTIONS.md",
                flush=True,
            )
            all_passed &= run_check(
                "pip-audit",
                ["pip-audit", "--ignore-vuln", "CVE-2026-137940"],
                results,
            )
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
