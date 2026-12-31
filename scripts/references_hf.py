#!/usr/bin/env python3
"""Mirror the approved character reference pack to a private Hugging Face dataset.

    HF_TOKEN=... python scripts/references_hf.py upload \
      --manifest output/full-auto/references/reference_manifest.json

    HF_TOKEN=... python scripts/references_hf.py download \
      --repo youssine/taleforge-references --out training/characters

The training job reads ``training/characters/<slug>/`` so the weekly LoRA run
uses the same approved views as the book that produced them.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _resolve_hf_revision(*args, **kwargs):
    """Load the shared resolver after establishing the script import root."""
    from hf_revision import resolve_hf_revision

    return resolve_hf_revision(*args, **kwargs)


def _api(token: str):
    try:
        from huggingface_hub import HfApi
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"huggingface_hub is unavailable: {type(exc).__name__}: {exc}")
    return HfApi(token=token)


def _character_slugs(payload: dict) -> set[str]:
    slugs: set[str] = set()
    for item in payload.get("characters") or []:
        if isinstance(item, dict):
            slug = str(item.get("slug") or "").strip()
            if slug:
                slugs.add(slug)
    return slugs


def _select_pack_files(files: list[str], folder: str, slugs: set[str]) -> list[str]:
    """Keep the selected character folders and pack-level metadata only."""
    selected: list[str] = []
    prefix = folder.rstrip("/") + "/" if folder else ""
    for name in files:
        if not name.startswith(prefix):
            continue
        relative = name[len(prefix):]
        top = relative.split("/", 1)[0]
        if slugs and "/" in relative and top not in slugs:
            continue
        selected.append(name)
    return selected


def _repo_id(api, repo: str) -> str:
    repo = (repo or "").strip()
    if repo and repo != "auto":
        return repo
    user = api.whoami().get("name", "")
    if not user:
        raise SystemExit("could not determine the Hugging Face user")
    return f"{user}/taleforge-references"


def upload(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest)
    if not manifest_path.exists():
        raise SystemExit(f"manifest not found: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if args.require_approved and not manifest.get("approved"):
        raise SystemExit("reference pack is not approved; refusing to publish it")
    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        raise SystemExit("HF_TOKEN is required")
    api = _api(token)
    repo = _repo_id(api, args.repo)
    api.create_repo(repo_id=repo, repo_type="dataset", private=True, exist_ok=True)
    api.upload_folder(
        folder_path=str(manifest_path.parent),
        repo_id=repo,
        repo_type="dataset",
        path_in_repo=args.path_in_repo,
        commit_message=args.message,
    )
    print(f"uploaded reference pack: https://huggingface.co/datasets/{repo}")
    return 0


def download(args: argparse.Namespace) -> int:
    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        raise SystemExit("HF_TOKEN is required")
    api = _api(token)
    repo = _repo_id(api, args.repo)
    revision = _resolve_hf_revision(
        "HF_REFERENCES_REVISION", repo_id=repo, repo_type="dataset", api=api
    )
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    try:
        from huggingface_hub import snapshot_download
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"huggingface_hub is unavailable: {type(exc).__name__}: {exc}")
    snapshot_download(
        repo_id=repo,
        repo_type="dataset",
        local_dir=str(out),
        token=token,
        revision=revision,
        allow_patterns=args.allow_patterns or None,
    )
    print(f"downloaded reference pack: {out}")
    return 0


def download_latest(args: argparse.Namespace) -> int:
    """Pull the newest approved reference pack out of a full-auto output repo."""
    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        raise SystemExit("HF_TOKEN is required")
    api = _api(token)
    repo = (args.repo or "").strip()
    if not repo or repo == "auto":
        user = api.whoami().get("name", "")
        if not user:
            raise SystemExit("could not determine the Hugging Face user")
        repo = os.getenv("HF_REFERENCES_REPO", "").strip() or f"{user}/taleforge-references"
    revision = _resolve_hf_revision(
        "HF_REFERENCES_REVISION", repo_id=repo, repo_type="dataset", api=api
    )
    files = api.list_repo_files(repo_id=repo, repo_type="dataset", revision=revision)
    manifests = sorted(name for name in files if name.endswith("reference_manifest.json"))
    if not manifests:
        raise SystemExit(f"no reference_manifest.json found in {repo}")
    try:
        from huggingface_hub import hf_hub_download
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"huggingface_hub is unavailable: {type(exc).__name__}: {exc}")

    chosen = ""
    payload: dict = {}
    for manifest_name in reversed(manifests):
        local = hf_hub_download(
            repo_id=repo,
            filename=manifest_name,
            repo_type="dataset",
            token=token,
            revision=revision,
        )
        try:
            candidate = json.loads(Path(local).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not args.require_approved or candidate.get("approved"):
            chosen = manifest_name
            payload = candidate
            break
    if not chosen:
        raise SystemExit("no approved reference pack found")

    folder = chosen.rsplit("/", 1)[0]
    slugs = _character_slugs(payload)
    requested = {
        item.strip().lower()
        for item in str(getattr(args, "characters", "") or "").split(",")
        if item.strip()
    }
    if requested:
        slugs = {slug for slug in slugs if slug.lower() in requested}
        if not slugs:
            raise SystemExit("none of the requested characters exist in the approved reference pack")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    if slugs:
        for child in out.iterdir():
            if child.is_dir() and child.name not in slugs:
                shutil.rmtree(child)
    selected = _select_pack_files(files, folder, slugs)
    prefix = folder.rstrip("/") + "/" if folder else ""
    for name in selected:
        local = hf_hub_download(
            repo_id=repo,
            filename=name,
            repo_type="dataset",
            token=token,
            revision=revision,
        )
        relative = name[len(prefix):]
        target = out / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(Path(local).read_bytes())
    print(
        f"downloaded approved references from {repo}/{folder} into {out} "
        f"({len(selected)} files, characters: {', '.join(sorted(slugs)) or 'all'})"
    )
    return 0


def download_style(args: argparse.Namespace) -> int:
    """Pull the art from the newest publication-ready run for style LoRA training."""
    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        raise SystemExit("HF_TOKEN is required")
    api = _api(token)
    repo = (args.repo or "").strip()
    if not repo or repo == "auto":
        user = api.whoami().get("name", "")
        if not user:
            raise SystemExit("could not determine the Hugging Face user")
        repo = os.getenv("HF_REPO_ID", "").strip() or f"{user}/taleforge-outputs"
    revision = _resolve_hf_revision(
        "HF_OUTPUT_HISTORY_REVISION", repo_id=repo, repo_type="dataset", api=api
    )
    files = api.list_repo_files(repo_id=repo, repo_type="dataset", revision=revision)
    reports = sorted(
        name for name in files
        if name.endswith("/release_report.json")
    )
    if not reports:
        print(f"no publication-ready run found in {repo}")
        return 0
    try:
        from huggingface_hub import hf_hub_download
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"huggingface_hub is unavailable: {type(exc).__name__}: {exc}")
    chosen = ""
    prefix = ""
    for report_name in reversed(reports):
        local = hf_hub_download(
            repo_id=repo,
            filename=report_name,
            repo_type="dataset",
            token=token,
            revision=revision,
        )
        try:
            payload = json.loads(Path(local).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if payload.get("publication_ready") is True:
            chosen = report_name
            prefix = report_name.rsplit("/", 1)[0]
            break
    if not chosen:
        print(f"no publication-ready run found in {repo}")
        return 0
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    wanted = [
        name for name in files
        if name == chosen
        or name == f"{prefix}/scene_prompts.json"
        or name == f"{prefix}/manuscript.json"
        or name.startswith(f"{prefix}/art/")
    ]
    for name in wanted:
        local = hf_hub_download(
            repo_id=repo,
            filename=name,
            repo_type="dataset",
            token=token,
            revision=revision,
        )
        relative = name[len(prefix) + 1:]
        target = out / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(Path(local).read_bytes())
    print(f"downloaded approved style scenes from {repo}/{prefix} into {out}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Upload/download approved references")
    sub = parser.add_subparsers(dest="command", required=True)

    up = sub.add_parser("upload")
    up.add_argument("--manifest", required=True)
    up.add_argument("--repo", default="auto")
    up.add_argument("--path-in-repo", default="latest")
    up.add_argument("--message", default="TaleForge approved character references")
    up.add_argument("--allow-unapproved", dest="require_approved", action="store_false", default=True)
    up.set_defaults(func=upload)

    down = sub.add_parser("download")
    down.add_argument("--repo", default="auto")
    down.add_argument("--out", default="training/characters")
    down.add_argument("--allow-patterns", nargs="*", default=None)
    down.set_defaults(func=download)

    latest = sub.add_parser("download-latest")
    latest.add_argument("--repo", default="auto")
    latest.add_argument("--out", default="training/characters")
    latest.add_argument("--characters", default="",
                        help="comma-separated slugs to keep (default: every character in the pack)")
    latest.add_argument("--allow-unapproved", dest="require_approved", action="store_false", default=True)
    latest.set_defaults(func=download_latest)

    style = sub.add_parser("download-style")
    style.add_argument("--repo", default="auto")
    style.add_argument("--out", default="training/style_raw")
    style.set_defaults(func=download_style)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
