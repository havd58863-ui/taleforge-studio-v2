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
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.llm_client import LLMError, get_llm  # noqa: E402
from app.services.visual_review_service import VisualReviewService  # noqa: E402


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


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the visual review gate")
    parser.add_argument("--book", required=True)
    parser.add_argument("--art-dir", required=True)
    parser.add_argument("--out", default="output/full_book/visual_review.json")
    parser.add_argument("--report", default=None, help="release_report.json to update")
    parser.add_argument("--scene-manifest", default=None,
                        help="scene_prompts.json mapping pages to wide-spread art")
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
