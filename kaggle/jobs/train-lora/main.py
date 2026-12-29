"""Kaggle GPU job: self-train hero-character SDXL LoRAs.

The repository (including ``training/characters/``) is attached as a private
Kaggle dataset. The job prepares every character package, trains when a GPU and
Kohya sd-scripts are available, and writes ``training_report.json``. The GitHub
workflow uploads the resulting weights to a private Hugging Face model repo.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import time
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath

WORK = Path("/kaggle/working")
INPUT = Path("/kaggle/input")
REPO = WORK / "repo"
WEIGHTS = WORK / "weights"
REPORT = WORK / "training_report.json"
JOB_CONFIG = None  # the runner replaces this literal with the per-run config
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def log(message: str) -> None:
    print(f"[taleforge-lora] {message}", flush=True)


def run(command: list[str], cwd: Path | None = None, check: bool = True) -> int:
    log("$ " + " ".join(str(part) for part in command))
    result = subprocess.run(command, cwd=str(cwd) if cwd else None, check=False)
    if check and result.returncode != 0:
        raise RuntimeError(f"command failed ({result.returncode}): {' '.join(command)}")
    return result.returncode


def load_attached_secrets() -> None:
    for secrets_file in sorted(INPUT.glob("*/secrets.json")):
        try:
            payload = json.loads(secrets_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        for key, value in payload.items():
            if isinstance(key, str) and isinstance(value, str):
                os.environ.setdefault(key, value)
        log(f"loaded optional secrets from {secrets_file.parent.name}")


def _find_code_root() -> Path | None:
    for app in sorted(INPUT.rglob("app")):
        if app.is_dir() and (app.parent / "scripts").is_dir():
            return app.parent
    return None


def _safe_extract_zip(archive_path: Path, destination: Path) -> None:
    """Extract the private code archive without permitting ZIP path traversal."""
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve(strict=True)
    with zipfile.ZipFile(archive_path) as archive:
        members = archive.infolist()
        if len(members) > 10000:
            raise ValueError("code archive contains too many members")
        if sum(item.file_size for item in members) > 8 * 1024 * 1024 * 1024:
            raise ValueError("code archive exceeds the 8 GiB extraction limit")

        planned = []
        seen = set()
        for member in members:
            name = member.filename
            if not name or chr(0) in name or chr(92) in name:
                raise ValueError("code archive contains an invalid member path")
            if name.startswith("/"):
                raise ValueError("code archive contains an absolute path")
            normalized = name[:-1] if member.is_dir() and name.endswith("/") else name
            posix = PurePosixPath(normalized)
            windows = PureWindowsPath(normalized)
            parts = normalized.split("/")
            if (
                posix.is_absolute()
                or windows.is_absolute()
                or windows.drive
                or any(part in {"", ".", ".."} for part in parts)
            ):
                raise ValueError("code archive contains an unsafe member path")
            mode = (member.external_attr >> 16) & 0xFFFF
            file_type = stat.S_IFMT(mode)
            if file_type not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise ValueError("code archive contains a link or special file")
            target = root.joinpath(*parts)
            try:
                resolved = target.resolve(strict=False)
                resolved.relative_to(root)
            except (OSError, RuntimeError, ValueError) as exc:
                raise ValueError("code archive member escapes extraction root") from exc
            key = str(resolved)
            if key in seen:
                raise ValueError("code archive contains duplicate paths")
            seen.add(key)
            planned.append((member, resolved, member.is_dir() or stat.S_ISDIR(mode)))

        for member, target, is_dir in planned:
            if is_dir:
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member, "r") as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)


def unpack_code() -> None:
    candidates = sorted(INPUT.glob("*/taleforge-code.zip"))
    if not candidates:
        candidates = sorted(INPUT.glob("*/*.zip"))
    if candidates:
        REPO.mkdir(parents=True, exist_ok=True)
        _safe_extract_zip(candidates[0], REPO)
        log(f"unpacked {candidates[0].name} into {REPO}")
        return
    source = _find_code_root()
    if source is None:
        raise FileNotFoundError(
            "taleforge-code.zip or an unzipped code dataset was not attached to this kernel"
        )
    REPO.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, REPO, dirs_exist_ok=True)
    log(f"copied {source} into {REPO}")


def install_python_deps() -> None:
    run([sys.executable, "-m", "pip", "install", "-q", "-r", "requirements-lite.txt"], cwd=REPO)
    run([sys.executable, "-m", "pip", "install", "-q", "huggingface_hub>=0.26,<1"])


def gpu_available() -> bool:
    try:
        import torch

        return bool(torch.cuda.is_available())
    except Exception:
        return False


def install_sd_scripts() -> Path:
    dest = WORK / "sd-scripts"
    if not dest.exists():
        run(
            ["git", "clone", "--depth", "1", "https://github.com/kohya-ss/sd-scripts.git", str(dest)]
        )
    run([sys.executable, "-m", "pip", "install", "-q", "-r", str(dest / "requirements.txt")], check=False)
    run(
        [
            sys.executable, "-m", "pip", "install", "-q",
            "accelerate", "transformers", "diffusers", "safetensors", "bitsandbytes",
            "ftfy", "sentencepiece", "protobuf",
        ],
        check=False,
    )
    script = dest / "sdxl_train_network.py"
    if not script.exists():
        raise FileNotFoundError(f"Kohya trainer not found: {script}")
    return script


def load_job_config() -> None:
    payload = JOB_CONFIG
    if not isinstance(payload, dict):
        path = Path(__file__).with_name("job_config.json")
        if not path.exists():
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
    if not isinstance(payload, dict):
        return
    if payload.get("hf_lora_repo"):
        os.environ.setdefault("HF_LORA_REPO", str(payload["hf_lora_repo"]))
    if payload.get("target_characters"):
        os.environ.setdefault("TALEFORGE_TARGET_CHARACTERS", str(payload["target_characters"]))


def discover_characters() -> list[tuple[Path, int]]:
    root = REPO / "training" / "characters"
    if not root.exists():
        return []
    wanted = {
        item.strip().lower()
        for item in os.getenv("TALEFORGE_TARGET_CHARACTERS", "").split(",")
        if item.strip()
    }
    manifest = {}
    manifest_path = root / "reference_manifest.json"
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            manifest = {}
    approved = {
        str(item.get("slug") or item.get("name", "")).lower()
        for item in manifest.get("characters") or []
        if item.get("approved", True)
    }
    manifest_approved = bool(manifest.get("approved", True))
    characters: list[tuple[Path, int]] = []
    for folder in sorted(root.iterdir()):
        if not folder.is_dir():
            continue
        if wanted and folder.name.lower() not in wanted:
            continue
        if manifest_approved and approved and folder.name.lower() not in approved:
            log(f"skip {folder.name}: not approved in reference_manifest.json")
            continue
        images = [
            path for path in folder.iterdir()
            if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
        ]
        if images:
            characters.append((folder, len(images)))
    return characters


def discover_style() -> Path | None:
    root = REPO / "training" / "style"
    if not root.exists():
        return None
    images = [
        path for path in root.iterdir()
        if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
    ]
    return root if len(images) >= 8 else None


def train_one(folder: Path, execute: bool, kohya: Path | None, style: bool = False) -> dict:
    slug = "style" if style else folder.name
    output = WORK / slug
    command = [
        sys.executable,
        "scripts/train_character_lora.py",
        "--images", str(folder),
        "--character", "TaleForge Style" if style else slug,
        "--out", str(output),
        "--lora-dir", str(WEIGHTS),
    ]
    if style:
        command += ["--style", "--trigger", "taleforge_style_v1", "--min-images", "8"]
    if execute and kohya is not None:
        command += ["--execute", "--kohya-script", str(kohya)]
    else:
        command += ["--prepare-only"]
    code = run(command, cwd=REPO, check=False)
    return {
        "kind": "style" if style else "character",
        "character": slug,
        "output": str(output),
        "exit_code": code,
        "executed": bool(execute and kohya is not None and code == 0),
    }


def upload_training_report(report_path: Path) -> dict:
    token = os.getenv("HF_TOKEN", "").strip()
    if not token or not report_path.exists():
        return {"uploaded": False, "reason": "HF_TOKEN or report missing"}
    try:
        from huggingface_hub import HfApi

        api = HfApi(token=token)
        repo = os.getenv("HF_LORA_REPO", "").strip() or "auto"
        if repo == "auto":
            user = api.whoami().get("name", "")
            repo = f"{user}/taleforge-loras" if user else ""
        if not repo:
            return {"uploaded": False, "reason": "could not determine Hugging Face repo"}
        api.create_repo(repo_id=repo, repo_type="model", private=True, exist_ok=True)
        api.upload_file(
            path_or_fileobj=str(report_path),
            path_in_repo="reports/latest_training_report.json",
            repo_id=repo,
            repo_type="model",
            commit_message="TaleForge self-training report",
        )
        return {"uploaded": True, "repo": repo}
    except Exception as exc:  # noqa: BLE001 - report upload must not fail training
        return {"uploaded": False, "reason": f"{type(exc).__name__}: {exc}"}


def upload_weights() -> dict:
    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        return {"uploaded": False, "reason": "HF_TOKEN is not set"}
    weights = sorted(WEIGHTS.glob("*.safetensors"))
    if not weights:
        return {"uploaded": False, "reason": "no LoRA weights were produced"}
    try:
        from huggingface_hub import HfApi

        api = HfApi(token=token)
        repo = os.getenv("HF_LORA_REPO", "").strip() or "auto"
        if repo == "auto":
            user = api.whoami().get("name", "")
            if not user:
                return {"uploaded": False, "reason": "could not determine Hugging Face user"}
            repo = f"{user}/taleforge-loras"
        api.create_repo(repo_id=repo, repo_type="model", private=True, exist_ok=True)
        api.upload_folder(
            folder_path=str(WEIGHTS),
            repo_id=repo,
            repo_type="model",
            path_in_repo="",
            commit_message="TaleForge LoRA self-training update",
        )
        return {"uploaded": True, "repo": repo, "url": f"https://huggingface.co/{repo}"}
    except Exception as exc:  # noqa: BLE001 - reported, never fatal for the job
        return {"uploaded": False, "reason": f"{type(exc).__name__}: {exc}"}


def main() -> int:
    started = time.time()
    status = "failed"
    error = ""
    characters: list[tuple[Path, int]] = []
    style_folder: Path | None = None
    style_result: dict = {}
    results: list[dict] = []
    upload: dict = {}
    try:
        load_job_config()
        load_attached_secrets()
        unpack_code()
        install_python_deps()
        characters = discover_characters()
        style_folder = discover_style()
        execute = os.getenv("TRAIN_LORA_EXECUTE", "1").lower() not in ("0", "false", "no")
        execute = execute and gpu_available()
        kohya = None
        if execute:
            try:
                kohya = install_sd_scripts()
            except Exception as exc:  # noqa: BLE001 - prepare-only is still useful
                log(f"sd-scripts unavailable, preparing packages only: {type(exc).__name__}: {exc}")
                execute = False
        for folder, count in characters:
            try:
                result = train_one(folder, execute, kohya)
                result["images"] = count
                results.append(result)
            except Exception as exc:  # noqa: BLE001 - one character must not stop the rest
                results.append({
                    "character": folder.name,
                    "images": count,
                    "error": f"{type(exc).__name__}: {exc}",
                })
        if style_folder is not None:
            try:
                style_result = train_one(style_folder, execute, kohya, style=True)
                style_result["images"] = len([
                    path for path in style_folder.iterdir()
                    if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
                ])
                results.append(style_result)
            except Exception as exc:  # noqa: BLE001 - character training must still run
                style_result = {
                    "kind": "style",
                    "character": "style",
                    "error": f"{type(exc).__name__}: {exc}",
                }
                results.append(style_result)
        upload = upload_weights()
        if not characters and style_folder is None:
            status = "skipped"
        elif all(item.get("exit_code") == 0 for item in results):
            status = "complete"
    except Exception as exc:  # noqa: BLE001 - Kaggle needs a readable failure report
        error = f"{type(exc).__name__}: {exc}"
        log(error)
    finally:
        payload = {
            "status": status,
            "error": error,
            "seconds": round(time.time() - started, 1),
            "gpu": gpu_available(),
            "characters": [{"folder": folder.name, "images": count} for folder, count in characters],
            "style": (
                {
                    "folder": str(style_folder),
                    "images": style_result.get("images"),
                    "result": style_result,
                }
                if style_folder is not None
                else None
            ),
            "results": results,
            "weights": sorted(path.name for path in WEIGHTS.glob("*.safetensors")),
            "upload": upload,
        }
        REPORT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        upload_report = upload_training_report(REPORT)
        if upload_report.get("uploaded"):
            payload["upload"]["report"] = upload_report
            REPORT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        log(f"report: {REPORT}")
    return 0 if status in ("complete", "skipped") else 1


if __name__ == "__main__":
    raise SystemExit(main())
