"""Optional DeepEval literary review using the local Ollama model.

This is an advisory model-evaluation report, not a replacement for the
 deterministic editorial rules or the human publication approval.

Example:
    python scripts/evaluate_manuscript_llm.py \
      --book output/full_book/book.json \
      --model gemma4:31b-it-q4_K_M \
      --out output/full_book/llm_editorial_eval.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--book", required=True, help="book.json with brief and 24 pages")
    parser.add_argument(
        "--model", default=os.getenv("DEEPEVAL_OLLAMA_MODEL", "gemma4:31b-it-q4_K_M"),
        help="local Ollama model used as the evaluation judge",
    )
    parser.add_argument(
        "--base-url", default=os.getenv("LOCAL_MODEL_BASE_URL", "http://localhost:11434"),
    )
    parser.add_argument("--out", default="output/llm_editorial_eval.json")
    parser.add_argument("--threshold", type=float, default=0.70)
    args = parser.parse_args()

    book_path = Path(args.book)
    if not book_path.is_file():
        parser.error(f"book file not found: {book_path}")
    if not 0.0 <= args.threshold <= 1.0:
        parser.error("--threshold must be between 0 and 1")
    payload = json.loads(book_path.read_text(encoding="utf-8"))
    pages = payload.get("pages") or []
    if len(pages) != 24 or not all(str(page.get("text", "")).strip() for page in pages):
        parser.error("the evaluation requires a complete 24-page manuscript")

    try:
        from deepeval.metrics import GEval
        from deepeval.models import OllamaModel
        from deepeval.test_case import LLMTestCase, SingleTurnParams
    except ImportError:
        print(
            "DeepEval is optional. Install it with: "
            "pip install -r requirements-ai-eval.txt",
            file=sys.stderr,
        )
        return 2

    brief = payload.get("brief") or {}
    context = {
        "title": payload.get("title", ""),
        "language": payload.get("language", "en"),
        "language_secondary": payload.get("language_secondary", ""),
        "age_min": brief.get("age_min", payload.get("age_min", "unknown")),
        "age_max": brief.get("age_max", payload.get("age_max", "unknown")),
        "logline": brief.get("logline", ""),
        "central_conflict": brief.get("central_conflict", ""),
        "emotional_arc": brief.get("emotional_arc", ""),
        "target_reading_experience": brief.get("target_reading_experience", ""),
    }
    manuscript = "\n\n".join(
        f"Page {index}: {str(page.get('text', '')).strip()}"
        for index, page in enumerate(pages, start=1)
    )
    test_case = LLMTestCase(
        input=(
            "Evaluate this children's picture-book manuscript against its brief. "
            "Do not rewrite it. The brief is:\n"
            + json.dumps(context, ensure_ascii=False, indent=2)
        ),
        actual_output=manuscript,
    )
    judge = OllamaModel(model=args.model, base_url=args.base_url, temperature=0)
    definitions = [
        (
            "Narrative coherence",
            "Assess whether the story has a coherent beginning, escalating middle, "
            "earned climax and satisfying resolution without continuity gaps.",
        ),
        (
            "Age appropriateness",
            "Assess vocabulary, sentence complexity, emotional intensity and clarity "
            "for the target child age range in the brief.",
        ),
        (
            "Read-aloud craft",
            "Assess natural spoken rhythm, varied sentence music, purposeful repetition "
            "and whether the text sounds engaging when read aloud.",
        ),
        (
            "Character and emotional arc",
            "Assess whether character choices cause the story's progress and whether "
            "the emotional change is specific, believable and earned.",
        ),
        (
            "Picture-book visual potential",
            "Assess whether each page suggests a concrete, distinct, drawable moment "
            "and whether page turns create curiosity or emotional impact.",
        ),
    ]
    metrics = [
        GEval(
            name=name,
            criteria=criteria,
            evaluation_params=[SingleTurnParams.INPUT, SingleTurnParams.ACTUAL_OUTPUT],
            threshold=args.threshold,
            model=judge,
        )
        for name, criteria in definitions
    ]

    results: List[Dict[str, Any]] = []
    for metric in metrics:
        metric.measure(test_case)
        results.append({
            "name": metric.name,
            "score": float(metric.score or 0.0),
            "threshold": args.threshold,
            "passed": bool(metric.is_successful()),
            "reason": str(metric.reason or ""),
        })

    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "book": str(book_path),
        "model": args.model,
        "provider": "ollama",
        "advisory_only": True,
        "publication_gate": False,
        "passed": all(item["passed"] for item in results),
        "metrics": results,
        "limitations": [
            "LLM-as-a-judge output is advisory and may be inconsistent.",
            "A native-language human editor remains required for literary acceptance.",
        ],
    }
    output = Path(args.out)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "passed": report["passed"],
        "advisory_only": True,
        "model": args.model,
        "metrics": [{"name": item["name"], "score": item["score"], "passed": item["passed"]}
                    for item in results],
        "report": str(output),
    }, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
