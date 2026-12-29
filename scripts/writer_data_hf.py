#!/usr/bin/env python3
"""Mirror and inspect the writer feedback JSONL used by train-writer.

    HF_TOKEN=... python scripts/writer_data_hf.py upload \
      --file data/writer_feedback.jsonl --repo auto

    python scripts/writer_data_hf.py summary --file data/writer_feedback.jsonl
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _resolve_hf_revision(*args, **kwargs):
    """Load the shared resolver after establishing the script import root."""
    from hf_revision import resolve_hf_revision

    return resolve_hf_revision(*args, **kwargs)


def _resolve_repo_id(api, repo: str) -> str:
    """Resolve the authenticated user's private writer-data dataset."""
    value = (repo or "").strip()
    if value and value != "auto":
        return value
    user = str(api.whoami().get("name") or "").strip()
    if not user:
        raise SystemExit("could not determine Hugging Face user for writer data")
    return f"{user}/taleforge-writer-data"


DEFAULT_REPO = os.getenv("HF_WRITER_DATA_REPO", "auto").strip() or "auto"


def _load(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and item.get("approved", True):
            records.append(item)
    return records


def _summary(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    issues = Counter()
    for record in records:
        for issue in record.get("issues") or []:
            issues[str(issue)] += 1
    return {
        "records": len(records),
        "pages": len({record.get("page") for record in records if record.get("page")}),
        "books": sorted({str(record.get("book")) for record in records if record.get("book")}),
        "top_issues": [{"issue": key, "count": value} for key, value in issues.most_common(10)],
    }


def upload(args: argparse.Namespace) -> int:
    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        raise SystemExit("HF_TOKEN is required")
    path = Path(args.file)
    if not path.exists():
        raise SystemExit(f"file not found: {path}")
    from huggingface_hub import HfApi, hf_hub_download

    api = HfApi(token=token)
    api = HfApi(token=token)
    repo = _resolve_repo_id(api, args.repo or DEFAULT_REPO)
    api.create_repo(repo_id=repo, repo_type="dataset", private=True, exist_ok=True)
    if args.raw:
        api.upload_file(
            path_or_fileobj=str(path),
            path_in_repo=args.path_in_repo or path.name,
            repo_id=repo,
            repo_type="dataset",
            commit_message="TaleForge writer data update",
        )
        print(f"uploaded {path} to {repo}/{args.path_in_repo or path.name}")
        return 0
    revision = _resolve_hf_revision(
        "HF_WRITER_DATA_REVISION", repo_id=repo, repo_type="dataset", api=api
    )
    remote: List[Dict[str, Any]] = []
    try:
        cached = hf_hub_download(
            repo_id=repo,
            filename=args.path_in_repo or "writer_feedback.jsonl",
            repo_type="dataset",
            token=token,
            revision=revision,
        )
        for line in Path(cached).read_text(encoding="utf-8").splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                remote.append(item)
    except Exception:  # noqa: BLE001 - first upload has no remote file
        remote = []
    merged: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for item in [*remote, *_load(path)]:
        key = json.dumps(item, ensure_ascii=False, sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        merged.append(item)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".jsonl", delete=False) as handle:
        for item in merged:
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")
        merged_path = Path(handle.name)
    try:
        api.upload_file(
            path_or_fileobj=str(merged_path),
            path_in_repo=args.path_in_repo or "writer_feedback.jsonl",
            repo_id=repo,
            repo_type="dataset",
            commit_message="TaleForge writer feedback update",
        )
    finally:
        merged_path.unlink(missing_ok=True)
    print(f"uploaded {len(merged)} records to {repo}/{args.path_in_repo or 'writer_feedback.jsonl'}")
    return 0


def download(args: argparse.Namespace) -> int:
    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        raise SystemExit("HF_TOKEN is required")
    from huggingface_hub import HfApi, hf_hub_download

    api = HfApi(token=token)
    repo = _resolve_repo_id(api, args.repo or DEFAULT_REPO)
    revision = _resolve_hf_revision(
        "HF_WRITER_DATA_REVISION", repo_id=repo, repo_type="dataset", api=api
    )
    target = Path(args.out)
    target.parent.mkdir(parents=True, exist_ok=True)
    local = hf_hub_download(
        repo_id=repo,
        filename="writer_feedback.jsonl",
        repo_type="dataset",
        token=token,
        revision=revision,
    )
    target.write_bytes(Path(local).read_bytes())
    print(f"downloaded {target}")
    return 0


def summary(args: argparse.Namespace) -> int:
    payload = _summary(_load(Path(args.file)))
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="TaleForge writer data mirror")
    sub = parser.add_subparsers(dest="command", required=True)
    up = sub.add_parser("upload")
    up.add_argument("--file", default="data/writer_feedback.jsonl")
    up.add_argument("--repo", default=DEFAULT_REPO)
    up.add_argument("--path-in-repo", default="writer_feedback.jsonl")
    up.add_argument("--raw", action="store_true",
                    help="upload the file as-is instead of merging JSONL records")
    up.set_defaults(func=upload)
    down = sub.add_parser("download")
    down.add_argument("--out", default="data/writer_feedback.jsonl")
    down.add_argument("--repo", default=DEFAULT_REPO)
    down.set_defaults(func=download)
    info = sub.add_parser("summary")
    info.add_argument("--file", default="data/writer_feedback.jsonl")
    info.set_defaults(func=summary)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
