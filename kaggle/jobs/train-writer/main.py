"""Kaggle job: staged self-training for the Gemma writer.

Stage 1 (1-29 real repairs) activates dynamic few-shot examples immediately.
Stage 2 (30-99) trains a light 4-bit QLoRA on real repairs plus curated
high-craft examples. Stage 3 (100+) trains on real repairs only.

The job never replaces the live Ollama model.  It writes an evaluation-gated
promotion record; promotion is a separate, explicit step.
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
from collections import Counter
from pathlib import Path, PurePosixPath, PureWindowsPath

WORK = Path("/kaggle/working")
INPUT = Path("/kaggle/input")
REPO = WORK / "repo"
WEIGHTS = WORK / "weights"
REPORT = WORK / "training_report.json"
DATA = WORK / "writer_feedback.jsonl"
STAGE1 = WORK / "dynamic_few_shot.json"
JOB_CONFIG = None  # the runner replaces this literal with the per-run config


def log(message: str) -> None:
    print(f"[taleforge-writer] {message}", flush=True)


def run(command: list[str], cwd: Path | None = None, check: bool = True) -> int:
    log("$ " + " ".join(str(part) for part in command))
    result = subprocess.run(command, cwd=str(cwd) if cwd else None, check=False)
    if check and result.returncode != 0:
        raise RuntimeError(f"command failed ({result.returncode}): {' '.join(command)}")
    return result.returncode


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
    for key in ("hf_writer_data_repo", "hf_writer_lora_repo"):
        if payload.get(key):
            os.environ.setdefault(key.upper(), str(payload[key]))


def load_attached_secrets() -> None:
    for secrets_file in sorted(INPUT.glob("*/secrets.json")):
        try:
            payload = json.loads(secrets_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(payload, dict):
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
        raise FileNotFoundError("taleforge-code.zip was not attached to this kernel")
    REPO.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, REPO, dirs_exist_ok=True)
    log(f"copied {source} into {REPO}")


def install_deps() -> None:
    run([sys.executable, "-m", "pip", "install", "-q", "-r", "requirements-lite.txt"], cwd=REPO)
    run(
        [
            sys.executable, "-m", "pip", "install", "-q",
            "huggingface_hub>=0.26,<1", "datasets", "trl", "peft",
            "accelerate", "bitsandbytes",
        ],
        cwd=REPO,
    )
    try:
        run([sys.executable, "-m", "pip", "install", "-q", "unsloth"], cwd=REPO)
    except Exception as exc:  # noqa: BLE001 - stage 1 still works without Unsloth
        log(f"unsloth install warning: {type(exc).__name__}: {exc}")


def download_feedback() -> None:
    token = os.getenv("HF_TOKEN", "").strip()
    repo = os.getenv("HF_WRITER_DATA_REPO", "auto").strip() or "auto"
    if token:
        try:
            from huggingface_hub import HfApi, hf_hub_download

            api = HfApi(token=token)
            if repo == "auto":
                user = str(api.whoami().get("name") or "").strip()
                if not user:
                    raise RuntimeError("could not determine Hugging Face user for writer feedback")
                repo = f"{user}/taleforge-writer-data"
            local = hf_hub_download(
                repo_id=repo,
                filename="writer_feedback.jsonl",
                repo_type="dataset",
                token=token,
            )
            DATA.write_bytes(Path(local).read_bytes())
            log(f"downloaded writer feedback from {repo}")
            return
        except Exception as exc:  # noqa: BLE001 - fall back to the code snapshot
            log(f"HF feedback download unavailable: {type(exc).__name__}: {exc}")
    bundled = REPO / "data" / "writer_feedback.jsonl"
    if bundled.exists():
        DATA.write_bytes(bundled.read_bytes())
        log(f"using bundled writer feedback: {bundled}")
    else:
        DATA.write_text("", encoding="utf-8")
        log("no writer feedback found; stage 1 will wait for the first repairs")


def load_records() -> list[dict]:
    records = []
    for line in DATA.read_text(encoding="utf-8").splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict) or not item.get("approved", True):
            continue
        if all(str(item.get(key, "")).strip() for key in ("system", "user", "assistant")):
            records.append(item)
    return records


def write_stage1(records: list[dict]) -> dict:
    issues = Counter()
    for item in records:
        for issue in item.get("issues") or []:
            issues[str(issue)] += 1
    examples = []
    seen = set()
    for item in reversed(records):
        assistant = str(item.get("assistant", "")).strip()
        if assistant in seen:
            continue
        seen.add(assistant)
        examples.append(
            {
                "system": str(item.get("system", "")).strip(),
                "user": str(item.get("user", "")).strip(),
                "assistant": assistant,
                "page": item.get("page"),
                "book": item.get("book"),
            }
        )
        if len(examples) >= 8:
            break
    payload = {
        "schema": "taleforge.writer_few_shot.v1",
        "stage": 1,
        "records": len(records),
        "examples": list(reversed(examples)),
        "top_issues": [{"issue": key, "count": value} for key, value in issues.most_common(12)],
    }
    STAGE1.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def train_stage(records: list[dict], stage: int) -> dict:
    if not WEIGHTS.exists():
        WEIGHTS.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable,
        "scripts/train_writer_lora.py",
        "--data", str(DATA),
        "--out", str(WEIGHTS / f"writer-stage{stage}"),
        "--stage", str(stage),
    ]
    if stage == 2:
        command += [
            "--standard-examples",
            str(REPO / "data" / "writer_standard_examples.jsonl"),
        ]
    code = run(command, cwd=REPO, check=False)
    weights = sorted(WEIGHTS.rglob("*.safetensors"))
    return {
        "stage": stage,
        "exit_code": code,
        "weights": [str(path.relative_to(WEIGHTS)) for path in weights],
    }


def _repo_target(api, env_name: str, default: str) -> str:
    repo = os.getenv(env_name, "").strip() or "auto"
    if repo != "auto":
        return repo
    user = api.whoami().get("name", "")
    if not user:
        raise RuntimeError("could not determine Hugging Face user")
    return f"{user}/{default}"


def upload_results() -> dict:
    """Upload the stage-1 selection and any adapter weights from the kernel."""
    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        return {"uploaded": False, "reason": "HF_TOKEN is not set"}
    try:
        from huggingface_hub import HfApi

        api = HfApi(token=token)
        uploaded: dict = {}
        if STAGE1.exists():
            repo = _repo_target(api, "HF_WRITER_DATA_REPO", "taleforge-writer-data")
            api.create_repo(repo_id=repo, repo_type="dataset", private=True, exist_ok=True)
            api.upload_file(
                path_or_fileobj=str(STAGE1),
                path_in_repo="dynamic_few_shot.json",
                repo_id=repo,
                repo_type="dataset",
                commit_message="TaleForge dynamic few-shot selection",
            )
            uploaded["dynamic_few_shot"] = f"https://huggingface.co/datasets/{repo}"
        weights = sorted(WEIGHTS.rglob("*.safetensors"))
        if weights:
            repo = _repo_target(api, "HF_WRITER_LORA_REPO", "taleforge-writer-loras")
            api.create_repo(repo_id=repo, repo_type="model", private=True, exist_ok=True)
            api.upload_folder(
                folder_path=str(WEIGHTS),
                repo_id=repo,
                repo_type="model",
                commit_message="TaleForge writer adapter update",
            )
            uploaded["weights"] = f"https://huggingface.co/{repo}"
        return {"uploaded": bool(uploaded), **uploaded}
    except Exception as exc:  # noqa: BLE001 - upload must not hide a valid stage result
        return {"uploaded": False, "reason": f"{type(exc).__name__}: {exc}"}


def main() -> int:
    started = time.time()
    status = "failed"
    error = ""
    upload: dict = {}
    report: dict = {}
    try:
        load_job_config()
        load_attached_secrets()
        unpack_code()
        install_deps()
        download_feedback()
        records = load_records()
        count = len(records)
        if count < 30:
            report = {
                "status": "stage1_dynamic_few_shot",
                "stage": 1,
                "records": count,
                "few_shot": write_stage1(records),
                "promotion": {
                    "promoted": False,
                    "reason": "stage 1 uses prompt injection, not a new model",
                },
            }
            status = "complete"
        else:
            stage = 2 if count < 100 else 3
            result = train_stage(records, stage)
            report = {
                "status": "trained" if result["exit_code"] == 0 else "training_failed",
                "stage": stage,
                "records": count,
                "training": result,
                "promotion": {
                    "promoted": False,
                    "reason": "evaluation gate has not approved this adapter; live Ollama model unchanged",
                },
            }
            status = "complete" if result["exit_code"] == 0 else "failed"
        upload = upload_results()
    except Exception as exc:  # noqa: BLE001 - Kaggle needs a readable report
        error = f"{type(exc).__name__}: {exc}"
        log(error)
    finally:
        payload = {
            "status": status,
            "error": error,
            "seconds": round(time.time() - started, 1),
            "records": len(load_records()) if DATA.exists() else 0,
            "upload": upload,
            **report,
        }
        REPORT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        log(f"report: {REPORT}")
    return 0 if status == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
