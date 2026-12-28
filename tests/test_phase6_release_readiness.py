"""Phase 6 — release readiness: CI gate, dependency split, real env template."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from scripts.verify_upload import local_files
from scripts.verify_local import PIP_AUDIT_TEMPORARY_IGNORES, summarize_bandit

ROOT = Path(__file__).resolve().parents[1]


def test_ci_uses_the_canonical_verification_gate_and_builds_release_pack():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    verifier = (ROOT / "scripts/verify_local.py").read_text(encoding="utf-8")

    assert "python scripts/verify_local.py --security" in workflow
    assert "scripts/produce_full_book.py --demo --no-llm --out output/ci" in workflow
    assert "ghostscript" in workflow
    assert "poppler-utils" in workflow
    assert "qpdf" in workflow
    assert "quality_gate" in workflow
    assert "publication_ready" in workflow

    # The single CI entry point must retain the individual quality checks.
    assert '"scripts/verify_upload.py"' in verifier
    assert '"ruff"' in verifier
    assert '"pytest"' in verifier
    assert '"mypy orchestration adapter (import-isolated)"' in verifier
    assert '"--follow-imports=skip"' in verifier
    assert 'if args.security:' in verifier
    assert '"bandit"' in verifier
    assert '"pip-audit"' in verifier


def test_bandit_gate_blocks_medium_and_high_but_retains_low_findings():
    low_only = summarize_bandit(
        {"results": [{"issue_severity": "LOW"}, {"issue_severity": "LOW"}]}
    )
    assert low_only["status"] == "PASS"
    assert low_only["severity_counts"]["LOW"] == 2
    assert low_only["total_findings"] == 2

    medium = summarize_bandit({"results": [{"issue_severity": "MEDIUM"}]})
    assert medium["status"] == "FAIL"
    assert medium["blocking_findings"] == 1

    high = summarize_bandit({"results": [{"issue_severity": "HIGH"}]})
    assert high["status"] == "FAIL"

    scanner_error = summarize_bandit({"results": [], "errors": [{"filename": "missing.py"}]})
    assert scanner_error["status"] == "FAIL"


def test_pip_audit_has_only_one_documented_temporary_pillow_exception():
    assert PIP_AUDIT_TEMPORARY_IGNORES == ("CVE-2026-137940",)


def test_dispatch_automation_workflows_are_scheduled_and_fire_and_forget():
    full_auto = (ROOT / ".github/workflows/kaggle-full-auto.yml").read_text(encoding="utf-8")
    train_lora = (ROOT / ".github/workflows/train-lora.yml").read_text(encoding="utf-8")
    train_writer = (ROOT / ".github/workflows/train-writer.yml").read_text(encoding="utf-8")
    for text in (full_auto, train_lora, train_writer):
        assert "workflow_dispatch" in text
        assert "schedule:" in text
        assert "cron:" in text
        assert "KAGGLE_USERNAME" in text
        assert "kaggle_runner.py" in text
        assert "--no-wait" in text
        assert "upload-artifact" not in text
    assert "--job full-auto" in full_auto
    assert "--job train-lora" in train_lora
    assert "--job train-writer" in train_writer
    assert "name: Upload LoRA weights" not in train_lora
    assert "training/characters" in (ROOT / "kaggle/jobs/train-lora/README.md").read_text(encoding="utf-8")


def test_requirements_keep_the_ci_install_light_and_the_extras_optional():
    lite = (ROOT / "requirements-lite.txt").read_text(encoding="utf-8").lower()
    optional = (ROOT / "requirements-optional.txt").read_text(encoding="utf-8").lower()
    full = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()

    for heavy in ("faiss", "sentence-transformers", "opencv", "kaggle", "matplotlib"):
        assert heavy not in lite
        assert heavy in optional
    assert "-r requirements-lite.txt" in full
    assert "-r requirements-optional.txt" in full
    for required in ("reportlab", "pymupdf", "pillow", "numpy"):
        assert required in lite


def test_env_example_documents_the_production_path():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "STRICT_PRODUCTION=true" in text
    assert "LLM_MODEL=gemma4:31b-it-q4_K_M" in text
    assert "PREPRESS_CMYK_ICC=" in text
    assert "PREPRESS_TIC_LIMIT=240" in text
    assert "IMAGE_WORKFLOW=" in text
    assert "IMAGE_IDENTITY_METHOD=" in text
    assert "BARCODE_MODE=kdp_blank" in text


def test_verify_upload_reports_complete_tree():
    result = subprocess.run(
        [sys.executable, "scripts/verify_upload.py", "--path", str(ROOT)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert "100%" in result.stdout
    assert "COMPLETE" in result.stdout


def test_verify_upload_ignores_untracked_files_in_git_checkouts(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "tracked.txt").write_text("tracked", encoding="utf-8")
    subprocess.run(["git", "add", "tracked.txt"], cwd=tmp_path, check=True)
    (tmp_path / "untracked-runtime.json").write_text("{}", encoding="utf-8")

    assert local_files(tmp_path) == {"tracked.txt"}


def test_unified_demo_command_writes_a_release_report(tmp_path):
    out = tmp_path / "release"
    result = subprocess.run(
        [
            sys.executable, "scripts/produce_full_book.py",
            "--demo", "--no-llm", "--no-art", "--no-prepress",
            "--skip-preflight", "--out", str(out),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr + "\n" + result.stdout
    report = json.loads((out / "release_report.json").read_text(encoding="utf-8"))
    assert report["status"] == "PASS"
    assert report["demo"] is True
    assert Path(report["artifacts"]["epub"]).exists()
    assert Path(report["artifacts"]["screen_pdf"]).exists()
    assert report["epub_validation"]["passed"] is True
