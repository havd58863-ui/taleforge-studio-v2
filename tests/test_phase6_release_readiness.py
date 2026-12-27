"""Phase 6 — release readiness: CI gate, dependency split, real env template."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_ci_uses_the_unified_quality_gate_and_preserves_release_checks():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    verifier = (ROOT / "scripts/verify_local.py").read_text(encoding="utf-8")
    assert "python scripts/verify_local.py --security" in workflow
    assert "cancel-in-progress: true" in workflow
    assert '"ruff"' in verifier
    assert '"pytest"' in verifier
    assert 'pytest_command = [sys.executable, "-m", "pytest", "-q"]' in verifier
    assert '"--follow-imports=silent"' in verifier
    assert '"--follow-imports=skip"' not in verifier
    assert '"--exit-zero"' in verifier
    assert '"-ll"' in verifier
    assert "docs/SECURITY_BANDIT_TRIAGE.md" in verifier
    assert "scripts/produce_full_book.py --demo --no-llm --out output/ci" in workflow
    assert "ghostscript" in workflow
    assert "poppler-utils" in workflow
    assert "qpdf" in workflow
    assert "quality_gate" in workflow
    assert "publication_ready" in workflow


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
    assert "flask==3.1.3" in lite
    assert "pillow==13.0.0" in lite
    assert "python-dotenv==1.2.5" in lite
    assert "requests==2.33.0" in lite
    dev = (ROOT / "requirements-dev.txt").read_text(encoding="utf-8").lower()
    assert "pytest==9.0.3" in dev
    assert "defusedxml" in lite
    verifier = (ROOT / "scripts/verify_local.py").read_text(encoding="utf-8")
    assert "--ignore-vuln" in verifier
    assert "CVE-2026-137940" in verifier
    assert '"pip-audit"' in verifier
    assert '"pip", "check"' in verifier
    policy = (ROOT / "docs/SECURITY_DEPENDENCY_EXCEPTIONS.md").read_text(encoding="utf-8")
    assert "CVE-2026-137940" in policy
    assert "no patched release" in " ".join(policy.lower().split())


def test_application_does_not_invoke_pillow_imagemath_on_uploaded_images():
    for root in (ROOT / "app", ROOT / "scripts"):
        for path in root.rglob("*.py"):
            source = path.read_text(encoding="utf-8")
            forbidden_tokens = (
                "from PIL import ImageMath",
                "import PIL.ImageMath",
                "ImageMath.",
            )
            assert not any(token in source for token in forbidden_tokens), (
                f"Review Pillow ImageMath usage: {path}"
            )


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
