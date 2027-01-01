import csv
import hashlib
import importlib.util
import json
import stat
import sys
import zipfile
from pathlib import Path

import pytest

from app.services.kaggle_service import KaggleService
from app.services.market_data_service import MarketDataService

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("kaggle_runner", ROOT / "scripts" / "kaggle_runner.py")
runner = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(runner)

KAGGLE_SYNC_SPEC = importlib.util.spec_from_file_location(
    "kaggle_sync", ROOT / "scripts" / "kaggle_sync.py"
)
kaggle_sync = importlib.util.module_from_spec(KAGGLE_SYNC_SPEC)
assert KAGGLE_SYNC_SPEC.loader is not None
KAGGLE_SYNC_SPEC.loader.exec_module(kaggle_sync)


def test_code_archive_contains_runtime_files_and_no_secrets(tmp_path):
    target = tmp_path / "taleforge-code.zip"
    runner._zip_repo(target)

    with zipfile.ZipFile(target) as archive:
        names = set(archive.namelist())

    assert "app/config.py" in names
    assert "scripts/produce_full_book.py" in names
    assert "hf_revision.py" in names
    assert "assets/fonts/Andika-Regular.ttf" in names
    assert ".env" not in names
    assert not any("__pycache__" in name for name in names)
    assert not any(name.startswith("output/") for name in names)


def test_kernel_metadata_is_rendered_for_the_runner_user(tmp_path):
    job_dir = ROOT / "kaggle" / "jobs" / "full-auto"
    stage, kernel_id = runner._prepare_kernel(
        tmp_path,
        job_dir,
        "tester",
        "tester/taleforge-code",
        "",
        False,
    )

    assert kernel_id == "tester/taleforge-full-auto"
    metadata = json.loads((stage / "kernel-metadata.json").read_text(encoding="utf-8"))
    assert metadata["id"] == kernel_id
    assert metadata["dataset_sources"] == ["tester/taleforge-code"]
    assert metadata["is_private"] is True
    source = (stage / "main.py").read_text(encoding="utf-8")
    assert "JOB_CONFIG = " in source and "'demo': False" in source
    config = json.loads((stage / "job_config.json").read_text(encoding="utf-8"))
    assert config["demo"] is False
    assert config["exclude_niches"] == []


def test_kernel_config_can_skip_a_market_niche(tmp_path):
    job_dir = ROOT / "kaggle" / "jobs" / "full-auto"
    stage, _ = runner._prepare_kernel(
        tmp_path,
        job_dir,
        "tester",
        "tester/taleforge-code",
        "",
        False,
        story_only=True,
        exclude_niches=["moving_house", "bedtime_sleep"],
    )

    config = json.loads((stage / "job_config.json").read_text(encoding="utf-8"))
    assert config["story_only"] is True
    assert config["exclude_niches"] == ["moving_house", "bedtime_sleep"]


def test_download_output_extracts_the_book_archive(tmp_path, monkeypatch):
    archive = tmp_path / "taleforge-full-auto-output.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("output/full-auto/manuscript.json", "{}")

    def fake_run(command, env=None, check=True):
        pattern = command[command.index("--file-pattern") + 1]
        assert "job_report" in pattern
        assert "training_report" in pattern
        assert "weights" in pattern

    monkeypatch.setattr(runner, "_run", fake_run)
    runner._download_output({}, "tester/kernel", tmp_path)
    assert (tmp_path / "output" / "full-auto" / "manuscript.json").exists()
    assert not archive.exists()


