"""Run the image-first visual gate and fold the verdict into the release report.

    python scripts/visual_review.py \
      --book output/full_book/book.json \
      --art-dir output/full_book/art \
      --out output/full_book/visual_review.json \
      --report output/full_book/release_report.json
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.llm_client import LLMError, get_llm  # noqa: E402
from app.services.scene_quality_service import SceneQualityService  # noqa: E402
from app.services.visual_review_service import VisualReviewService  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def _update_report(report_path: Path, review: dict) -> None:
    if not report_path.exists():
        return
    report = json.loads(report_path.read_text(encoding="utf-8"))
    gate = report.get("quality_gate") or {}
    checks = dict(gate.get("checks") or {})
    checks["visual_review"] = bool(review.get("passed"))
    gate["checks"] = checks
    gate["passed"] = all(checks.values())
    gate["publication_ready"] = gate["passed"]
    gate["visual_review"] = {
        "passed": bool(review.get("passed")),
        "failures": len(review.get("failures") or []),
        "reviewed": review.get("reviewed", 0),
    }
    report["quality_gate"] = gate
    report["visual_review"] = {
        "passed": bool(review.get("passed")),
        "failures": review.get("failures") or [],
        "reviewed": review.get("reviewed", 0),
    }
    failures = [
        item for item in report.get("failures") or []
        if item != "publication quality gate"
    ]
    if not gate["passed"] and "publication quality gate" not in failures:
        failures.append("publication quality gate")
    report["failures"] = failures
    report["status"] = "PASS" if not failures else "FAIL"
    report["publication_ready"] = bool(gate["passed"] and report["status"] == "PASS")
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


def _repair_failed_pages(
    *,
    review: dict,
    book: dict,
    book_path: Path,
    art_dir: Path,
    scene_manifest_path: Path,
    reference_manifest_path: Path,
    output_path: Path,
    service: VisualReviewService,
    round_number: int,
    max_retries: int,
) -> dict | None:
    """Regenerate only failed pages using an approved reference pack."""
    if not scene_manifest_path.is_file() or not reference_manifest_path.is_file():
        print("visual repair skipped: scene or approved reference manifest is missing")
        return None
    try:
        manifest = json.loads(scene_manifest_path.read_text(encoding="utf-8"))
        reference_manifest = json.loads(reference_manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"visual repair skipped: could not read manifests ({type(exc).__name__})")
        return None

    sheet_path = str((reference_manifest.get("sheet") or {}).get("path") or "")
    if (
        reference_manifest.get("approved") is not True
        or not sheet_path
        or not Path(sheet_path).is_file()
    ):
        print("visual repair skipped: the character reference pack is not approved")
        return None

    plan = SceneQualityService().repair_plan(review, manifest, book)
    if not plan:
        print("visual repair skipped: no directed repair plan could be built")
        return None

    round_tag = f"round_{round_number:02d}"
    if output_path.is_file():
        shutil.copy2(
            output_path,
            output_path.with_name(f"{output_path.stem}.{round_tag}.json"),
        )
    shutil.copy2(
        scene_manifest_path,
        scene_manifest_path.with_name(f"{scene_manifest_path.stem}.{round_tag}.before_repair.json"),
    )

    rejected_root = art_dir / ".rejected" / round_tag
    archived = set()
    for failure in review.get("failures") or []:
        image_path = Path(str(failure.get("image") or ""))
        if image_path.is_file() and str(image_path) not in archived:
            rejected_root.mkdir(parents=True, exist_ok=True)
            shutil.copy2(image_path, rejected_root / image_path.name)
            archived.add(str(image_path))

    repair_plan_path = scene_manifest_path.with_name(
        f"scene_repair_plan_{round_number:02d}.json"
    )
    SceneQualityService.write(plan, repair_plan_path)

    engine = str(manifest.get("engine") or "sdxl")
    if engine not in {"sdxl", "flux", "midjourney", "dalle3", "generic"}:
        engine = "sdxl"
    trim = str(manifest.get("trim_size") or book.get("trim_size") or "US_6_X_9")
    seed = int(manifest.get("seed_base") or manifest.get("seed") or 1000)
    max_spreads = max(0, int(book.get("max_spreads", 2) or 2))
    reading_direction = str(book.get("reading_direction") or "ltr")
    if reading_direction not in {"ltr", "rtl"}:
        reading_direction = "ltr"

    command = [
        sys.executable,
        str(ROOT / "scripts" / "generate_scenes.py"),
        "--book", str(book_path),
        "--engine", engine,
        "--trim", trim,
        "--generate",
        "--art-dir", str(art_dir),
        "--out", str(scene_manifest_path),
        "--seed", str(seed),
        "--max-retries", str(max(0, int(max_retries))),
        "--max-spreads", str(max_spreads),
        "--reading-direction", reading_direction,
        "--reference-manifest", str(reference_manifest_path),
        "--repair-plan", str(repair_plan_path),
    ]
    for page in sorted(plan):
        command.extend(["--only-page", str(page)])

    from app.services.studio_service import StudioService

    StudioService.unload_ollama(lambda message: print(message, flush=True))
    print(
        f"visual repair {round_number}: regenerate pages {', '.join(str(p) for p in sorted(plan))}",
        flush=True,
    )
    result = subprocess.run(command, cwd=ROOT, check=False)
    if result.returncode != 0:
        print(f"visual repair generation failed with exit code {result.returncode}")
        return None

    updated = service.review_book(
        book,
        art_dir,
        output_path,
        scene_manifest=scene_manifest_path,
    )
    updated["repair_history"] = list(review.get("repair_history") or []) + [
        {
            "round": round_number,
            "pages": sorted(plan),
            "repair_plan": str(repair_plan_path),
        }
    ]
    output_path.write_text(
        json.dumps(updated, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return updated


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the visual review gate")
    parser.add_argument("--book", required=True)
    parser.add_argument("--art-dir", required=True)
    parser.add_argument("--out", default="output/full_book/visual_review.json")
    parser.add_argument("--report", default=None, help="release_report.json to update")
    parser.add_argument("--scene-manifest", default=None,
                        help="scene_prompts.json mapping pages to wide-spread art")
    parser.add_argument("--reference-manifest", default=None,
                        help="approved character reference_manifest.json used for repairs")
    parser.add_argument("--repair-rounds", type=int, default=1,
                        help="maximum directed visual repair rounds (default: 1)")
    parser.add_argument("--max-retries", type=int, default=3,
                        help="numeric image-quality attempts per repaired page")
    parser.add_argument("--max-tokens", type=int, default=1120)
    parser.add_argument("--no-model-lock", action="store_true",
                        help="allow a configured visual model other than the writer model")
    args = parser.parse_args()

    book = json.loads(Path(args.book).read_text(encoding="utf-8"))
    llm = get_llm()
    if not llm.available:
        print("visual review refused: no Ollama/LLM is configured")
        return 2
    if not args.no_model_lock:
        try:
            llm.require_writer_model()
        except LLMError as exc:
            print(f"visual review refused: {exc}")
            return 2

    service = VisualReviewService(llm=llm, max_visual_tokens=args.max_tokens)
    try:
        review = service.review_book(
            book, args.art_dir, args.out, scene_manifest=args.scene_manifest
        )
        repair_rounds = max(0, min(2, int(args.repair_rounds)))
        for round_number in range(1, repair_rounds + 1):
            if review.get("passed") is True:
                break
            if not args.scene_manifest or not args.reference_manifest:
                print("visual repair skipped: scene and approved reference manifests are required")
                break
            updated = _repair_failed_pages(
                review=review,
                book=book,
                book_path=Path(args.book),
                art_dir=Path(args.art_dir),
                scene_manifest_path=Path(args.scene_manifest),
                reference_manifest_path=Path(args.reference_manifest),
                output_path=Path(args.out),
                service=service,
                round_number=round_number,
                max_retries=args.max_retries,
            )
            if updated is None:
                break
            review = updated
    except LLMError as exc:
        print(f"visual review failed: {exc}")
        return 2

    if args.report:
        _update_report(Path(args.report), review)
    failures = review.get("failures") or []
    print(f"visual review : {'PASS' if review.get('passed') else 'FAIL'} "
          f"({review.get('reviewed', 0)} pages, {len(failures)} failures)")
    for failure in failures[:8]:
        print(f"  - p{failure.get('page')}: {', '.join(str(item) for item in failure.get('defects', []))[:180]}")
    return 0 if review.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
