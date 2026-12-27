#!/usr/bin/env python3
"""Record a human visual review of a generated TaleForge character-reference pack."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.character_reference_service import CharacterReferenceService  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Approve a character reference pack after inspecting its contact sheets"
    )
    parser.add_argument("--manifest", required=True, help="path to reference_manifest.json")
    parser.add_argument(
        "--reviewer",
        required=True,
        help="human reviewer identifier (name or accountable role)",
    )
    parser.add_argument(
        "--confirm-visual-review",
        action="store_true",
        required=True,
        help="confirm that every character view and the labeled sheet were visually inspected",
    )
    parser.add_argument(
        "--copy-to-training",
        action="store_true",
        help="copy approved reference views into the character training dataset",
    )
    args = parser.parse_args()

    try:
        manifest = CharacterReferenceService.approve_manifest(
            args.manifest,
            approved_by=args.reviewer,
            confirm_visual_review=args.confirm_visual_review,
            copy_to_training=args.copy_to_training,
        )
    except (OSError, ValueError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2

    approval = manifest["approval"]
    print("reference pack : approved")
    print(f"reviewer       : {approval['approved_by']}")
    print(f"approved at    : {approval['approved_at']}")
    print(f"asset SHA-256  : {approval['asset_fingerprint']}")
    print(f"training copy  : {approval.get('training_copy_completed', False)}")
    print(f"manifest       : {args.manifest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