def test_kernel_unpack_accepts_an_unzipped_dataset(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "full_auto_kernel", ROOT / "kaggle" / "jobs" / "full-auto" / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    dataset = tmp_path / "input" / "taleforge-code"
    (dataset / "app").mkdir(parents=True)
    (dataset / "scripts").mkdir()
    (dataset / "app" / "config.py").write_text("x", encoding="utf-8")
    monkeypatch.setattr(module, "INPUT", tmp_path / "input")
    monkeypatch.setattr(module, "REPO", tmp_path / "repo")
    module.unpack_code()
    assert (tmp_path / "repo" / "app" / "config.py").exists()


def test_wait_for_dataset_waits_until_the_files_are_visible(monkeypatch):
    calls = []

    class Result:
        returncode = 0
        stderr = ""
        stdout = ""

    def fake_run(command, env=None, check=True):
        calls.append(command)
        result = Result()
        if "status" in command:
            result.stdout = "ready" if len(calls) >= 2 else "processing"
        elif "files" in command:
            result.stdout = "CODE_VERSION 20\ntaleforge-code.zip 100"
        return result

    monkeypatch.setattr(runner, "_run", fake_run)
    monkeypatch.setattr(runner.time, "sleep", lambda _seconds: None)
    runner._wait_for_dataset({}, "tester/taleforge-code", timeout=10, poll=0)
    assert len(calls) == 3


def test_ensure_code_dataset_versions_when_slug_exists(monkeypatch, tmp_path):
    folder = tmp_path / "code-dataset"
    folder.mkdir()
    (folder / "dataset-metadata.json").write_text(
        json.dumps({"id": "tester/taleforge-code"}), encoding="utf-8"
    )
    calls = []

    class Result:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(command, env=None, check=True):
        calls.append(command)
        result = Result()
        if "create" in command:
            result.stderr = "Dataset creation error: the slug is already in use"
        return result

    monkeypatch.setattr(runner, "_run", fake_run)
    monkeypatch.setattr(runner, "_wait_for_dataset", lambda *args, **kwargs: None)
    runner._ensure_code_dataset({}, folder)
    assert any("version" in call for call in calls)


def test_kaggle_service_accepts_api_token(monkeypatch):
    monkeypatch.setenv("KAGGLE_USERNAME", "tester")
    monkeypatch.setenv("KAGGLE_KEY", "KGAT_test-token")
    monkeypatch.setenv("KAGGLE_API_TOKEN", "")
    service = KaggleService()
    assert service.has_env_credentials() is True
    assert service.build_kaggle_config() == ""
    assert service.api_token == "KGAT_test-token"


def test_kaggle_status_uses_the_real_api_import(monkeypatch):
    service = KaggleService()
    monkeypatch.setattr(service, "has_env_credentials", lambda: False)
    monkeypatch.setattr(service, "has_file_credentials", lambda: False)
    monkeypatch.setattr(
        "app.services.kaggle_service.importlib.import_module",
        lambda _name: (_ for _ in ()).throw(ModuleNotFoundError("No module named 'kaggle.api'")),
    )
    status = service.status()
    assert status["package_installed"] is False
    assert status["configured"] is False
    assert "kaggle.api" in status["package_error"]
    assert service.probe(live=False)["import_ok"] is False


def test_kaggle_status_stdout_is_json_even_when_kaggle_prints_a_warning(monkeypatch, capsys):
    monkeypatch.setattr(KaggleService, "status", lambda self: {"configured": True})

    def probe(self, live=True):
        print("Warning: Looks like you're using an outdated `kaggle` version")
        return {"auth_ok": True, "live_ok": True}

    monkeypatch.setattr(KaggleService, "probe", probe)
    monkeypatch.setattr(sys, "argv", ["kaggle_sync.py", "--status"])

    assert kaggle_sync.main() == 0

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["configured"] is True
    assert payload["probe"] == {"auth_ok": True, "live_ok": True}
    assert "outdated" in captured.err


def test_kaggle_intake_rows_reflect_parsed_titles(tmp_path, monkeypatch):
    dataset_dir = tmp_path / "datasets"
    dataset_dir.mkdir()
    downloaded = dataset_dir / "books.csv"
    with downloaded.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["title", "description"])
        writer.writeheader()
        writer.writerows(
            [
                {"title": f"Bedtime Bear {index}", "description": "a sleepy bear"}
                for index in range(5)
            ]
            + [{"title": "", "description": "metadata row without a title"}]
        )

    monkeypatch.setattr(KaggleService, "configured", lambda self: True)
    monkeypatch.setattr(
        KaggleService,
        "download_dataset",
        lambda self, ref, unzip=True: {
            "dataset": ref,
            "target": str(dataset_dir),
            "files": [downloaded.name],
            "rows": 5,
        },
    )

    result = MarketDataService(str(dataset_dir)).sync_from_kaggle(["owner/books"])
    assert result.rows == 5
    assert result.files == [str(downloaded)]
    provenance = json.loads((dataset_dir / "provenance.json").read_text(encoding="utf-8"))
    assert provenance["rows"] == 5


