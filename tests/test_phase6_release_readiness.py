"""Phase 6 — release readiness: CI gate, dependency split, real env template."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_ci_uses_unified_quality_gate_and_preserves_release_checks():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    verifier = (ROOT / "scripts/verify_local.py").read_text(encoding="utf-8")
    assert "python scripts/verify_local.py --security" in workflow
    text = workflow
    assert '"ruff"' in verifier
    assert '"pytest"' in verifier
    assert '"--follow-imports=silent"' in verifier
    assert '"--exit-zero"' in verifier
    assert '"-ll"' in verifier
    assert '"pip-audit"' in verifier
    assert "scripts/produce_full_book.py --demo --no-llm --out output/ci" in text
    assert '"repository completeness"' in verifier
    assert '"scripts/verify_upload.py"' in verifier
    assert "ghostscript" in text
    assert "poppler-utils" in text
    assert "qpdf" in text
    assert "quality_gate" in text
    assert "publication_ready" in text


def test_full_auto_workflow_is_manual_and_waits_for_publication_result():
    full_auto = (ROOT / ".github/workflows/kaggle-full-auto.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in full_auto
    assert "\\nschedule:" not in full_auto
    assert "--no-wait" not in full_auto
    assert "timeout-minutes: 360" in full_auto
    assert "--timeout 19800" in full_auto
    assert "KAGGLE_API_TOKEN" in full_auto
    assert "KAGGLE_KEY" in full_auto
    assert "KAGGLE_API_TOKEN:-" in full_auto
    assert "KAGGLE_USERNAME:-" in full_auto
    assert "KAGGLE_KEY:-" in full_auto
    assert "HF_TOKEN" in full_auto
    assert "--job full-auto" in full_auto
    assert "Upload redacted Kaggle status" in full_auto
    assert "kaggle-status.json" in full_auto
    assert "if: always()" in full_auto
    assert "reference_fingerprint:" in full_auto
    assert "--reference-fingerprint" in full_auto
    assert "args+=(--extra-dataset \"$TALEFORGE_OLLAMA_SHELF_DATASET\")" in full_auto
    assert 'REFERENCE_FINGERPRINT: ${{ inputs.reference_fingerprint || \'\' }}' in full_auto
    assert 'fingerprint="$REFERENCE_FINGERPRINT"' in full_auto
    assert 'args+=(--reference-fingerprint "$REFERENCE_FINGERPRINT")' in full_auto
    assert 'run_type == "publication" and outcome == "success" and runner_exit == "0"' in full_auto
    approval = (ROOT / ".github/workflows/approve-reference-pack.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in approval
    assert "confirm_references" in approval
    assert "confirm_scenes" in approval
    assert "GITHUB_ACTOR" in approval
    assert "scripts/approve_reference_pack.py" in approval
    assert "SOURCE_PATH: ${{ inputs.source_path }}" in approval
    assert '--source-path "$SOURCE_PATH"' in approval


def test_training_workflows_remain_independent_from_book_publication():
    train_lora = (ROOT / ".github/workflows/train-lora.yml").read_text(encoding="utf-8")
    train_writer = (ROOT / ".github/workflows/train-writer.yml").read_text(encoding="utf-8")
    for text in (train_lora, train_writer):
        assert "workflow_dispatch:" in text
        assert "schedule:" in text
        assert "cron:" in text
        assert "KAGGLE_USERNAME" in text
        assert "kaggle_runner.py" in text
        assert "--no-wait" in text
    assert "--job train-lora" in train_lora
    assert "--job train-writer" in train_writer
    assert "name: Upload LoRA weights" not in train_lora
    assert "training/characters" in (ROOT / "kaggle/jobs/train-lora/README.md").read_text(encoding="utf-8")


def test_full_auto_workflow_does_not_upload_private_book_content_to_github():
    workflow = (ROOT / ".github/workflows/kaggle-full-auto.yml").read_text(encoding="utf-8")
    assert "kaggle-status.json" in workflow
    assert "output/full-auto" not in workflow
    assert "manuscript.json" not in workflow
    assert "references/" not in workflow
    assert "art/" not in workflow


def test_requirements_keep_the_ci_install_light_and_the_extras_optional():
    lite = (ROOT / "requirements-lite.txt").read_text(encoding="utf-8").lower()
    optional = (ROOT / "requirements-optional.txt").read_text(encoding="utf-8").lower()
    full = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()

    for heavy in ("faiss", "sentence-transformers", "opencv", "kaggle", "matplotlib"):
        assert heavy not in lite
        assert heavy in optional
    assert "-r requirements-lite.txt" in full
    assert "-r requirements-optional.txt" in full
    for required in ("reportlab", "pymupdf", "pillow", "numpy", "defusedxml"):
        assert required in lite
    assert "flask==3.1.3" in lite
    assert "pillow==13.0.0" in lite
    assert "python-dotenv==1.2.5" in lite
    assert "requests==2.33.0" in lite
    dev = (ROOT / "requirements-dev.txt").read_text(encoding="utf-8").lower()
    assert "pytest==9.0.3" in dev
    assert "--ignore-vuln" in (ROOT / "scripts/verify_local.py").read_text(encoding="utf-8")


def test_env_example_documents_the_production_path():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "STRICT_PRODUCTION=true" in text
    assert "LLM_MODEL=gemma4:31b-it-q4_K_M" in text
    assert "PREPRESS_CMYK_ICC=" in text
    assert "PREPRESS_TIC_LIMIT=240" in text
    assert "IMAGE_WORKFLOW=" in text
    assert "IMAGE_IDENTITY_METHOD=" in text
    assert "BARCODE_MODE=kdp_blank" in text
    assert "HF_IMAGE_MODEL_REVISION=" in text
    assert "HF_OUTPUT_HISTORY_REVISION=" in text


def test_verify_upload_reports_complete_tree():
    result = subprocess.run(
        [sys.executable, "scripts/verify_upload.py", "--path", str(ROOT), "--tracked-only"],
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


def test_application_does_not_use_pillow_imagemath_on_untrusted_images():
    for root in (ROOT / "app", ROOT / "scripts"):
        for path in root.rglob("*.py"):
            source = path.read_text(encoding="utf-8")
            forbidden = (
                "from PIL import ImageMath",
                "import PIL.ImageMath",
                "ImageMath.",
            )
            assert not any(token in source for token in forbidden), (
                f"review Pillow ImageMath usage in {path}"
            )



def test_private_production_launcher_uses_single_worker_gunicorn():
    start = (ROOT / "scripts/start_tailscale_ui.sh").read_text(encoding="utf-8")
    watchdog = (ROOT / "scripts/tailscale_watchdog.sh").read_text(encoding="utf-8")
    wsgi = (ROOT / "wsgi.py").read_text(encoding="utf-8")

    for source in (start, watchdog):
        assert "gunicorn" in source
        assert "--workers 1" in source
        assert "--threads 8" in source
        assert "--timeout 0" in source
        assert "wsgi:app" in source
        assert "APP_ENV" in source
    assert 'in {"production", "prod"}' in wsgi


def test_colab_bootstrap_persists_a_private_production_secret_key():
    bootstrap = (ROOT / "scripts/colab_bootstrap.sh").read_text(encoding="utf-8")
    assert "SECRET_KEY_FILE=" in bootstrap
    assert "token_urlsafe(48)" in bootstrap
    assert "chmod 600" in bootstrap
    assert "export SECRET_KEY=" in bootstrap
    assert "TALEFORGE_ACCESS_PIN" in bootstrap


def test_lock_files_satisfy_the_declared_requirements():
    """CI installs the hashed locks, so they must still match the requirement files."""
    import importlib.util
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("check_locks", root / "scripts" / "check_locks.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.check(root) == [
        ("requirements/locks/lite.txt", []),
        ("requirements/locks/dev.txt", []),
    ]


def test_lock_checker_flags_a_requirement_bumped_without_regenerating(tmp_path):
    import importlib.util
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("check_locks", root / "scripts" / "check_locks.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    requirements = tmp_path / "requirements-lite.txt"
    requirements.write_text("Flask==9.9.9\npydantic>=2.10,<3\n", encoding="utf-8")
    lock = tmp_path / "lite.txt"
    lock.write_text(
        "flask==3.1.3 \\\n    --hash=sha256:aa\npydantic==2.11.0 \\\n    --hash=sha256:bb\n",
        encoding="utf-8",
    )

    problems = module.drift(requirements, lock)

    assert any("Flask: lock has 3.1.3" in problem for problem in problems), problems
    assert not any(problem.startswith("pydantic") for problem in problems), problems
