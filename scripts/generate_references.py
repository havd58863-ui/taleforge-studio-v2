#!/usr/bin/env python3
"""Generate a pending character reference pack for human visual review.

    python scripts/generate_references.py \
      --book assets/manuscripts/luna_and_the_lantern_forest.json \
      --out secure_data/references/luna_and_the_lantern_forest \
      --approve --copy-to-training  # request a review; never approves automatically

The pack contains close-up, waist-up and full-body views for every character,
a clean reference sheet for scene generation and a labeled sheet for review.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app  # noqa: E402
from app.services.character_reference_service import (  # noqa: E402
    CharacterReferenceService,
)
from app.services.image_engine_service import ImageEngineService  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate character reference packs")
    parser.add_argument("--book", required=True, help="manuscript JSON with characters")
    parser.add_argument("--out", required=True, help="reference pack output folder")
    parser.add_argument("--approve", action="store_true",
                        help="request human review after automated checks (does not approve)")
    parser.add_argument("--copy-to-training", action="store_true", default=True)
    parser.add_argument("--no-copy-to-training", action="store_true")
    parser.add_argument("--max-retries", type=int, default=2)
    parser.add_argument("--seed", type=int, default=7000)
    parser.add_argument("--engine", default="sdxl")
    args = parser.parse_args()

    create_app()
    book = json.loads(Path(args.book).read_text(encoding="utf-8"))
    engine = ImageEngineService()
    service = CharacterReferenceService(engine=engine)
    manifest = service.generate(
        book,
        args.out,
        approve=args.approve,
        copy_to_training=not args.no_copy_to_training,
        max_retries=args.max_retries,
        seed_base=args.seed,
        engine_name=args.engine,
    )

    approval = manifest.get("approval") or {}
    print(f"approved       : {manifest.get('approved')}")
    print(f"approval status: {approval.get('status', 'pending_human_review')}")
    print(f"automated pass : {approval.get('automated_checks_passed', False)}")
    print(f"characters     : {len(manifest.get('characters') or [])}")
    for character in manifest.get("characters") or []:
        counts = {
            view: len(character.get("images", {}).get(view) or [])
            for view in ("close", "medium", "full")
        }
        print(f"  {character['name']:12s} {counts} passed={character.get('passed')}")
    sheet = manifest.get("sheet") or {}
    print(f"sheet          : {sheet.get('path')}")
    print(f"sheet gate     : {(sheet.get('quality') or {}).get('passed')}")
    print(f"manifest       : {Path(args.out) / 'reference_manifest.json'}")
    if not approval.get("automated_checks_passed"):
        print("reference quality checks failed; inspect the pending pack and regenerate failed views")
        return 2
    if args.approve:
        print("automatic approval is disabled; human visual review is required")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
