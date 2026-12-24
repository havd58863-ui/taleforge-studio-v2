"""Upload trained LoRA weights to a private Hugging Face model repository.

    HF_TOKEN=... python scripts/upload_lora.py --path kaggle_output/weights
    HF_TOKEN=... python scripts/upload_lora.py --path weights --repo user/taleforge-loras

The repository is created as a private model repo when it does not exist.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Upload LoRA weights to Hugging Face")
    parser.add_argument("--path", required=True, help="folder containing .safetensors weights")
    parser.add_argument("--repo", default="", help="model repo id, or 'auto' (default)")
    parser.add_argument("--path-in-repo", default="", help="subfolder inside the model repo")
    parser.add_argument("--message", default="TaleForge LoRA self-training update")
    parser.add_argument("--public", action="store_true", help="create a public repo (default: private)")
    args = parser.parse_args()

    folder = Path(args.path)
    if not folder.exists():
        raise SystemExit(f"path not found: {folder}")
    weights = sorted(folder.rglob("*.safetensors"))
    if not weights:
        raise SystemExit(f"no .safetensors weights found in {folder}")

    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        raise SystemExit("HF_TOKEN is required")
    try:
        from huggingface_hub import HfApi
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"huggingface_hub is unavailable: {type(exc).__name__}: {exc}")

    api = HfApi(token=token)
    repo = args.repo.strip() or os.getenv("HF_LORA_REPO", "").strip() or "auto"
    if repo == "auto":
        user = api.whoami().get("name", "")
        if not user:
            raise SystemExit("could not determine the Hugging Face user")
        repo = f"{user}/taleforge-loras"

    api.create_repo(
        repo_id=repo,
        repo_type="model",
        private=not args.public,
        exist_ok=True,
    )
    api.upload_folder(
        folder_path=str(folder),
        repo_id=repo,
        repo_type="model",
        path_in_repo=args.path_in_repo,
        commit_message=args.message,
    )
    print(f"uploaded {len(weights)} weight(s): https://huggingface.co/{repo}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
