"""Strict publication quality gate.

    python scripts/quality_gate.py --art-dir output/full_book/art \
      --reference-sheet output/full_book/art/reference_sheet.png \
      --interior-pdf output/full_book/pack/interior.pdf \
      --cover-pdf output/full_book/pack/cover_wrap.pdf \
      --epub output/full_book/pack/book.epub

Exit code 0 means the pack is publication-ready. Demo packs are reported but
never marked publication-ready.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.services.ebook_service import EbookService  # noqa: E402
from app.services.publication_gate_service import PublicationGateService  # noqa: E402


def _preflight(pdf: str, kind: str, trim: str, page_count: int) -> int:
    command = [
        sys.executable,
        str(ROOT / "scripts" / "preflight.py"),
        "--pdf", pdf,
        "--kind", kind,
        "--trim", trim,
        "--require-pdfx",
    ]
    if kind == "cover":
        command += ["--page-count", str(page_count)]
    return subprocess.run(command, cwd=str(ROOT), check=False).returncode


def main() -> int:
    parser = argparse.ArgumentParser(description="Strict publication quality gate")
    parser.add_argument("--art-dir", required=True)
    parser.add_argument("--reference-sheet", default="")
    parser.add_argument("--reference-manifest", default="")
    parser.add_argument("--art-manifest", default="")
    parser.add_argument("--interior-pdf", default="")
    parser.add_argument("--cover-pdf", default="")
    parser.add_argument("--epub", default="")
    parser.add_argument(
        "--require-epubcheck", action=argparse.BooleanOptionalAction, default=True,
        help="require the official EPUBCheck executable in production mode (default: on)",
    )
    parser.add_argument("--trim", default="US_6_X_9")
    parser.add_argument("--page-count", type=int, default=32)
    parser.add_argument("--min-dpi", type=float, default=300.0)
    parser.add_argument("--min-similarity", type=float, default=0.55)
    parser.add_argument("--proofreading-report", default="")
    parser.add_argument(
        "--require-proofreading", action=argparse.BooleanOptionalAction, default=True,
        help="require a passing offline proofreading report (default: on)",
    )
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    preflight = {}
    if args.interior_pdf:
        preflight["interior"] = _preflight(args.interior_pdf, "interior", args.trim, args.page_count)
    if args.cover_pdf:
        preflight["cover"] = _preflight(args.cover_pdf, "cover", args.trim, args.page_count)

    epub_report = {}
    if args.epub:
        epub_report = EbookService.validate_epub_fxl(
            args.epub, require_images=True, require_fonts=True, require_cover=True,
            require_epubcheck=bool(args.require_epubcheck and not args.demo),
        )

    proofreading = {}
    if args.proofreading_report:
        proofreading = json.loads(Path(args.proofreading_report).read_text(encoding="utf-8"))
    gate = PublicationGateService(
        trim_size=args.trim,
        page_count=args.page_count,
        min_dpi=args.min_dpi,
        min_similarity=args.min_similarity,
    ).evaluate(
        art_dir=args.art_dir,
        reference_sheet=args.reference_sheet or None,
        reference_manifest=args.reference_manifest or None,
        art_manifest=args.art_manifest or None,
        demo=args.demo,
        preflight=preflight,
        epub_report=epub_report,
        proofreading_report=proofreading,
        proofreading_required=bool(args.require_proofreading),
    )
    gate["preflight"] = preflight
    gate["epub_validation"] = epub_report
    if args.out:
        target = Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(gate, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = {
        "passed": gate["passed"],
        "publication_ready": gate["publication_ready"],
        "checks": gate["checks"],
        "art_files": gate["art_files"],
        "notes": gate["notes"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if gate["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
