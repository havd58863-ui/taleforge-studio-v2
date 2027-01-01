#!/usr/bin/env python3
"""Check that a Kaggle run is ready before it costs a GPU minute.

Every check here reads local files or the environment; none of them calls
Kaggle, Hugging Face, or a model provider. Run it before a real job so a typo
in a job folder, a missing credential, or a job whose ``main.py`` no longer
carries the config marker fails in a second instead of after a queue wait.

Exit status is 0 only when every check passes. Credential checks report
presence, never a value.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
CONFIG_MARKER = "JOB_CONFIG = None  # the runner replaces this literal with the per-run config"
PUBLICATION_MANUSCRIPT = ROOT / "assets" / "manuscripts" / "luna_and_the_lantern_forest.json"


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""

    def line(self) -> str:
        status = "PASS" if self.ok else "FAIL"
        return f"[{status}] {self.name}: {self.detail}" if self.detail else f"[{status}] {self.name}"


@dataclass
class Report:
    checks: List[Check] = field(default_factory=list)

    def add(self, name: str, ok: bool, detail: str = "") -> Check:
        check = Check(name, ok, detail)
        self.checks.append(check)
        return check

    @property
    def ok(self) -> bool:
        return all(check.ok for check in self.checks)


def check_credentials(report: Report, environ: Optional[dict] = None) -> None:
    env = environ if environ is not None else os.environ
    username = str(env.get("KAGGLE_USERNAME", "")).strip()
    key = str(env.get("KAGGLE_KEY", "")).strip()
    token = str(env.get("KAGGLE_API_TOKEN", "")).strip()
    config_file = Path(str(env.get("KAGGLE_CONFIG_DIR", "")) or Path.home() / ".kaggle") / "kaggle.json"
    if token:
        report.add("kaggle credentials", True, "KAGGLE_API_TOKEN is set")
    elif username and key:
        report.add("kaggle credentials", True, "KAGGLE_USERNAME and KAGGLE_KEY are set")
    elif config_file.is_file():
        report.add("kaggle credentials", True, f"kaggle.json found at {config_file}")
    else:
        report.add(
            "kaggle credentials",
            False,
            "set KAGGLE_USERNAME + KAGGLE_KEY, KAGGLE_API_TOKEN, or provide kaggle.json",
        )


def _runner():
    """Import the sibling runner without making ``scripts`` a package.

    ``import scripts.kaggle_runner`` would let mypy see the same file as both
    ``kaggle_runner`` and ``scripts.kaggle_runner`` when ``scripts`` is passed
    as a source directory.
    """
    import importlib

    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    return importlib.import_module("kaggle_runner")


def check_cli(report: Report) -> None:
    _kaggle_bin = _runner()._kaggle_bin

    try:
        binary = _kaggle_bin()
    except Exception as exc:  # noqa: BLE001 - the runner raises SystemExit for a missing CLI
        report.add("kaggle CLI", False, f"not found: {type(exc).__name__}")
        return
    report.add("kaggle CLI", True, binary)


def check_job(report: Report, job_dir: Path) -> dict:
    metadata_path = job_dir / "kernel-metadata.json"
    if not metadata_path.is_file():
        report.add("job folder", False, f"{job_dir} has no kernel-metadata.json")
        return {}
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        report.add("kernel-metadata.json", False, f"not valid JSON: {exc}")
        return {}
    report.add("kernel-metadata.json", True, f"id={metadata.get('id')}")

    missing = [key for key in ("id", "code_file", "language", "kernel_type") if not metadata.get(key)]
    report.add("kernel metadata fields", not missing, "missing " + ", ".join(missing) if missing else "complete")

    code_file = job_dir / str(metadata.get("code_file") or "")
    if not code_file.is_file():
        report.add("kernel code file", False, f"{code_file} does not exist")
        return metadata
    source = code_file.read_text(encoding="utf-8")
    report.add("kernel code file", True, f"{code_file.name} ({len(source.splitlines())} lines)")

    occurrences = source.count(CONFIG_MARKER)
    report.add(
        "per-run config marker",
        occurrences == 1,
        f"{occurrences} occurrence(s) of the JOB_CONFIG marker",
    )
    try:
        compile(source, str(code_file), "exec")
    except SyntaxError as exc:
        report.add("kernel code compiles", False, f"{exc.msg} at line {exc.lineno}")
    else:
        report.add("kernel code compiles", True)
    return metadata


def check_code_dataset(report: Report) -> None:
    _prepare_code_dataset = _runner()._prepare_code_dataset

    try:
        with tempfile.TemporaryDirectory(prefix="taleforge-preflight-") as workdir:
            folder = _prepare_code_dataset(Path(workdir), "preflight/taleforge-code")
            archive = folder / "taleforge-code.zip"
            with zipfile.ZipFile(archive) as bundle:
                names = bundle.namelist()
    except Exception as exc:  # noqa: BLE001 - report instead of raising
        report.add("code dataset", False, f"{type(exc).__name__}: {exc}")
        return
    has_app = any(name.startswith("app/") for name in names)
    has_scripts = any(name.startswith("scripts/") for name in names)
    has_assets = any(name.startswith("assets/") for name in names)
    report.add(
        "code dataset",
        has_app and has_scripts and has_assets,
        f"{len(names)} files, app={'yes' if has_app else 'no'}, "
        f"scripts={'yes' if has_scripts else 'no'}, assets={'yes' if has_assets else 'no'}",
    )


def check_publication_inputs(report: Report, run_type: str) -> None:
    if run_type != "publication":
        report.add("publication inputs", True, f"not required for run type {run_type}")
        return
    report.add(
        "approved manuscript",
        PUBLICATION_MANUSCRIPT.is_file(),
        str(PUBLICATION_MANUSCRIPT.relative_to(ROOT)),
    )


def check_download_dir(report: Report, download_dir: Path) -> None:
    try:
        download_dir.mkdir(parents=True, exist_ok=True)
        probe = download_dir / ".preflight"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        report.add("download directory", False, f"{download_dir}: {exc.strerror}")
        return
    report.add("download directory", True, str(download_dir))


def run_checks(
    *,
    job_dir: Path,
    run_type: str,
    download_dir: Path,
    environ: Optional[dict] = None,
    with_cli: bool = True,
) -> Report:
    report = Report()
    check_credentials(report, environ)
    if with_cli:
        check_cli(report)
    check_job(report, job_dir)
    check_code_dataset(report)
    check_publication_inputs(report, run_type)
    check_download_dir(report, download_dir)
    return report


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job", default="full-auto", help="job folder under kaggle/jobs")
    parser.add_argument("--run-type", default="publication", help="publication, scene_probe, story_only, demo")
    parser.add_argument("--download-dir", default="kaggle_output")
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--skip-cli-check", action="store_true", help="ignore a missing kaggle CLI")
    args = parser.parse_args(argv)

    report = run_checks(
        job_dir=ROOT / "kaggle" / "jobs" / args.job,
        run_type=args.run_type,
        download_dir=Path(args.download_dir),
        with_cli=not args.skip_cli_check,
    )
    for check in report.checks:
        print(check.line(), flush=True)
    print(f"preflight: {'PASS' if report.ok else 'FAIL'}", flush=True)

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(
                {
                    "passed": report.ok,
                    "job": args.job,
                    "run_type": args.run_type,
                    "checks": [{"name": c.name, "ok": c.ok, "detail": c.detail} for c in report.checks],
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    return 0 if report.ok else 1


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    sys.exit(main())
