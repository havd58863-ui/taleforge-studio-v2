"""Every failed production stage still leaves release_report.json."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_release_report_is_written_when_proofreading_report_is_missing(tmp_path):
    manuscript = tmp_path / "manuscript.json"
    manuscript.write_text(json.dumps({"title": "Probe", "pages": []}), encoding="utf-8")
    out = tmp_path / "out"
    result = subprocess.run(
        [
            sys.executable,
            "scripts/produce_full_book.py",
            "--manuscript", str(manuscript),
            "--out", str(out),
            "--skip-proofreading",
            "--skip-editions",
            "--art-dir", str(tmp_path / "art"),
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 1
    report = json.loads((out / "release_report.json").read_text(encoding="utf-8"))
    assert report["status"] == "FAIL"
    assert report["publication_ready"] is False
    assert report["stage"] == "proofreading"
