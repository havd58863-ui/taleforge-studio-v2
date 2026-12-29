#!/usr/bin/env python3
"""Approve a generated reference pack only after an explicit human scene/art review.

This command is normally run by the approve-reference-pack GitHub Actions workflow.
It never treats automated scores as human approval and never uploads to a public repository.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Dict

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.services.publication_gate_service import PublicationGateService  # noqa: E402
from hf_revision import resolve_hf_revision  # noqa: E402


def _safe_source_path(value: str) -> str:
    normalized = value.strip().strip("/")
    posix = PurePosixPath(normalized)
    windows = PureWindowsPath(normalized)
    if (
        not normalized
        or posix.is_absolute()
        or windows.is_absolute()
        or windows.drive
        or any(part in {"", ".", ".."} for part in normalized.split("/"))
        or "\\\\" in normalized
        or "\\x00" in normalized
    ):
        raise ValueError("source path must be a safe relative Hugging Face dataset path")
    return normalized


def _resolve_asset_path(raw_path: object, root: Path, anchor: str) -> Path:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("reference manifest contains an empty asset path")
    raw = raw_path.strip().replace("\\\\", "/")
    candidate_path = Path(raw)

    # A path that already exists under the extracted root is preferred.
    if not candidate_path.is_absolute():
        if any(part in {"", ".", ".."} for part in PurePosixPath(raw).parts):
            raise ValueError("reference asset path contains traversal")
        candidates = [root / PurePosixPath(raw)]
    else:
        candidates = []
        parts = list(PurePosixPath(raw).parts)
        anchor_indices = [i for i, part in enumerate(parts) if part.lower() == anchor.lower()]
        if anchor_indices:
            relative_parts = parts[anchor_indices[-1] + 1:]
            if relative_parts and all(part not in {"", ".", ".."} for part in relative_parts):
                candidates.append(root.joinpath(*relative_parts))
        candidates.extend(root.rglob(candidate_path.name))

    resolved_matches = []
    for candidate in candidates:
        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(root)
            if resolved.is_file() and resolved not in resolved_matches:
                resolved_matches.append(resolved)
        except (OSError, RuntimeError, ValueError):
            continue
    if len(resolved_matches) != 1:
        raise ValueError(f"reference asset could not be resolved uniquely inside {root.name}")
    return resolved_matches[0]


def rebase_reference_manifest(manifest: Dict[str, Any], reference_root: Path) -> Dict[str, Any]:
    """Resolve all reference assets under one root; reject symlinks and missing files."""
    root = reference_root.resolve(strict=True)
    sheet = manifest.get("sheet") or {}
    if sheet.get("path"):
        sheet["path"] = str(_resolve_asset_path(sheet["path"], root, "references"))

    characters = manifest.get("characters") or []
    for character in characters:
        images = character.get("images") or {}
        for view in ("close", "medium", "full"):
            for entry in images.get(view) or []:
                if not isinstance(entry, dict):
                    raise ValueError("reference manifest contains a malformed image entry")
                if entry.get("path"):
                    entry["path"] = str(_resolve_asset_path(entry["path"], root, "references"))
    return manifest


def _resolve_probe_image(raw_path: object, probe_root: Path) -> Path:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("scene probe report has a missing image path")
    raw = raw_path.strip().replace("\\\\", "/")
    candidate = Path(raw)
    if not candidate.is_absolute():
        if any(part in {"", ".", ".."} for part in PurePosixPath(raw).parts):
            raise ValueError("scene probe image path contains traversal")
        candidate = probe_root / PurePosixPath(raw)
    else:
        parts = list(PurePosixPath(raw).parts)
        art_indices = [index for index, part in enumerate(parts) if part.lower() == "art"]
        if art_indices:
            relative_parts = parts[art_indices[-1] + 1:]
            if relative_parts and all(part not in {"", ".", ".."} for part in relative_parts):
                candidate = probe_root / "art" / Path(*relative_parts)
    resolved = candidate.resolve(strict=True)
    resolved.relative_to(probe_root.resolve(strict=True))
    if not resolved.is_file():
        raise ValueError("scene probe image is not a file")
    return resolved


def approve_reference_pack(
    manifest_path: Path,
    scene_probe_path: Path,
    *,
    reviewer: str,
    confirm_references: bool,
    confirm_scenes: bool,
) -> Dict[str, Any]:
    """Create a human attestation for one immutable set of reference and probe images."""
    reviewer = reviewer.strip()
    if not confirm_references or not confirm_scenes:
        raise ValueError("both human visual review confirmations are required")
    if not reviewer or reviewer.lower() in {"system", "bot", "automated-quality-gate"}:
        raise ValueError("a named human reviewer is required")
    manifest_path = Path(manifest_path).resolve(strict=True)
    probe_path = Path(scene_probe_path).resolve(strict=True)
    root = manifest_path.parent.resolve(strict=True)
    probe_root = probe_path.parent.resolve(strict=True)

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        probe = json.loads(probe_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("reference manifest or scene probe report is unreadable") from exc
    if not isinstance(manifest, dict) or not isinstance(probe, dict):
        raise ValueError("reference manifest and scene probe report must be JSON objects")

    reviews = probe.get("reviews") or []
    if (
        probe.get("status") != "PASS"
        or probe.get("failures") != 0
        or len(reviews) != 3
        or not all(isinstance(item, dict) and item.get("passed") is True for item in reviews)
    ):
        raise ValueError("scene probe must contain exactly three passing reviews")

    reviewed_scenes = []
    for review in reviews:
        image_path = _resolve_probe_image(review.get("image"), probe_root)
        digest = hashlib.sha256(image_path.read_bytes()).hexdigest()
        recorded = str(review.get("image_sha256") or "")
        if not re.fullmatch(r"[0-9a-f]{64}", recorded) or recorded != digest:
            raise ValueError("scene probe image changed after the automated review")
        reviewed_scenes.append({
            "page": int(review.get("page") or 0),
            "sha256": digest,
            "filename": image_path.name,
        })
    if len({item["page"] for item in reviewed_scenes}) != 3:
        raise ValueError("scene probe pages must be distinct")
    if len({item["sha256"] for item in reviewed_scenes}) != 3:
        raise ValueError("scene probe requires three distinct passing scene images")

    approval = manifest.get("approval") or {}
    if approval.get("automated_checks_passed") is not True:
        raise ValueError("automated reference quality checks did not all pass")
    manifest = rebase_reference_manifest(manifest, root)
    manifest["approved"] = True
    manifest["approval"] = {
        "requested": True,
        "status": "human_approved",
        "method": "manual_visual_review",
        "approved_by": reviewer,
        "approved_at": datetime.now(timezone.utc).isoformat(),
        "pack_fingerprint": "",
        "scene_probe_sha256": hashlib.sha256(
            json.dumps(probe, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest(),
        "scene_probe_reviews": sorted(reviewed_scenes, key=lambda item: item["page"]),
        "automated_checks_passed": True,
        "checks": approval.get("checks") or {},
    }
    fingerprint = PublicationGateService.reference_pack_fingerprint(manifest)
    manifest["approval"]["pack_fingerprint"] = fingerprint

    result = PublicationGateService.reference_approval(manifest)
    if result.get("passed") is not True:
        raise ValueError(f"reference pack still fails the publication approval gate: {result.get('reason')}")

    # Save portable relative paths; the Kaggle runner re-resolves them against the
    # mounted private dataset and validates the same fingerprint before generation.
    persisted = copy.deepcopy(manifest)
    sheet = persisted.get("sheet") or {}
    if sheet.get("path"):
        sheet["path"] = Path(sheet["path"]).resolve(strict=True).relative_to(root).as_posix()
    for character in persisted.get("characters") or []:
        for view in ("close", "medium", "full"):
            for entry in (character.get("images") or {}).get(view) or []:
                entry["path"] = Path(entry["path"]).resolve(strict=True).relative_to(root).as_posix()
    manifest_path.write_text(
        json.dumps(persisted, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return manifest


def _approve_and_upload(args: argparse.Namespace) -> tuple[str, str]:
    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        raise RuntimeError("HF_TOKEN is required; add it as a GitHub Actions secret")
    repo_id = args.repo.strip() or os.getenv("HF_REFERENCES_REPO", "auto").strip()

    try:
        from huggingface_hub import HfApi, snapshot_download
    except ImportError as exc:
        raise RuntimeError("huggingface_hub is required for private reference approval") from exc

    source_path = _safe_source_path(args.source_path)
    api = HfApi(token=token)
    if not repo_id or repo_id == "auto":
        identity = api.whoami().get("name", "")
        if not identity:
            raise RuntimeError("could not resolve the Hugging Face account for the private reference dataset")
        repo_id = f"{identity}/taleforge-references"
    info = api.repo_info(repo_id=repo_id, repo_type="dataset")
    if getattr(info, "private", None) is not True:
        raise RuntimeError("reference source dataset must be private")
    revision = resolve_hf_revision(
        "HF_REFERENCES_SOURCE_REVISION",
        repo_id=repo_id,
        repo_type="dataset",
        api=api,
    )

    with tempfile.TemporaryDirectory(prefix="taleforge-reference-approval-") as temporary:
        snapshot_root = Path(temporary) / "snapshot"
        snapshot_download(
            repo_id=repo_id,
            repo_type="dataset",
            revision=revision,
            token=token,
            local_dir=str(snapshot_root),
            allow_patterns=[f"{source_path}/**"],
        )
        source_root = snapshot_root / source_path
        reference_root = source_root / "output" / "full-auto" / "references"
        manifest_path = reference_root / "reference_manifest.json"
        probe_path = source_root / "output" / "full-auto" / "scene_probe_report.json"
        if not manifest_path.is_file() or not probe_path.is_file():
            raise RuntimeError("selected private probe path lacks reference_manifest.json or scene_probe_report.json")

        approved = approve_reference_pack(
            manifest_path,
            probe_path,
            reviewer=args.reviewer,
            confirm_references=args.confirm_references,
            confirm_scenes=args.confirm_scenes,
        )
        persisted_approval = json.loads(manifest_path.read_text(encoding="utf-8"))
        persisted_approval.setdefault("approval", {})["source_hf_repo_id"] = repo_id
        persisted_approval["approval"]["source_hf_revision"] = revision
        manifest_path.write_text(
            json.dumps(persisted_approval, ensure_ascii=False, indent=2) + "\\n",
            encoding="utf-8",
        )
        fingerprint = approved["approval"]["pack_fingerprint"]

        stage = Path(temporary) / "approved-pack"
        reference_target = stage / "reference_pack"
        shutil.copytree(reference_root, reference_target)
        shutil.copy2(probe_path, stage / "scene_probe_report.json")

        scene_art = stage / "scene_art"
        scene_art.mkdir(parents=True, exist_ok=True)
        report = json.loads((stage / "scene_probe_report.json").read_text(encoding="utf-8"))
        for review in report.get("reviews") or []:
            source_image = _resolve_probe_image(
                review.get("image"),
                (source_root / "output" / "full-auto").resolve(strict=True),
            )
            target_image = scene_art / source_image.name
            shutil.copy2(source_image, target_image)

        api.create_repo(repo_id=repo_id, repo_type="dataset", private=True, exist_ok=True)
        if getattr(api.repo_info(repo_id=repo_id, repo_type="dataset"), "private", None) is not True:
            raise RuntimeError("reference target dataset is not private")
        api.upload_folder(
            folder_path=str(stage),
            repo_id=repo_id,
            repo_type="dataset",
            path_in_repo=f"approved/{fingerprint}",
            commit_message=f"Human-approved TaleForge reference pack {fingerprint[:12]}",
        )
        return f"https://huggingface.co/datasets/{repo_id}/tree/main/approved/{fingerprint}", fingerprint


def main() -> int:
    parser = argparse.ArgumentParser(description="Human-approve one TaleForge reference and scene-probe pack")
    parser.add_argument("--source-path", required=True, help="private HF path, e.g. probes/<stamp>")
    parser.add_argument("--repo", default=os.getenv("HF_REFERENCES_REPO", "auto"))
    parser.add_argument("--reviewer", required=True, help="GitHub actor confirming the human visual review")
    parser.add_argument("--confirm-references", action="store_true", help="confirm all character reference views were inspected")
    parser.add_argument("--confirm-scenes", action="store_true", help="confirm all three reviewed scene images were inspected")
    args = parser.parse_args()
    if not args.confirm_references or not args.confirm_scenes:
        parser.error("both --confirm-references and --confirm-scenes are required")
    url, fingerprint = _approve_and_upload(args)
    print(f"Approved private reference pack: {url}", flush=True)
    print(f"Human-approved reference fingerprint: {fingerprint}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
