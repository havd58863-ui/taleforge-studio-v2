"""Fast three-scene probe before a full 24-page SDXL run."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.services.llm_client import get_llm  # noqa: E402
from app.services.visual_review_service import VisualReviewService  # noqa: E402


def _run(command: List[str]) -> int:
    print("\n[probe] " + " ".join(command), flush=True)
    return subprocess.run(command, cwd=str(ROOT), check=False).returncode


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate and review a few probe scenes")
    parser.add_argument("--book", required=True)
    parser.add_argument("--art-dir", required=True)
    parser.add_argument("--reference-manifest", required=True)
    parser.add_argument("--pages", default="1,2,8")
    parser.add_argument("--out", required=True)
    parser.add_argument("--generate-only", action="store_true")
    parser.add_argument("--review-only", action="store_true")
    args = parser.parse_args()

    pages = [int(item) for item in args.pages.split(",") if item.strip()]
    if not args.review_only:
        command = [
            sys.executable, "scripts/generate_scenes.py",
            "--book", args.book,
            "--generate",
            "--art-dir", args.art_dir,
            "--out", str(Path(args.art_dir) / "scene_prompts.json"),
            "--reference-manifest", args.reference_manifest,
            "--allow-pending-reference-for-probe",
            "--max-spreads", "13",
        ]
        for page in pages:
            command.extend(["--only-page", str(page)])
        if _run(command) != 0:
            print("probe scene generation failed", file=sys.stderr)
            return 1
        if args.generate_only:
            print("probe scenes generated; review deferred")
            return 0

    book = json.loads(Path(args.book).read_text(encoding="utf-8"))
    by_page = {int(page.get("page", 0) or 0): page for page in book.get("pages", [])}
    manifest = json.loads(
        (Path(args.art_dir) / "scene_prompts.json").read_text(encoding="utf-8")
    )
    items = {int(item.get("page", 0) or 0): item for item in manifest.get("items", [])}
    reviewer = VisualReviewService(llm=get_llm())
    results: Dict[str, Any] = {"status": "FAIL", "pages": pages, "reviews": []}
    failures = 0
    for page_number in pages:
        item = items.get(page_number) or {}
        image = item.get("image") or {}
        path = image.get("path") if isinstance(image, dict) else None
        if not path:
            path = str(Path(args.art_dir) / f"page_{page_number:03d}.png")
        if not Path(path).exists():
            failures += 1
            results["reviews"].append(
                {"page": page_number, "passed": False, "defects": ["missing probe image"]}
            )
            continue
        review_page = {
            **(by_page.get(page_number, {}) or {}),
            "shot_spec": item.get("shot_spec") or {},
            "scene": (by_page.get(page_number, {}) or {}).get("scene") or item.get("summary") or "",
        }
        review = reviewer.review_page(path, review_page, item.get("spec"))
        review["shot_type"] = (item.get("shot_spec") or {}).get("shot_type")
        results["reviews"].append(review)
        if review.get("passed") is not True:
            failures += 1
    results["failures"] = failures
    results["status"] = "PASS" if failures == 0 else "FAIL"
    Path(args.out).write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        f"probe        : {results['status']} | {len(pages) - failures}/{len(pages)} passed"
    )
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
