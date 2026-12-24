"""Build de, es, de-en and es-en editions from one approved English book.

The English scene images are reused byte-for-byte; no image generation call is
made here. Transcreation and proofreading require the configured writer model.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.edition_service import EDITION_SPECS, EditionService  # noqa: E402
from app.services.llm_client import get_llm  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Build translated/bilingual editions")
    parser.add_argument("--book", required=True, help="approved English book JSON")
    parser.add_argument("--out", default="output/editions")
    parser.add_argument("--languages", default=",".join(EDITION_SPECS),
                        help="comma-separated: de,es,de-en,es-en")
    args = parser.parse_args()

    book = json.loads(Path(args.book).read_text(encoding="utf-8"))
    llm = get_llm()
    if not getattr(llm, "available", False):
        print("transcreation needs a live writer model (LLM_PROVIDER / LLM_MODEL)", file=sys.stderr)
        return 2
    selected = [item.strip() for item in args.languages.split(",") if item.strip()]
    service = EditionService(llm=llm)
    payload = service.build(book, editions=selected)
    paths = service.write(payload, args.out)
    payload["files"] = paths
    report = Path(args.out) / "editions_report.json"
    report.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "editions": [edition["code"] for edition in payload["editions"]],
        "image_generation_calls": payload["image_generation_calls"],
        "passed": payload["passed"],
        "report": str(report),
    }, indent=2))
    return 0 if payload["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
