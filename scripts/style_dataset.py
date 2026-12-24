#!/usr/bin/env python3
"""Build a style-LoRA dataset from visually approved scene art.

    python scripts/style_dataset.py \
      --report training/style_raw/release_report.json \
      --art-dir training/style_raw/art \
      --out training/style

Only images explicitly marked ``passed: true`` in the publication gate are
copied. A failed or missing gate produces no dataset, so style training cannot
learn from rejected art.
"""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Build a style LoRA dataset from approved art")
    parser.add_argument("--report", required=True, help="release_report.json from a production run")
    parser.add_argument("--art-dir", required=True, help="folder containing the approved scene PNGs")
    parser.add_argument("--out", default="training/style")
    parser.add_argument("--min-images", type=int, default=8)
    parser.add_argument("--limit", type=int, default=16)
    args = parser.parse_args()

    report = json.loads(Path(args.report).read_text(encoding="utf-8"))
    gate = report.get("quality_gate") or {}
    details = gate.get("details") or []
    if not gate.get("passed") and not report.get("publication_ready"):
        raise SystemExit("release report did not pass the publication gate; refusing style data")
    art_root = Path(args.art_dir)
    selected: list[dict] = []
    for item in details:
        if not isinstance(item, dict) or item.get("passed") is not True:
            continue
        name = Path(str(item.get("file", ""))).name
        if not name.startswith(("page_", "wide_")):
            continue
        source = art_root / name
        if not source.exists():
            continue
        selected.append({
            "source": str(source),
            "file": name,
            "reference_similarity": item.get("reference_similarity"),
        })
    selected = selected[: max(1, int(args.limit))]
    if len(selected) < max(1, int(args.min_images)):
        raise SystemExit(
            f"only {len(selected)} approved scene images; need {args.min_images} for style training"
        )
    out = Path(args.out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)
    for index, item in enumerate(selected, start=1):
        target = out / f"scene_{index:03d}.png"
        shutil.copy2(item["source"], target)
        item["dataset_file"] = target.name
    manifest = {
        "schema": "taleforge.style_dataset.v1",
        "source_report": str(args.report),
        "source_art": str(art_root),
        "selected": len(selected),
        "images": selected,
    }
    (out / "style_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"style dataset: {len(selected)} approved scenes -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
