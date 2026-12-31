#!/usr/bin/env python3
"""Push a TaleForge batch job to Kaggle, wait for it, and collect the output.

Credentials come from the environment, never from the command line:

    KAGGLE_USERNAME + KAGGLE_KEY (kaggle>=2.2.5)
    or KAGGLE_API_TOKEN

The repository is uploaded as a private Kaggle dataset, so the kernel does not
need a GitHub token. The optional Hugging Face mirror uses HF_TOKEN.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from hf_revision import resolve_hf_revision  # noqa: E402
DEFAULT_JOB = "full-auto"
INCLUDE_TOP = {
    "app",
    "scripts",
    "assets",
    "training",
    "data",
    "hf_revision.py",
    "requirements.txt",
    "requirements-lite.txt",
    "requirements-dev.txt",
    "requirements-optional.txt",
    "pyproject.toml",
    "README.md",
}
SKIP_PARTS = {
    "__pycache__", ".git", ".pytest_cache", ".ruff_cache", ".venv", "venv",
    "output", "uploads", "secure_data", "vector_store", "instance",
    "kaggle_output", ".mypy_cache", "node_modules",
}


def _redact(text: str) -> str:
    for name in ("KAGGLE_KEY", "HF_TOKEN", "GITHUB_TOKEN", "TAILSCALE_AUTH_KEY", "KAGGLE_API_TOKEN"):
        value = os.getenv(name, "")
        if value:
            text = text.replace(value, "<redacted>")
    return text


def _kaggle_bin() -> str:
    configured = os.getenv("KAGGLE_BIN", "").strip()
    if configured:
        return configured
    found = shutil.which("kaggle")
    if found:
        return found
    local = Path.home() / ".local" / "bin" / "kaggle"
    return str(local) if local.exists() else "kaggle"


def _run(command: List[str], env: Dict[str, str], check: bool = True) -> subprocess.CompletedProcess:
    printable = " ".join(str(part) for part in command)
    print(f"+ {_redact(printable)}", flush=True)
    result = subprocess.run(command, env=env, capture_output=True, text=True)
    if result.stdout.strip():
        print(_redact(result.stdout.strip()), flush=True)
    if result.stderr.strip():
        print(_redact(result.stderr.strip()), file=sys.stderr, flush=True)
    if check and result.returncode != 0:
        raise RuntimeError(f"command failed ({result.returncode}): {printable}")
    return result


def _resolve_username(env: Dict[str, str], username: str, token: str) -> str:
    """Resolve the Kaggle username, including KGAT_ token-only accounts.

    A KGAT_ access token authenticates without a username in kaggle.json, but
    dataset and kernel ids still need the account name. The SDK introspects the
    token and exposes the username after ``authenticate()``.
    """
    if username:
        return username
    if not token:
        return ""
    try:
        from kaggle.api.kaggle_api_extended import KaggleApi

        previous = {name: os.environ.get(name) for name in ("KAGGLE_API_TOKEN", "KAGGLE_USERNAME", "KAGGLE_KEY")}
        try:
            for name, value in previous.items():
                if env.get(name):
                    os.environ[name] = env[name]
                else:
                    os.environ.pop(name, None)
            api = KaggleApi()
            api.authenticate()
            getter = getattr(api, "get_config_value", None)
            resolved = getter("username") if callable(getter) else ""
            resolved = resolved or (getattr(api, "config_values", {}) or {}).get("username", "")
            return str(resolved or "").strip()
        finally:
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
    except Exception as exc:  # noqa: BLE001 - reported by the caller
        raise SystemExit(
            "KAGGLE_USERNAME is required, or provide a valid KAGGLE_API_TOKEN "
            f"whose account can be resolved ({type(exc).__name__})"
        ) from exc


def _credentials() -> tuple[Dict[str, str], str]:
    env = os.environ.copy()
    username = os.getenv("KAGGLE_USERNAME", "").strip()
    key = os.getenv("KAGGLE_KEY", "").strip()
    token = os.getenv("KAGGLE_API_TOKEN", "").strip()
    # Prefer the write-scoped API token even when legacy read-only credentials
    # are also present in the runner environment.
    if token:
        env["KAGGLE_API_TOKEN"] = token
        env.pop("KAGGLE_KEY", None)
    elif username and key:
        if key.startswith("KGAT_"):
            env["KAGGLE_API_TOKEN"] = key
            env.pop("KAGGLE_KEY", None)
        else:
            config_dir = Path(os.getenv("KAGGLE_CONFIG_DIR", str(Path.home() / ".kaggle")))
            config_dir.mkdir(parents=True, exist_ok=True)
            config_file = config_dir / "kaggle.json"
            config_file.write_text(
                json.dumps({"username": username, "key": key}, indent=2), encoding="utf-8"
            )
            config_file.chmod(0o600)
            env["KAGGLE_CONFIG_DIR"] = str(config_dir)
    else:
        raise SystemExit(
            "Missing Kaggle credentials: set KAGGLE_USERNAME + KAGGLE_KEY "
            "or KAGGLE_API_TOKEN in the OpenHands secret store."
        )
    username = _resolve_username(env, username, token or (key if key.startswith("KGAT_") else ""))
    if not username:
        raise SystemExit("KAGGLE_USERNAME could not be resolved from the Kaggle credentials.")
    return env, username


def _included(path: Path) -> bool:
    rel = path.relative_to(ROOT)
    if rel.parts[0] not in INCLUDE_TOP:
        return False
    if any(part in SKIP_PARTS for part in rel.parts):
        return False
    if path.name.startswith(".env"):
        return False
    return path.is_file()


def _zip_repo(target: Path) -> None:
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(ROOT.rglob("*")):
            if _included(path):
                archive.write(path, path.relative_to(ROOT).as_posix())


def _prepare_code_dataset(workdir: Path, dataset_id: str) -> Path:
    folder = workdir / "code-dataset"
    folder.mkdir(parents=True, exist_ok=True)
    _zip_repo(folder / "taleforge-code.zip")
    (folder / "CODE_VERSION").write_text(
        datetime.now(timezone.utc).isoformat(timespec="seconds"),
        encoding="utf-8",
    )
    (folder / "dataset-metadata.json").write_text(
        json.dumps(
            {
                "title": "TaleForge Code",
                "id": dataset_id,
                "licenses": [{"name": "other"}],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return folder


def _wait_for_dataset(env: Dict[str, str], dataset_id: str, timeout: int = 600, poll: int = 5) -> None:
    """Kaggle accepts a kernel before a brand-new dataset finishes indexing."""
    kaggle = _kaggle_bin()
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = _run([kaggle, "datasets", "status", dataset_id], env, check=False)
        if "ready" in status.stdout.lower():
            files = _run(
                [kaggle, "datasets", "files", dataset_id, "--page-size", "200"],
                env,
                check=False,
            )
            if "CODE_VERSION" in files.stdout:
                return
        time.sleep(poll)
    raise TimeoutError(f"Kaggle dataset {dataset_id} did not finish indexing in {timeout}s")


def _token_env(env: Dict[str, str]) -> Optional[Dict[str, str]]:
    """Some accounts expose only a KGAT_ token; let the CLI use it directly."""
    key = os.getenv("KAGGLE_KEY", "").strip()
    if not key or env.get("KAGGLE_API_TOKEN") == key:
        return None
    alt = dict(env)
    alt["KAGGLE_API_TOKEN"] = key
    alt.pop("KAGGLE_USERNAME", None)
    alt.pop("KAGGLE_KEY", None)
    return alt


def _write_dataset(env: Dict[str, str], folder: Path) -> bool:
    kaggle = _kaggle_bin()
    created = _run([kaggle, "datasets", "create", "-p", str(folder)], env, check=False)
    create_output = f"{created.stdout}\n{created.stderr}".lower()
    if created.returncode == 0 and "already in use" not in create_output:
        return True
    versioned = _run(
        [
            kaggle, "datasets", "version", "-p", str(folder),
            "-m", f"TaleForge code {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
        ],
        env,
        check=False,
    )
    version_output = f"{versioned.stdout}\n{versioned.stderr}".lower()
    return versioned.returncode == 0 and "error" not in version_output


def _ensure_code_dataset(env: Dict[str, str], folder: Path) -> None:
    dataset_id = json.loads((folder / "dataset-metadata.json").read_text(encoding="utf-8"))["id"]
    if not _write_dataset(env, folder):
        alt = _token_env(env)
        if alt is not None and _write_dataset(alt, folder):
            env.update(alt)
        else:
            raise RuntimeError(
                "could not create or version the private Kaggle code dataset; "
                "legacy KAGGLE_KEY credentials are read-only for uploads — add a "
                "KAGGLE_API_TOKEN from Kaggle settings and retry"
            )
    _wait_for_dataset(env, dataset_id)
    time.sleep(30)  # let the new dataset version propagate to kernel mounts


def _validate_reference_fingerprint(run_type: str, fingerprint: str) -> str:
    value = str(fingerprint or "").strip().lower()
    if run_type == "publication":
        if len(value) != 64 or any(ch not in "0123456789abcdef" for ch in value):
            raise ValueError("a 64-character SHA-256 human-approved reference fingerprint is required")
    elif value and (len(value) != 64 or any(ch not in "0123456789abcdef" for ch in value)):
        raise ValueError("reference fingerprint must be a 64-character SHA-256 value")
    return value


def _rebase_reference_manifest(manifest: dict, reference_root: Path) -> dict:
    """Resolve portable manifest paths under the mounted private reference dataset."""
    root = reference_root.resolve(strict=True)

    def resolve(raw: object) -> str:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("approved reference manifest contains an empty image path")
        value = raw.strip().replace("\\\\", "/")
        posix = PurePosixPath(value)
        windows = PureWindowsPath(value)
        if (
            "\\x00" in value
            or windows.drive
            or posix.is_absolute()
            or any(part in {"", ".", ".."} for part in posix.parts)
        ):
            raise ValueError("approved reference manifest contains an unsafe relative path")
        candidate = (root / Path(*posix.parts)).resolve(strict=True)
        candidate.relative_to(root)
        if not candidate.is_file():
            raise ValueError("approved reference asset is not a file")
        return str(candidate)

    sheet = manifest.get("sheet") or {}
    if sheet.get("path"):
        sheet["path"] = resolve(sheet["path"])
    for character in manifest.get("characters") or []:
        for view in ("close", "medium", "full"):
            for entry in (character.get("images") or {}).get(view) or []:
                if not isinstance(entry, dict):
                    raise ValueError("approved reference manifest contains a malformed image entry")
                entry["path"] = resolve(entry.get("path"))
    return manifest


def _prepare_approved_reference_dataset(
    env: Dict[str, str],
    workdir: Path,
    username: str,
    repo_id: str,
    fingerprint: str,
) -> tuple[str, str]:
    """Download one private HF approval, verify its hashes, then mount it as a private Kaggle dataset."""
    fingerprint = _validate_reference_fingerprint("publication", fingerprint)
    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        raise RuntimeError("HF_TOKEN is required to retrieve the human-approved reference pack")
    try:
        from huggingface_hub import HfApi, snapshot_download
    except ImportError as exc:
        raise RuntimeError("huggingface_hub is required to retrieve approved references") from exc

    api = HfApi(token=token)
    if not repo_id or repo_id == "auto":
        identity = api.whoami().get("name", "")
        if not identity:
            raise RuntimeError("could not resolve the Hugging Face account for approved references")
        repo_id = f"{identity}/taleforge-references"
    info = api.repo_info(repo_id=repo_id, repo_type="dataset")
    if getattr(info, "private", None) is not True:
        raise RuntimeError("approved reference repository must be private")
    reference_revision = resolve_hf_revision(
        "HF_REFERENCES_DATASET_REVISION",
        repo_id=repo_id,
        repo_type="dataset",
        api=api,
        default=str(getattr(info, "sha", "main") or "main"),
    )

    snapshot = workdir / "approved-reference-snapshot"
    shutil.rmtree(snapshot, ignore_errors=True)
    snapshot_download(
        repo_id=repo_id,
        repo_type="dataset",
        token=token,
        revision=reference_revision,
        local_dir=str(snapshot),
        allow_patterns=[f"approved/{fingerprint}/**"],
    )
    approved_root = snapshot / "approved" / fingerprint
    reference_root = approved_root / "reference_pack"
    manifest_path = reference_root / "reference_manifest.json"
    if not manifest_path.is_file():
        raise RuntimeError("the selected human-approved reference fingerprint was not found in the private HF dataset")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise RuntimeError("approved reference manifest must be a JSON object")
    manifest = _rebase_reference_manifest(manifest, reference_root)

    # Verify both the exact selected digest and every individual asset again
    # after downloading from the private repository.
    from app.services.publication_gate_service import PublicationGateService
    current_fingerprint = PublicationGateService.reference_pack_fingerprint(manifest)
    if current_fingerprint != fingerprint:
        raise RuntimeError("downloaded reference pack does not match the requested human-approved fingerprint")
    approval = manifest.get("approval") or {}
    if approval.get("pack_fingerprint") != fingerprint:
        raise RuntimeError("reference manifest approval fingerprint does not match the requested pack")
    gate = PublicationGateService.reference_approval(manifest)
    if gate.get("passed") is not True:
        raise RuntimeError(f"human-approved reference pack failed verification: {gate.get('reason')}")

    dataset_slug = f"taleforge-approved-ref-{fingerprint[:12]}"
    dataset_id = f"{username}/{dataset_slug}"
    dataset_folder = workdir / "approved-reference-dataset"
    shutil.rmtree(dataset_folder, ignore_errors=True)
    dataset_folder.mkdir(parents=True, exist_ok=True)
    shutil.copytree(reference_root, dataset_folder / "reference_pack")
    for filename in ("scene_probe_report.json",):
        source = approved_root / filename
        if source.is_file():
            shutil.copy2(source, dataset_folder / filename)
    source_art = approved_root / "scene_art"
    if source_art.is_dir():
        shutil.copytree(source_art, dataset_folder / "scene_art")
    (dataset_folder / "REFERENCE_FINGERPRINT").write_text(fingerprint + "\\n", encoding="utf-8")
    (dataset_folder / "CODE_VERSION").write_text(
        f"reference-pack:{fingerprint}\\n",
        encoding="utf-8",
    )
    (dataset_folder / "dataset-metadata.json").write_text(
        json.dumps({
            "title": f"TaleForge approved references {fingerprint[:12]}",
            "id": dataset_id,
            "licenses": [{"name": "other"}],
            "is_private": True,
        }, indent=2),
        encoding="utf-8",
    )
    if not _write_dataset(env, dataset_folder):
        raise RuntimeError("could not create or version the private Kaggle reference dataset")
    _wait_for_dataset(env, dataset_id)
    return dataset_id, dataset_slug


def _prepare_kernel(
    workdir: Path,
    job_dir: Path,
    username: str,
    code_dataset: str,
    secrets_dataset: str,
    gpu: bool,
    extra_datasets: list[str] | None = None,
    story_only: bool = False,
    scene_probe: bool = False,
    exclude_niches: list[str] | None = None,
    approved_reference_fingerprint: str = "",
    approved_reference_dataset: str = "",
) -> tuple[Path, str]:
    metadata = json.loads((job_dir / "kernel-metadata.json").read_text(encoding="utf-8"))
    metadata["id"] = str(metadata["id"]).replace("__KAGGLE_USERNAME__", username)
    metadata["dataset_sources"] = [code_dataset]
    if secrets_dataset:
        metadata["dataset_sources"].append(secrets_dataset)
    for dataset in extra_datasets or []:
        dataset = str(dataset).strip()
        if dataset and dataset not in metadata["dataset_sources"]:
            metadata["dataset_sources"].append(dataset)
    if gpu:
        metadata["enable_gpu"] = True

    stage = workdir / "kernel"
    stage.mkdir(parents=True, exist_ok=True)
    demo = os.getenv("TALEFORGE_KAGGLE_DEMO", "").strip().lower() in ("1", "true", "yes")
    config = {
        "demo": demo,
        "story_only": story_only,
        "scene_probe": scene_probe,
        "exclude_niches": list(exclude_niches or []),
        "hf_references_repo": os.getenv("HF_REFERENCES_REPO", "").strip(),
        "hf_repo_id": os.getenv("HF_REPO_ID", "").strip(),
        "hf_writer_data_repo": os.getenv("HF_WRITER_DATA_REPO", "").strip(),
        "hf_lora_repo": os.getenv("HF_LORA_REPO", "").strip(),
        "hf_writer_lora_repo": os.getenv("HF_WRITER_LORA_REPO", "").strip(),
        "target_characters": os.getenv("TALEFORGE_TARGET_CHARACTERS", "").strip(),
        "approved_reference_fingerprint": approved_reference_fingerprint,
        "approved_reference_dataset": approved_reference_dataset,
    }
    source = (job_dir / "main.py").read_text(encoding="utf-8")
    source = source.replace(
        "JOB_CONFIG = None  # the runner replaces this literal with the per-run config",
        f"JOB_CONFIG = {config!r}",
        1,
    )
    (stage / "main.py").write_text(source, encoding="utf-8")
    (stage / "kernel-metadata.json").write_text(
        json.dumps(metadata, indent=2), encoding="utf-8"
    )
    (stage / "job_config.json").write_text(
        json.dumps(config, indent=2), encoding="utf-8"
    )
    return stage, metadata["id"]


_TRANSIENT_STATUS_MARKERS = (
    "429", "500", "502", "503", "504",
    "TIMED OUT", "TIMEOUT", "CONNECTION", "TEMPORARY FAILURE",
    "COULD NOT RESOLVE", "SERVICE UNAVAILABLE", "RATE LIMIT",
)


def _wait_for_kernel(env: Dict[str, str], kernel_id: str, timeout: int, poll: int) -> None:
    """Poll until the kernel finishes, tolerating transport blips.

    A status line that reports a 5xx, a timeout or a dropped connection says
    nothing about the kernel, so it must not end the wait: a GPU run costs
    minutes and a single flaky poll would throw the result away. A real kernel
    failure, or too many transport failures in a row, still stops the wait.
    """
    kaggle = _kaggle_bin()
    deadline = time.time() + timeout
    transport_failures = 0
    while time.time() < deadline:
        result = _run([kaggle, "kernels", "status", kernel_id], env, check=False)
        text = f"{result.stdout}\n{result.stderr}".upper()
        if "COMPLETE" in text:
            return
        if any(marker in text for marker in _TRANSIENT_STATUS_MARKERS):
            transport_failures += 1
            if transport_failures >= 5:
                raise RuntimeError(
                    f"Kaggle API unreachable while polling kernel {kernel_id} "
                    f"({transport_failures} consecutive transport failures)"
                )
            time.sleep(min(poll * transport_failures, 60))
            continue
        transport_failures = 0
        if "ERROR" in text or "CANCEL" in text or "FAILED" in text:
            raise RuntimeError(f"Kaggle kernel {kernel_id} did not complete successfully")
        time.sleep(poll)
    raise TimeoutError(f"Kaggle kernel {kernel_id} exceeded {timeout} seconds")


def _safe_extract_zip(archive_path: Path, destination: Path) -> None:
    """Extract a ZIP only after validating every path and member type."""
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve(strict=True)
    with zipfile.ZipFile(archive_path) as archive:
        members = archive.infolist()
        if len(members) > 10000:
            raise ValueError("archive contains too many members")
        total_size = sum(member.file_size for member in members)
        if total_size > 8 * 1024 * 1024 * 1024:
            raise ValueError("archive exceeds the 8 GiB extraction limit")

        planned: list[tuple[zipfile.ZipInfo, Path, bool]] = []
        seen: set[str] = set()
        for member in members:
            name = member.filename
            if not name or "\\x00" in name or "\\\\" in name:
                raise ValueError("archive contains an invalid member path")
            normalized = name[:-1] if member.is_dir() and name.endswith("/") else name
            posix = PurePosixPath(normalized)
            windows = PureWindowsPath(normalized)
            parts = normalized.split("/")
            if (
                posix.is_absolute()
                or windows.is_absolute()
                or windows.drive
                or any(part in {"", ".", ".."} for part in parts)
                or normalized.startswith("/")
            ):
                raise ValueError("archive contains an unsafe member path")
            mode = (member.external_attr >> 16) & 0xFFFF
            file_type = stat.S_IFMT(mode)
            if file_type not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise ValueError("archive contains a link or special file")
            target = root.joinpath(*parts)
            resolved_parent = target.parent.resolve()
            try:
                resolved_parent.relative_to(root)
            except ValueError as exc:
                raise ValueError("archive member escapes extraction root") from exc
            try:
                resolved_target = target.resolve(strict=False)
                resolved_target.relative_to(root)
            except (OSError, RuntimeError, ValueError) as exc:
                raise ValueError("archive member escapes extraction root") from exc
            key = str(resolved_target)
            if key in seen:
                raise ValueError("archive contains duplicate member paths")
            seen.add(key)
            planned.append((member, resolved_target, member.is_dir() or stat.S_ISDIR(mode)))

        # Preflight the entire archive before writing any member.
        for member, target, is_dir in planned:
            if is_dir:
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member, "r") as source, target.open("xb") as output:
                shutil.copyfileobj(source, output)


def _download_output(env: Dict[str, str], kernel_id: str, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    _run(
        [
            _kaggle_bin(), "kernels", "output", kernel_id, "-p", str(target),
            "--file-pattern",
            "taleforge-full-auto-output.zip|job_report.json|rejected_manuscript.json|training_report.json|dynamic_few_shot.json|writer_feedback.jsonl|weights/.*",
        ],
        env,
    )
    shutil.rmtree(target / "repo", ignore_errors=True)
    archive = target / "taleforge-full-auto-output.zip"
    if archive.exists():
        _safe_extract_zip(archive, target)
        archive.unlink()


def _load_json_report(path: Path, label: str) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"{label} is missing or unreadable") from exc
    if not isinstance(payload, dict):
        raise RuntimeError(f"{label} must contain a JSON object")
    return payload


def _require_publication_ready(folder: Path) -> dict:
    """Require both the book release gate and the kernel job record to pass."""
    release = folder / "output" / "full-auto" / "release_report.json"
    job = folder / "job_report.json"
    if not release.is_file() or not job.is_file():
        raise RuntimeError("publication evidence is incomplete: release_report.json and job_report.json are required")
    release_payload = _load_json_report(release, "release_report.json")
    job_payload = _load_json_report(job, "job_report.json")
    if release_payload.get("status") != "PASS" or release_payload.get("publication_ready") is not True:
        raise RuntimeError("publication release gate did not pass")
    if (
        job_payload.get("status") != "complete"
        or job_payload.get("run_type") != "publication"
        or job_payload.get("publication_ready") is not True
    ):
        raise RuntimeError("Kaggle job did not confirm a successful publication run")
    return release_payload


def _publication_ready(folder: Path) -> bool:
    try:
        _require_publication_ready(folder)
        return True
    except RuntimeError:
        return False


def _upload_hf(folder: Path, repo_id: str) -> Optional[str]:
    try:
        _require_publication_ready(folder)
    except RuntimeError as exc:
        print(f"HF mirror skipped: {exc}", flush=True)
        return None
    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        print("HF mirror skipped: HF_TOKEN is not set", flush=True)
        return None
    try:
        from huggingface_hub import HfApi
    except Exception as exc:
        print(f"HF mirror skipped: huggingface_hub unavailable ({type(exc).__name__})", flush=True)
        return None

    api = HfApi(token=token)
    if not repo_id or repo_id == "auto":
        user = api.whoami().get("name", "")
        if not user:
            raise RuntimeError("could not determine Hugging Face user")
        repo_id = f"{user}/taleforge-outputs"
    api.create_repo(repo_id=repo_id, repo_type="dataset", private=True, exist_ok=True)
    info = api.repo_info(repo_id=repo_id, repo_type="dataset")
    if getattr(info, "private", None) is not True:
        raise RuntimeError("Hugging Face output repository is not private")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    api.upload_folder(
        folder_path=str(folder),
        repo_id=repo_id,
        repo_type="dataset",
        path_in_repo=f"runs/{stamp}",
    )
    return f"https://huggingface.co/datasets/{repo_id}/tree/main/runs/{stamp}"




def _upload_private_diagnostics(folder: Path, repo_id: str, category: str = "diagnostics") -> Optional[str]:
    """Store probes and failed outputs only in a verified private HF dataset."""
    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        print("HF diagnostics skipped: HF_TOKEN is not set", flush=True)
        return None
    try:
        from huggingface_hub import HfApi
    except Exception as exc:  # noqa: BLE001
        print(f"HF diagnostics skipped: huggingface_hub unavailable ({type(exc).__name__})", flush=True)
        return None
    api = HfApi(token=token)
    if not repo_id or repo_id == "auto":
        user = api.whoami().get("name", "")
        if not user:
            raise RuntimeError("could not determine Hugging Face user for private diagnostics")
        repo_id = f"{user}/taleforge-references"
    api.create_repo(repo_id=repo_id, repo_type="dataset", private=True, exist_ok=True)
    info = api.repo_info(repo_id=repo_id, repo_type="dataset")
    if getattr(info, "private", None) is not True:
        raise RuntimeError("Hugging Face diagnostics repository is not private")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    api.upload_folder(
        folder_path=str(folder),
        repo_id=repo_id,
        repo_type="dataset",
        path_in_repo=f"{category}/{stamp}",
        commit_message=f"TaleForge private {category} evidence",
    )
    return f"https://huggingface.co/datasets/{repo_id}/tree/main/{category}/{stamp}"

def main() -> int:
    parser = argparse.ArgumentParser(description="Run a TaleForge job on Kaggle")
    parser.add_argument("--job", default=DEFAULT_JOB, help="job folder under kaggle/jobs")
    parser.add_argument("--username", default=os.getenv("KAGGLE_USERNAME", ""))
    parser.add_argument("--code-dataset", default="")
    parser.add_argument("--secrets-dataset", default=os.getenv("TALEFORGE_KAGGLE_SECRETS_DATASET", ""))
    parser.add_argument("--extra-dataset", action="append", default=[],
                        help="additional Kaggle dataset source (repeatable), e.g. the Ollama shelf")
    parser.add_argument("--kernel-id", default="")
    parser.add_argument("--gpu", action="store_true", help="request a Kaggle GPU")
    parser.add_argument("--story-only", action="store_true",
                        help="run only market -> idea -> manuscript; no art/PDF/EPUB")
    parser.add_argument("--scene-probe", action="store_true",
                        help="generate and review three probe scenes before a full book")
    parser.add_argument("--exclude-niche", action="append", default=[],
                        help="market trope to skip (repeatable), e.g. moving_house")
    parser.add_argument("--dry-run", action="store_true", help="prepare files without pushing")
    parser.add_argument("--no-wait", action="store_true", help="push and return immediately")
    parser.add_argument(
        "--fetch-only",
        action="store_true",
        help="download an existing --kernel-id output without pushing a code dataset or kernel",
    )
    parser.add_argument("--skip-dataset-upload", action="store_true", help="reuse an existing code dataset")
    parser.add_argument("--workdir", default="", help="keep generated staging files here")
    parser.add_argument("--download-dir", default="kaggle_output")
    parser.add_argument("--hf-repo", default="", help="Hugging Face publication dataset repo id, or auto")
    parser.add_argument("--hf-diagnostics-repo", default=os.getenv("HF_REFERENCES_REPO", "auto"))
    parser.add_argument("--reference-fingerprint", default=os.getenv("TALEFORGE_REFERENCE_FINGERPRINT", ""))
    parser.add_argument("--reference-repo", default=os.getenv("HF_REFERENCES_REPO", ""))
    parser.add_argument("--timeout", type=int, default=21600)
    parser.add_argument("--poll", type=int, default=30)
    args = parser.parse_args()

    if args.no_wait and args.job == "full-auto" and not args.fetch_only:
        raise SystemExit("--no-wait is not allowed for the full-auto book pipeline")

    if args.fetch_only:
        if not args.kernel_id:
            raise SystemExit("--fetch-only requires --kernel-id")
        env, _ = _credentials()
        download = Path(args.download_dir)
        _download_output(env, args.kernel_id, download)
        print(f"downloaded: {download}", flush=True)
        job_path = download / "job_report.json"
        if job_path.exists():
            job_payload = _load_json_report(job_path, "job_report.json")
            run_type = str(job_payload.get("run_type") or "")
            if run_type == "publication":
                _require_publication_ready(download)
                if args.hf_repo:
                    url = _upload_hf(download, args.hf_repo)
                    if url:
                        print(f"huggingface: {url}", flush=True)
            else:
                url = _upload_private_diagnostics(download, args.hf_diagnostics_repo, "probes" if run_type == "scene_probe" else "diagnostics")
                if url:
                    print(f"private evidence: {url}", flush=True)
        return 0

    job_dir = ROOT / "kaggle" / "jobs" / args.job
    if not (job_dir / "kernel-metadata.json").exists():
        raise SystemExit(f"unknown job: {job_dir}")

    username = args.username.strip() or "demo-user"
    code_dataset = args.code_dataset.strip() or f"{username}/taleforge-code"
    workdir = Path(args.workdir) if args.workdir else Path(tempfile.mkdtemp(prefix="taleforge-kaggle-"))
    workdir.mkdir(parents=True, exist_ok=True)

    env: Dict[str, str] = os.environ.copy()
    if not args.dry_run:
        env, username = _credentials()
        code_dataset = args.code_dataset.strip() or f"{username}/taleforge-code"

    code_folder = _prepare_code_dataset(workdir, code_dataset)
    if not args.skip_dataset_upload and not args.dry_run:
        _ensure_code_dataset(env, code_folder)

    if args.hf_repo and args.hf_repo.strip() != "auto":
        os.environ["HF_REPO_ID"] = args.hf_repo.strip()
    exclude_niches = [
        item.strip()
        for value in args.exclude_niche
        for item in value.split(",")
        if item.strip()
    ]
    demo_mode = os.getenv("TALEFORGE_KAGGLE_DEMO", "").strip().lower() in {"1", "true", "yes"}
    requested_run_type = (
        "scene_probe" if args.scene_probe
        else "story_only" if args.story_only
        else "demo" if demo_mode
        else "publication" if args.job == "full-auto"
        else args.job
    )
    reference_fingerprint = _validate_reference_fingerprint(
        requested_run_type, args.reference_fingerprint
    )
    approved_reference_dataset = ""
    if requested_run_type == "publication" and not args.dry_run:
        approved_reference_dataset, reference_slug = _prepare_approved_reference_dataset(
            env,
            workdir,
            username,
            args.reference_repo.strip() or args.hf_diagnostics_repo.strip(),
            reference_fingerprint,
        )
        if approved_reference_dataset not in args.extra_dataset:
            args.extra_dataset.append(approved_reference_dataset)

    stage, kernel_id = _prepare_kernel(
        workdir, job_dir, username, code_dataset, args.secrets_dataset.strip(), args.gpu,
        extra_datasets=args.extra_dataset, story_only=args.story_only,
        scene_probe=args.scene_probe, exclude_niches=exclude_niches,
        approved_reference_fingerprint=reference_fingerprint,
        approved_reference_dataset=approved_reference_dataset,
    )
    if args.kernel_id:
        metadata = json.loads((stage / "kernel-metadata.json").read_text(encoding="utf-8"))
        metadata["id"] = args.kernel_id
        (stage / "kernel-metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        kernel_id = args.kernel_id

    print(f"staging: {workdir}", flush=True)
    print(f"kernel:  {kernel_id}", flush=True)
    print(f"code:    {code_dataset}", flush=True)
    if args.dry_run:
        print("dry-run: files prepared; nothing was pushed", flush=True)
        return 0

    _run([_kaggle_bin(), "kernels", "push", "-p", str(stage)], env)
    if args.no_wait:
        # Kept for non-publication training jobs only. The production workflow
        # must wait for the completed job and inspect its evidence.
        if args.job == "full-auto":
            raise RuntimeError("--no-wait is not allowed for the full-auto book pipeline")
        return 0

    download = Path(args.download_dir)
    run_type = (
        "scene_probe" if args.scene_probe
        else "story_only" if args.story_only
        else "demo" if os.getenv("TALEFORGE_KAGGLE_DEMO", "").strip().lower() in {"1", "true", "yes"}
        else "publication" if args.job == "full-auto"
        else args.job
    )
    try:
        _wait_for_kernel(env, kernel_id, args.timeout, args.poll)
    except RuntimeError:
        try:
            _download_output(env, kernel_id, download)
            print(f"failed output downloaded: {download}", flush=True)
            _upload_private_diagnostics(download, args.hf_diagnostics_repo, "diagnostics")
        except Exception as exc:  # noqa: BLE001 - keep the original kernel failure
            print(f"failed output download warning: {type(exc).__name__}: {exc}", flush=True)
        raise
    _download_output(env, kernel_id, download)
    print(f"downloaded: {download}", flush=True)

    job_path = download / "job_report.json"
    if not job_path.is_file():
        _upload_private_diagnostics(download, args.hf_diagnostics_repo, "diagnostics")
        raise RuntimeError("Kaggle kernel completed without job_report.json")
    job_payload = _load_json_report(job_path, "job_report.json")
    if job_payload.get("run_type") != run_type or job_payload.get("status") != "complete":
        _upload_private_diagnostics(download, args.hf_diagnostics_repo, "diagnostics")
        raise RuntimeError("Kaggle job did not complete successfully for the requested run type")

    if run_type == "publication":
        try:
            _require_publication_ready(download)
        except RuntimeError:
            _upload_private_diagnostics(download, args.hf_diagnostics_repo, "diagnostics")
            raise
        url = _upload_hf(download, args.hf_repo or "auto")
        if url:
            print(f"huggingface: {url}", flush=True)
    else:
        if job_payload.get("publication_ready") is not False:
            _upload_private_diagnostics(download, args.hf_diagnostics_repo, "diagnostics")
            raise RuntimeError("demo, probe and story-only runs must remain non-publishable")
        category = "probes" if run_type == "scene_probe" else "diagnostics"
        url = _upload_private_diagnostics(download, args.hf_diagnostics_repo, category)
        if url:
            print(f"private evidence: {url}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