def test_rejected_manuscript_is_recorded_in_production_lessons(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "full_auto_kernel", ROOT / "kaggle" / "jobs" / "full-auto" / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "REPO", tmp_path)
    monkeypatch.setattr(module, "JOB_STARTED", 0.0)
    monkeypatch.setattr(
        "app.services.production_lessons_service.ProductionLessonsService.upload",
        lambda self: False,
    )
    out = tmp_path / "output"
    out.mkdir()
    (out / "rejected_manuscript.json").write_text(
        json.dumps({
            "title": "The Velvet Blanket Voyage",
            "pages": [{"page": 1, "text": "Arlo listens..."}],
            "quality": {
                "warnings": [
                    {"code": "incomplete_sentence", "page": 1, "message": "finish it"}
                ]
            },
            "craft": {"score": 73.0},
        }),
        encoding="utf-8",
    )

    module._record_rejected_story(out, {"write_s": 12.5})

    payload = json.loads((tmp_path / "production_lessons.json").read_text(encoding="utf-8"))
    assert payload["entries"][0]["title"] == "The Velvet Blanket Voyage"
    assert payload["entries"][0]["warning_counts"]["incomplete_sentence"] == 1
    assert payload["entries"][0]["craft_score"] == 73.0


def test_reference_pack_status_rejects_legacy_approved_flag_without_human_attestation(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "full_auto_kernel", ROOT / "kaggle" / "jobs" / "full-auto" / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    out = tmp_path / "out"
    (out / "references").mkdir(parents=True)
    manifest = {
        "approved": True,
        "approval": {
            "all_characters": True,
            "close_medium_full": True,
            "sheet": True,
            "approved_by": "automated-quality-gate",
            "method": "automated-quality-gate",
        },
        "characters": [],
        "sheet": {},
    }
    (out / "references" / "reference_manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )

    approved, reason = module._reference_pack_status(out)
    assert approved is False
    assert "human" in reason.lower()


def test_publication_ready_requires_both_exact_release_and_job_reports(tmp_path):
    report = tmp_path / "output" / "full-auto" / "release_report.json"
    report.parent.mkdir(parents=True)
    job = tmp_path / "job_report.json"
    report.write_text(
        json.dumps({"status": "FAIL", "publication_ready": False}),
        encoding="utf-8",
    )
    job.write_text(
        json.dumps({"status": "failed", "run_type": "publication", "publication_ready": False}),
        encoding="utf-8",
    )
    assert runner._publication_ready(tmp_path) is False

    report.write_text(
        json.dumps({"status": "PASS", "publication_ready": True}),
        encoding="utf-8",
    )
    job.write_text(
        json.dumps({"status": "complete", "run_type": "publication", "publication_ready": True}),
        encoding="utf-8",
    )
    assert runner._publication_ready(tmp_path) is True


def test_hf_upload_is_skipped_when_gate_failed(tmp_path, monkeypatch):
    (tmp_path / "job_report.json").write_text(json.dumps({"publication_ready": False}), encoding="utf-8")
    called = []
    monkeypatch.setattr(runner, "HfApi", lambda **kwargs: called.append(kwargs), raising=False)
    assert runner._upload_hf(tmp_path, "owner/repo") is None
    assert called == []

def test_fetch_only_downloads_without_pushing(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(runner, "_credentials", lambda: ({}, "tester"))
    monkeypatch.setattr(
        runner,
        "_download_output",
        lambda env, kernel_id, target: calls.append((kernel_id, str(target))),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "kaggle_runner.py",
            "--fetch-only",
            "--kernel-id",
            "tester/taleforge-full-auto",
            "--download-dir",
            str(tmp_path),
        ],
    )
    assert runner.main() == 0
    assert calls == [("tester/taleforge-full-auto", str(tmp_path))]



def test_safe_archive_extraction_rejects_parent_and_absolute_paths(tmp_path):
    archive = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("../escaped.txt", "outside")
        bundle.writestr("/absolute.txt", "outside")
    destination = tmp_path / "extracted"

    try:
        runner._safe_extract_zip(archive, destination)
    except (ValueError, RuntimeError):
        pass
    else:
        raise AssertionError("unsafe archive paths must be rejected")

    assert not (tmp_path / "escaped.txt").exists()
    assert not (tmp_path / "absolute.txt").exists()


def test_safe_archive_extraction_rejects_symlink_members(tmp_path):
    archive = tmp_path / "symlink.zip"
    info = zipfile.ZipInfo("escape")
    info.create_system = 3
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(info, "../../outside.txt")

    try:
        runner._safe_extract_zip(archive, tmp_path / "extracted")
    except (ValueError, RuntimeError):
        pass
    else:
        raise AssertionError("symlink members must be rejected")


def test_safe_archive_extraction_keeps_all_members_under_destination(tmp_path):
    archive = tmp_path / "safe.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("output/full-auto/release_report.json", '{"status":"PASS"}')
        bundle.writestr("job_report.json", '{"status":"complete"}')
    destination = tmp_path / "extracted"

    runner._safe_extract_zip(archive, destination)

    assert (destination / "output/full-auto/release_report.json").is_file()
    assert (destination / "job_report.json").is_file()


def test_full_auto_requires_passing_release_and_job_reports(tmp_path):
    release = tmp_path / "output" / "full-auto" / "release_report.json"
    release.parent.mkdir(parents=True)
    release.write_text(
        json.dumps({"status": "PASS", "publication_ready": True}),
        encoding="utf-8",
    )
    job = tmp_path / "job_report.json"
    job.write_text(
        json.dumps({
            "status": "complete",
            "run_type": "publication",
            "publication_ready": True,
        }),
        encoding="utf-8",
    )

    assert runner._require_publication_ready(tmp_path)["publication_ready"] is True

    job.write_text(
        json.dumps({
            "status": "failed",
            "run_type": "publication",
            "publication_ready": True,
        }),
        encoding="utf-8",
    )
    try:
        runner._require_publication_ready(tmp_path)
    except RuntimeError:
        pass
    else:
        raise AssertionError("a failed Kaggle job must not pass the publication gate")


def test_full_auto_rejects_release_report_without_pass_status(tmp_path):
    release = tmp_path / "output" / "full-auto" / "release_report.json"
    release.parent.mkdir(parents=True)
    release.write_text(
        json.dumps({"status": "FAIL", "publication_ready": True}),
        encoding="utf-8",
    )
    (tmp_path / "job_report.json").write_text(
        json.dumps({
            "status": "complete",
            "run_type": "publication",
            "publication_ready": True,
        }),
        encoding="utf-8",
    )

    try:
        runner._require_publication_ready(tmp_path)
    except RuntimeError:
        pass
    else:
        raise AssertionError("publication_ready without status PASS must be rejected")


def test_kaggle_api_token_takes_priority_over_legacy_key(monkeypatch):
    monkeypatch.setenv("KAGGLE_USERNAME", "tester")
    monkeypatch.setenv("KAGGLE_KEY", "legacy-read-only-key")
    monkeypatch.setenv("KAGGLE_API_TOKEN", "KGAT_new-write-token")
    monkeypatch.setattr(
        runner,
        "_resolve_username",
        lambda env, username, token: username or "tester",
    )

    env, username = runner._credentials()

    assert username == "tester"
    assert env["KAGGLE_API_TOKEN"] == "KGAT_new-write-token"
    assert "KAGGLE_KEY" not in env


def test_kernel_zip_unpack_rejects_path_traversal(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "full_auto_kernel", ROOT / "kaggle" / "jobs" / "full-auto" / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    dataset = tmp_path / "input" / "taleforge-code"
    dataset.mkdir(parents=True)
    with zipfile.ZipFile(dataset / "taleforge-code.zip", "w") as bundle:
        bundle.writestr("../escaped.py", "raise SystemExit(0)")
    monkeypatch.setattr(module, "INPUT", tmp_path / "input")
    monkeypatch.setattr(module, "REPO", tmp_path / "repo")

    try:
        module.unpack_code()
    except (ValueError, RuntimeError):
        pass
    else:
        raise AssertionError("kernel bootstrap must reject ZIP path traversal")

    assert not (tmp_path / "escaped.py").exists()


def test_kernel_run_result_classifier_never_marks_failed_publication_complete(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "full_auto_kernel", ROOT / "kaggle" / "jobs" / "full-auto" / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    status, error, publication_ready = module._classify_run_result(
        "publication",
        1,
        {"status": "FAIL", "publication_ready": False},
    )

    assert status == "failed"
    assert error
    assert publication_ready is False


def test_demo_and_scene_probe_are_complete_but_never_publication_ready(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "full_auto_kernel", ROOT / "kaggle" / "jobs" / "full-auto" / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    demo = module._classify_run_result(
        "demo", 0, {"status": "PASS", "publication_ready": False}
    )
    probe = module._classify_run_result(
        "scene_probe", 0, {"status": "PASS", "publication_ready": False}
    )

    assert demo[0] == "complete"
    assert probe[0] == "complete"
    assert demo[2] is False
    assert probe[2] is False



def test_full_auto_publication_requires_a_sha256_reference_fingerprint():
    try:
        runner._validate_reference_fingerprint("publication", "")
    except ValueError as exc:
        assert "fingerprint" in str(exc).lower()
    else:
        raise AssertionError("full publication must require a human-approved reference fingerprint")

    try:
        runner._validate_reference_fingerprint("publication", "not-a-sha")
    except ValueError:
        pass
    else:
        raise AssertionError("malformed reference fingerprints must be rejected")

    assert runner._validate_reference_fingerprint("scene_probe", "") == ""


def test_kernel_config_records_the_exact_approved_reference_dataset(tmp_path):
    job_dir = ROOT / "kaggle" / "jobs" / "full-auto"
    stage, _ = runner._prepare_kernel(
        tmp_path,
        job_dir,
        "tester",
        "tester/taleforge-code",
        "",
        True,
        extra_datasets=["tester/taleforge-approved-ref-abcdef123456"],
        approved_reference_fingerprint="a" * 64,
        approved_reference_dataset="tester/taleforge-approved-ref-abcdef123456",
    )

    config = json.loads((stage / "job_config.json").read_text(encoding="utf-8"))
    metadata = json.loads((stage / "kernel-metadata.json").read_text(encoding="utf-8"))
    assert config["approved_reference_fingerprint"] == "a" * 64
    assert config["approved_reference_dataset"] == "tester/taleforge-approved-ref-abcdef123456"
    assert "tester/taleforge-approved-ref-abcdef123456" in metadata["dataset_sources"]


def test_kernel_refuses_publication_when_approved_reference_pack_is_missing(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "full_auto_kernel", ROOT / "kaggle" / "jobs" / "full-auto" / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "INPUT", tmp_path / "input")
    monkeypatch.setenv("TALEFORGE_REFERENCE_FINGERPRINT", "a" * 64)
    monkeypatch.setenv("TALEFORGE_APPROVED_REFERENCE_DATASET", "tester/taleforge-approved-ref-abcdef123456")

    try:
        module.discover_approved_reference_pack()
    except (RuntimeError, FileNotFoundError, ValueError):
        pass
    else:
        raise AssertionError("publication must fail before generation when no approved reference pack is mounted")



def _load_full_auto_kernel():
    spec = importlib.util.spec_from_file_location(
        "full_auto_kernel_scene_attestation",
        ROOT / "kaggle" / "jobs" / "full-auto" / "main.py",
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _write_approved_probe_bundle(tmp_path):
    reference_root = tmp_path / "reference_pack"
    reference_root.mkdir()
    approval_root = tmp_path
    scene_art = approval_root / "scene_art"
    scene_art.mkdir()
    reviews = []
    approved_reviews = []
    for page in (1, 2, 8):
        image = scene_art / f"page_{page:03d}.png"
        image.write_bytes(f"scene-{page}".encode("utf-8"))
        digest = hashlib.sha256(image.read_bytes()).hexdigest()
        reviews.append({
            "page": page,
            "passed": True,
            "image": f"scene_art/{image.name}",
            "image_sha256": digest,
        })
        approved_reviews.append({
            "page": page,
            "filename": image.name,
            "sha256": digest,
        })
    report = {
        "status": "PASS",
        "failures": 0,
        "pages": [1, 2, 8],
        "reviews": reviews,
    }
    report_path = approval_root / "scene_probe_report.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    manifest = {
        "approval": {
            "scene_probe_sha256": hashlib.sha256(report_path.read_bytes()).hexdigest(),
            "scene_probe_reviews": approved_reviews,
        }
    }
    (reference_root / "reference_manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    return reference_root, report_path, scene_art


def test_kernel_verifies_scene_probe_report_and_three_exact_scene_digests(tmp_path):
    module = _load_full_auto_kernel()
    reference_root, report_path, scene_art = _write_approved_probe_bundle(tmp_path)

    verified = module._verify_approved_scene_probe(reference_root)

    assert verified["status"] == "PASS"
    assert len(verified["reviews"]) == 3


def test_kernel_rejects_scene_probe_report_changed_after_human_approval(tmp_path):
    module = _load_full_auto_kernel()
    reference_root, report_path, scene_art = _write_approved_probe_bundle(tmp_path)
    report_path.write_text(report_path.read_text(encoding="utf-8") + " ", encoding="utf-8")

    try:
        module._verify_approved_scene_probe(reference_root)
    except RuntimeError as exc:
        assert "scene probe" in str(exc).lower()
    else:
        raise AssertionError("changed scene-probe report must invalidate human approval")


def test_kernel_rejects_scene_probe_image_changed_after_human_approval(tmp_path):
    module = _load_full_auto_kernel()
    reference_root, report_path, scene_art = _write_approved_probe_bundle(tmp_path)
    image = scene_art / "page_002.png"
    image.write_bytes(b"changed-after-approval")

    try:
        module._verify_approved_scene_probe(reference_root)
    except RuntimeError as exc:
        assert "scene" in str(exc).lower() or "image" in str(exc).lower()
    else:
        raise AssertionError("changed probe images must invalidate human approval")


# --- transport behaviour while polling -------------------------------------

class _Completed:
    def __init__(self, stdout: str = "", stderr: str = "", returncode: int = 0) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


def _status_script(monkeypatch, outputs):
    """Feed _wait_for_kernel a fixed sequence of status lines."""
    seen = {"calls": 0}

    def fake_run(command, env=None, check=True):
        index = min(seen["calls"], len(outputs) - 1)
        seen["calls"] += 1
        return _Completed(stdout=outputs[index])

    monkeypatch.setattr(runner, "_run", fake_run)
    monkeypatch.setattr(runner, "_kaggle_bin", lambda: "kaggle")
    monkeypatch.setattr(runner.time, "sleep", lambda _seconds: None)
    return seen


def test_a_transient_status_error_does_not_abandon_a_running_kernel(monkeypatch):
    seen = _status_script(monkeypatch, [
        "503 Service Unavailable",
        "429 Too Many Requests",
        "KernelWorkerStatus.RUNNING",
        "KernelWorkerStatus.COMPLETE",
    ])

    runner._wait_for_kernel({}, "user/book", timeout=600, poll=1)

    assert seen["calls"] == 4


def test_persistent_transport_failures_stop_the_wait(monkeypatch):
    _status_script(monkeypatch, ["503 Service Unavailable"])

    with pytest.raises(RuntimeError, match="unreachable"):
        runner._wait_for_kernel({}, "user/book", timeout=600, poll=1)


def test_a_kernel_error_stops_the_wait_immediately(monkeypatch):
    seen = _status_script(monkeypatch, ["KernelWorkerStatus.ERROR"])

    with pytest.raises(RuntimeError, match="did not complete successfully"):
        runner._wait_for_kernel({}, "user/book", timeout=600, poll=1)
    assert seen["calls"] == 1


def test_a_cancelled_kernel_stops_the_wait(monkeypatch):
    _status_script(monkeypatch, ["KernelWorkerStatus.CANCEL_ACKNOWLEDGED"])

    with pytest.raises(RuntimeError):
        runner._wait_for_kernel({}, "user/book", timeout=600, poll=1)


def test_the_wait_times_out(monkeypatch):
    _status_script(monkeypatch, ["KernelWorkerStatus.RUNNING"])
    clock = {"now": 0.0}
    monkeypatch.setattr(runner.time, "time", lambda: clock["now"])

    def tick(_seconds):
        clock["now"] += 300

    monkeypatch.setattr(runner.time, "sleep", tick)

    with pytest.raises(TimeoutError):
        runner._wait_for_kernel({}, "user/book", timeout=900, poll=1)


# --- the per-run kernel config --------------------------------------------

def _stage(tmp_path, **kwargs):
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    (job_dir / "main.py").write_text(
        "JOB_CONFIG = None  # the runner replaces this literal with the per-run config\n",
        encoding="utf-8",
    )
    (job_dir / "kernel-metadata.json").write_text(
        json.dumps({"id": "user/book", "title": "t", "code_file": "main.py", "language": "python"}),
        encoding="utf-8",
    )
    stage, kernel_id = runner._prepare_kernel(
        tmp_path / "work", job_dir, "user", "user/code", "user/secrets", True, **kwargs
    )
    return stage, kernel_id


def test_job_config_for_a_publication_run_carries_the_approval(tmp_path, monkeypatch):
    monkeypatch.delenv("TALEFORGE_KAGGLE_DEMO", raising=False)
    fingerprint = "a" * 64
    stage, _ = _stage(
        tmp_path,
        approved_reference_fingerprint=fingerprint,
        approved_reference_dataset="user/refs",
    )

    config = json.loads((stage / "job_config.json").read_text(encoding="utf-8"))

    assert config["demo"] is False
    assert config["story_only"] is False
    assert config["scene_probe"] is False
    assert config["approved_reference_fingerprint"] == fingerprint
    assert config["approved_reference_dataset"] == "user/refs"
    source = (stage / "main.py").read_text(encoding="utf-8")
    assert "JOB_CONFIG = None" not in source


def test_job_config_for_a_demo_run_is_marked_demo(tmp_path, monkeypatch):
    monkeypatch.setenv("TALEFORGE_KAGGLE_DEMO", "1")

    stage, _ = _stage(tmp_path)

    config = json.loads((stage / "job_config.json").read_text(encoding="utf-8"))
    assert config["demo"] is True
    assert config["scene_probe"] is False


def test_job_config_for_a_scene_probe_is_marked_probe(tmp_path, monkeypatch):
    monkeypatch.delenv("TALEFORGE_KAGGLE_DEMO", raising=False)

    stage, _ = _stage(tmp_path, scene_probe=True)

    config = json.loads((stage / "job_config.json").read_text(encoding="utf-8"))
    assert config["scene_probe"] is True
    assert config["demo"] is False


def test_job_config_records_excluded_niches(tmp_path, monkeypatch):
    monkeypatch.delenv("TALEFORGE_KAGGLE_DEMO", raising=False)

    stage, _ = _stage(tmp_path, exclude_niches=["puzzle", "coloring"])

    config = json.loads((stage / "job_config.json").read_text(encoding="utf-8"))
    assert config["exclude_niches"] == ["puzzle", "coloring"]


def test_publication_requires_a_sha256_fingerprint():
    with pytest.raises(ValueError, match="64-character"):
        runner._validate_reference_fingerprint("publication", "")
    assert runner._validate_reference_fingerprint("demo", "") == ""
