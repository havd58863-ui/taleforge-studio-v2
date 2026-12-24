"""Stage 2 — write the manuscript and put it through the editorial gate.

    python scripts/write_book.py --demo
    python scripts/write_book.py --idea-json idea.json --out output/book.json

The default is a 32-page trade book: 24 story pages here, plus 8 front/back
matter pages added later by ``BookStructureService``. Use ``--pages`` only for
legacy/non-trade experiments.

Production is strict: the writer must be Ollama serving gemma4:31b-it-q4_K_M,
verified through /api/tags, and the editorial gate must score >= 85 with zero
critical warnings. ``--demo`` is the explicit development exception: it allows
the offline scaffold and a lenient editorial gate.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app  # noqa: E402
from app.services.character_card_service import CharacterCardService  # noqa: E402
from app.services.editorial_review_service import EditorialReviewService  # noqa: E402
from app.services.llm_client import LLMError, WRITER_MODEL, extract_json, get_llm  # noqa: E402
from app.services.manuscript_quality_service import ManuscriptQualityService  # noqa: E402
from app.services.market_research_service import MarketResearchService  # noqa: E402
from app.services.publisher_contract_service import PublisherContractService  # noqa: E402
from app.services.series_service import SeriesService  # noqa: E402
from app.services.story_director_service import StoryDirectorService  # noqa: E402
from app.services.story_writer_service import ManuscriptRejected, StoryWriterService  # noqa: E402
from app.services.writer_feedback_service import WriterFeedbackService  # noqa: E402

DEMO_IDEA = {
    "title": "Luna and the Lantern Forest",
    "premise": "A curious child learns that courage is choosing kindness even when she is afraid.",
    "setting": "Whispering forest at dawn",
    "world": "A magical forest where lanterns bloom like tiny stars",
    "central_conflict": "Luna must find her friend before dawn closes the forest paths",
    "lesson_value": "True courage is choosing kindness even when fear is strong",
    "age_min": 4,
    "age_max": 8,
}
DEMO_CHARACTERS = [
    {"name": "Luna", "role": "young explorer", "pronouns": "she/her",
     "visual_summary": "soft oval face, curly brown hair, forest green dress, small brass lantern",
     "consistency_token": "[luna_ref: soft oval face, curly brown hair, forest green dress, small brass lantern]"},
    {"name": "Pip", "role": "lantern spirit companion", "pronouns": "they/them",
     "visual_summary": "palm-sized glowing creature, amber light, translucent wings",
     "consistency_token": "[pip_ref: palm-sized glowing creature, amber light, translucent wings]"},
]


def _rejected_path(out: str) -> Path:
    return Path(out).with_name("rejected_manuscript.json")


def _save_rejected(out: str, payload: dict) -> Path:
    path = _rejected_path(out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _finding_line(item: object) -> str:
    if isinstance(item, dict):
        page = item.get("page")
        code = item.get("code")
        message = item.get("message") or item.get("reason") or ""
        prefix = f"p{page}" if page else "book"
        return f"{prefix} [{code}] {message}" if code else f"{prefix}: {message}"
    return str(item)


def _repair_editorial_errors(written: dict, report, llm) -> dict:
    """Rewrite only pages the editorial gate flagged as errors, once."""
    if llm is None or not getattr(llm, "available", False):
        return written
    errors = [f for f in report.findings if f.severity == "error" and f.page]
    if not errors:
        return written
    pages = [dict(page) for page in written.get("pages", [])]
    by_page = {int(page["page"]): page for page in pages if page.get("page")}
    repaired = 0
    for finding in errors:
        page = by_page.get(int(finding.page))
        if page is None:
            continue
        current = str(page.get("text", "") or "")
        system = (
            "You are a children's picture-book line editor. Rewrite only the supplied "
            "page. Keep the same characters, story beat, and illustration. Use at most "
            "three short read-aloud sentences. Return only JSON: {\"text\":\"...\"}."
        )
        user = (
            f"Editorial error: {finding.message}\n"
            f"Page {page['page']} text: {current}\n"
            f"Book title: {written.get('title', '')}\n"
            "Return the corrected page, not an explanation."
        )
        try:
            result = llm.complete(
                system, user, max_tokens=500, json_mode=True, temperature=0.4
            )
            payload = extract_json(result.text)
            replacement = str(
                (payload or {}).get("text", "") if isinstance(payload, dict) else ""
            ).strip()
            sentences = [item for item in re.split(r"(?<=[.!?])\s+", replacement) if item]
            if not replacement or len(sentences) > 3:
                continue
            ratio = len(replacement.split()) / max(1, len(current.split()))
            if not 0.45 <= ratio <= 2.0:
                continue
            page["text"] = replacement
            page["word_count"] = len(replacement.split())
            repaired += 1
        except Exception:
            continue
    if not repaired:
        return written
    return {**written, "pages": pages}


def _print_rejection(payload: dict) -> None:
    errors = payload.get("errors") or []
    warnings = payload.get("warnings") or []
    critical = payload.get("critical") or []
    print(
        f"quality gate : REJECTED — {len(errors)} errors, "
        f"{len(warnings)} warnings, {len(critical)} critical"
    )
    for item in critical:
        print(f"   CRITICAL {_finding_line(item)}")
    for item in errors:
        print(f"   ERROR {_finding_line(item)}")
    for item in warnings:
        print(f"   WARNING {_finding_line(item)}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Write a picture-book manuscript")
    parser.add_argument("--idea-json")
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--pages", type=int, default=None, help="legacy story-page override")
    parser.add_argument("--total-pages", type=int, default=32, help="trade book total pages (default 32)")
    parser.add_argument("--max-spreads", type=int, default=2,
                        help="facing-page spreads; publisher mode uses 13")
    parser.add_argument("--out", default="output/book.json")
    parser.add_argument("--market-dir", default=None,
                        help="folder with real market CSV/JSON exports (default: KAGGLE_DATASET_PATH)")
    parser.add_argument("--no-llm", action="store_true", help="force the offline scaffold")
    parser.add_argument("--llm-review", action="store_true", help="add the LLM craft critique")
    args = parser.parse_args()

    create_app()
    idea = json.loads(Path(args.idea_json).read_text(encoding="utf-8")) if args.idea_json else DEMO_IDEA
    characters = CharacterCardService.approve(idea.get("characters") or DEMO_CHARACTERS)
    idea = {**idea, "characters": characters}
    CharacterCardService.write(Path(args.out).with_name("character_cards.json"), characters)

    market_path = Path(args.out).parent / "market_brief.json"
    market = MarketResearchService(args.market_dir).build_brief(
        idea,
        language=str(idea.get("language", "en") or "en"),
        language_secondary=str(idea.get("language_secondary", "") or ""),
        age_min=int(idea.get("age_min", 4) or 4),
        age_max=int(idea.get("age_max", 8) or 8),
        output_path=str(market_path),
    )
    idea = {**idea, "market_brief": market}
    print(f"market       : {market['verdict']} ({market['market_score']}) | tone: {market['tone']}")

    series = SeriesService().assess(idea, characters).to_dict()
    director = StoryDirectorService()
    publisher_contract = {}
    if args.max_spreads >= 12 and args.pages is None:
        publisher_contract = PublisherContractService().build(
            int(idea.get("age_min", 4) or 4),
            int(idea.get("age_max", 8) or 8),
            target_spreads=args.max_spreads,
        ).to_dict()
    if args.pages is not None:
        brief = director.build_brief(
            idea, idea.get("age_min", 4), idea.get("age_max", 8),
            page_count=args.pages, format_hint=series["decision"],
        )
    else:
        brief = director.build_trade_brief(
            idea, idea.get("age_min", 4), idea.get("age_max", 8),
            total_pages=args.total_pages, format_hint=series["decision"],
            max_spreads=args.max_spreads,
            publisher_contract=publisher_contract,
        )

    llm = get_llm()
    writer_strict = False if args.demo else None
    review_strict = False if args.demo else None
    print(
        f"writer mode  : "
        f"{'LLM (' + str(llm.model) + ')' if (llm.available and not args.no_llm) else 'offline scaffold'}"
    )
    print(f"model lock   : {WRITER_MODEL}")
    if args.demo:
        print("demo mode    : offline allowed; lenient editorial gate")
    try:
        feedback = WriterFeedbackService(
            path=Path(args.out).with_name("writer_feedback.jsonl")
        )
        written = StoryWriterService(llm, strict=writer_strict, feedback=feedback).write(
            brief, idea, characters, use_llm=not args.no_llm, allow_offline=args.demo,
            continuity_llm=not args.demo,
        )
    except ManuscriptRejected as exc:
        path = _save_rejected(args.out, exc.payload)
        print(f"writer refused: {exc}")
        _print_rejection(exc.payload)
        print(f"rejected     : {path}")
        return 2
    except LLMError as exc:
        print(f"writer refused: {exc}")
        return 2

    report = EditorialReviewService(llm, strict=review_strict).review(
        written["pages"], brief, use_llm=args.llm_review
    )
    if not args.demo:
        for _ in range(2):
            if report.passed:
                break
            repaired = _repair_editorial_errors(written, report, llm)
            if repaired is written:
                break
            written = repaired
            written.pop("quality", None)
            report = EditorialReviewService(llm, strict=review_strict).review(
                written["pages"], brief, use_llm=args.llm_review
            )
    quality = written.get("quality") or ManuscriptQualityService().evaluate(
        written["pages"], brief, idea=idea, characters=characters,
        llm=llm, use_llm=args.llm_review,
    ).to_dict()
    if not args.demo and not quality.get("passed", False):
        craft = quality.get("craft", {})
        payload = {
            **written,
            "status": "rejected",
            "reason": "manuscript rejected by the post-editorial quality gate",
            "review": report.to_dict(),
            "quality": quality,
            "craft": craft,
            "errors": list(quality.get("errors") or []),
            "warnings": list(quality.get("warnings") or [])
            + list(craft.get("warnings") or []),
            "critical": list(craft.get("critical_notes") or []),
            "metrics": quality.get("metrics") or {},
        }
        path = _save_rejected(args.out, payload)
        _print_rejection(payload)
        print(
            f"   craft {craft.get('score')}/100 | "
            f"{len(craft.get('warnings', []))} warnings | "
            f"{'critical' if craft.get('critical') else 'no critical'}"
        )
        print(f"rejected     : {path}")
        return 1

    if not args.demo and not report.passed:
        review = report.to_dict()
        payload = {
            **written,
            "status": "rejected",
            "reason": "manuscript rejected by the editorial review gate",
            "review": review,
            "quality": quality,
            "craft": written.get("craft") or quality.get("craft") or {},
            "errors": list(review.get("errors") or []),
            "warnings": list(review.get("warnings") or []),
            "critical": list(review.get("critical_warnings") or []),
            "metrics": review.get("metrics") or {},
        }
        path = _save_rejected(args.out, payload)
        _print_rejection(payload)
        print(
            f"   editorial {report.score}/100 | "
            f"{len(review.get('errors') or [])} errors | "
            f"{len(review.get('critical_warnings') or [])} critical warnings"
        )
        print(f"rejected     : {path}")
        return 1

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(
            {
                **written,
                "review": report.to_dict(),
                "quality": quality,
                "series": series,
                "market_brief": market,
            },
            ensure_ascii=False, indent=2,
        ),
        encoding="utf-8",
    )

    print(f"pages        : {len(written['pages'])} | mode: {written['mode']}")
    craft = written.get("craft", {})
    if craft:
        print(
            f"craft        : {craft.get('score')} "
            f"({'CRITICAL' if craft.get('critical') else 'ok'}) "
            f"| {len(craft.get('critical_notes', []))} critical "
            f"| {len(craft.get('warnings', []))} warnings"
        )
    print(f"quality      : {quality.get('passed')} | craft {quality.get('craft', {}).get('score')}/100")
    print(f"editorial    : {report.score} ({'PASS' if report.passed else 'FAIL'}) "
          f"| errors {len([f for f in report.findings if f.severity == 'error'])}"
          f" | warnings {len([f for f in report.findings if f.severity == 'warning'])}")
    for finding in [f for f in report.findings if f.severity == "error"][:8]:
        print(f"   ERROR p{finding.page}: {finding.message}")
    critical_label = "DEMO WARNING (ignored)" if args.demo else "CRITICAL WARNING"
    for finding in report.critical_findings[:8]:
        print(f"   {critical_label} p{finding.page}: {finding.message}")
    print(f"saved        : {out}")
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
