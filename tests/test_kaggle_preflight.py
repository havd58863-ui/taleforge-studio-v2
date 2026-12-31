"""The preflight must fail before a GPU minute is spent, not after."""
from __future__ import annotations

import json
from pathlib import Path

from scripts.kaggle_preflight import Report, check_credentials, check_job, run_checks

MARKER = "JOB_CONFIG = None  # the runner replaces this literal with the per-run config"


def _job_dir(tmp_path: Path, *, marker: bool = True, syntax_error: bool = False) -> Path:
    job = tmp_path / "jobs" / "full-auto"
    job.mkdir(parents=True)
    (job / "kernel-metadata.json").write_text(
        json.dumps(
            {
                "id": "__KAGGLE_USERNAME__/taleforge-full-auto",
                "title": "TaleForge Full Auto",
                "code_file": "main.py",
                "language": "python",
                "kernel_type": "script",
            }
        ),
        encoding="utf-8",
    )
    source = f"{MARKER}\n" if marker else "JOB_CONFIG = None\n"
    if syntax_error:
        source += "def broken(:\n    pass\n"
    else:
        source += "print('ok')\n"
    (job / "main.py").write_text(source, encoding="utf-8")
    return job


def _names(report: Report) -> dict:
    return {check.name: check for check in report.checks}


def test_a_job_with_the_marker_compiles_and_passes(tmp_path):
    report = Report()

    check_job(report, _job_dir(tmp_path))

    checks = _names(report)
    assert checks["kernel metadata fields"].ok is True
    assert checks["per-run config marker"].ok is True
    assert checks["kernel code compiles"].ok is True


def test_a_job_without_the_config_marker_fails(tmp_path):
    report = Report()

    check_job(report, _job_dir(tmp_path, marker=False))

    assert _names(report)["per-run config marker"].ok is False


def test_a_job_with_a_syntax_error_fails(tmp_path):
    report = Report()

    check_job(report, _job_dir(tmp_path, syntax_error=True))

    assert _names(report)["kernel code compiles"].ok is False


def test_a_missing_job_folder_fails(tmp_path):
    report = Report()

    check_job(report, tmp_path / "jobs" / "absent")

    assert _names(report)["job folder"].ok is False


def test_credentials_are_reported_by_presence_only():
    report = Report()

    check_credentials(report, {"KAGGLE_USERNAME": "someone", "KAGGLE_KEY": "a-secret-value"})

    check = _names(report)["kaggle credentials"]
    assert check.ok is True
    assert "a-secret-value" not in check.detail


def test_missing_credentials_fail():
    report = Report()

    check_credentials(report, {})

    assert _names(report)["kaggle credentials"].ok is False


def test_the_full_check_list_runs_without_network(tmp_path, monkeypatch):
    monkeypatch.setenv("KAGGLE_USERNAME", "someone")
    monkeypatch.setenv("KAGGLE_KEY", "secret")

    report = run_checks(
        job_dir=_job_dir(tmp_path),
        run_type="scene_probe",
        download_dir=tmp_path / "download",
        with_cli=False,
    )

    names = _names(report)
    assert names["kaggle credentials"].ok is True
    assert names["publication inputs"].ok is True
    assert names["download directory"].ok is True
    assert "kaggle CLI" not in names, "the CLI check is opt-in"
