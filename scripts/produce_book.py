"""Stage 5 — the written book becomes a print-ready product pack.

    python scripts/produce_book.py --book output/book.json
    python scripts/produce_book.py --book output/book.json --scenes output/scenes

Reads the 24-story-page manuscript produced by ``scripts/write_book.py`` and builds the
32-page trade structure (4 front + 24 story + 4 back) before rendering: full-bleed
CMYK PDF/X interior, RGB screen PDF, EPUB 3 Fixed-Layout, wrap cover, metadata
JSON and a final export zip.

Illustrations are attached from ``--scenes``: ``page_001.png`` (story index),
``p05.png`` (book page), or ``wide_21.png`` (a spread shared by pages 21-22).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app  # noqa: E402
from app.services.book_structure_service import (  # noqa: E402
    BACK_MATTER_PAGES,
    FRONT_MATTER_PAGES,
    TRADE_STORY_PAGES,
    BookStructure,
    BookStructureService,
)
from app.services.ebook_service import EbookService  # noqa: E402
from app.services.export_service import ExportService  # noqa: E402
from app.services.metadata_service import MetadataService  # noqa: E402
from app.services.prepress_service import PrepressService  # noqa: E402
from app.services.render_service import RenderService  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Render a written book into a 32-page trade pack")
    parser.add_argument("--book", default="output/book.json")
    parser.add_argument("--scenes", help="folder with page_001.png … illustrations")
    parser.add_argument("--trim", default="US_8_5_X_8_5")
    parser.add_argument("--price", type=float, default=12.99)
    parser.add_argument("--out", default=None)
    parser.add_argument("--reading-direction", default="ltr", choices=["ltr", "rtl"])
    parser.add_argument("--max-spreads", type=int, default=2)
    parser.add_argument("--embed-barcode", action="store_true",
                        help="draw a vector ISBN-13/EAN-13 barcode instead of the KDP blank zone")
    parser.add_argument("--barcode-mode", choices=["kdp_blank", "embedded"], default=None,
                        help="barcode policy (default: embedded with --embed-barcode, else kdp_blank)")
    parser.add_argument("--isbn", default="", help="ISBN-13 for --embed-barcode")
    parser.add_argument("--no-prepress", action="store_true",
                        help="skip CMYK/PDF-X normalization (draft only)")
    parser.add_argument("--allow-review-warnings", action="store_true",
                        help="continue past editorial findings (explicit demo/ingest path only)")
    args = parser.parse_args()

    app = create_app()
    with app.app_context():
        book = json.loads(Path(args.book).read_text(encoding="utf-8"))
        pages = book["pages"]
        brief = book.get("brief", {})
        review = book.get("review", {})

        if review and not review.get("passed", True):
            if not args.allow_review_warnings:
                print("REFUSED: the manuscript did not pass the editorial gate.")
                for error in review.get("errors", [])[:5]:
                    print(f"  - p{error.get('page')}: {error.get('message')}")
                return 1
            print("WARNING: continuing past editorial findings (explicit demo/ingest path).")
            for error in review.get("errors", [])[:5]:
                print(f"  - p{error.get('page')}: {error.get('message')}")

        if len(pages) != TRADE_STORY_PAGES:
            raise ValueError(
                f"produce_book expects {TRADE_STORY_PAGES} story pages for a 32-page trade book, "
                f"got {len(pages)}. Regenerate the manuscript with scripts/write_book.py "
                "(default: 24 story pages)."
            )

        out = Path(args.out or app.config["OUTPUT_DIR"])
        out.mkdir(parents=True, exist_ok=True)

        subtitle = brief.get("logline", "")[:120] or "A story about courage"
        reading_direction = book.get("reading_direction", args.reading_direction)
        story_secondary = [str(page.get("text_secondary", "") or "") for page in pages]
        has_secondary = any(story_secondary)
        publisher = brief.get("publisher_contract") or {}
        structure = BookStructureService().build(
            title=book.get("title", "Storybook"),
            story=[page["text"] for page in pages],
            language=book.get("language", "en"),
            subtitle=subtitle,
            author=book.get("author", "TaleForge Studio"),
            beats=[str(page.get("beat", "")) for page in pages],
            scenes=[str(page.get("scene", page.get("text", ""))) for page in pages],
            reading_direction=reading_direction,
            max_spreads=args.max_spreads,
            silent_spread=int(publisher.get("silent_spread", 0) or 0),
            text_positions=publisher.get("text_positions") or None,
            story_secondary=story_secondary if has_secondary else None,
            language_secondary=book.get("language_secondary", ""),
            title_secondary=book.get("title_secondary", ""),
            subtitle_secondary=book.get("subtitle_secondary", ""),
        )
        style_bible = brief.get("style_bible") or {}
        for page in structure.pages:
            page.font_body = str(style_bible.get("font_body", "") or "")
            page.font_title = str(style_bible.get("font_title", "") or "")

        images: Optional[List[Optional[str]]] = None
        if args.scenes:
            images = _scene_images(structure, Path(args.scenes))
            found = sum(1 for image in images if image)
            print(f"illustrations : {found}/{len(images)} pages found in {args.scenes}")

        prepress = None if args.no_prepress else PrepressService()
        if prepress:
            status = prepress.status()
            print(f"prepress      : CMYK {status['cmyk_profile'] or 'MISSING'} | TIC <= {prepress.tic_limit:.0f}%")

        renderer = RenderService(str(out))
        interior = renderer.render_picture_book_pdf(
            [page.to_dict() for page in structure.pages],
            output_name=f"{_slug(book.get('title', 'book'))}_interior.pdf",
            title=book.get("title", "Storybook"),
            trim_size=args.trim,
            page_images=images,
            crop_marks=False,
            reading_direction=reading_direction,
            prepress=prepress,
        )

        cover_dir = Path(args.scenes) if args.scenes else None
        front_cover = _cover_art(cover_dir, "front")
        back_cover = _cover_art(cover_dir, "back")
        wrap_cover = _cover_art(cover_dir, "wrap")
        slug = _slug(book.get("title", "book"))
        digital = renderer.render_screen_pdf(
            [page.to_dict() for page in structure.pages],
            output_name=f"{slug}_digital.pdf",
            title=book.get("title", "Storybook"),
            author=book.get("author", "TaleForge Studio"),
            trim_size=args.trim,
            page_images=images,
            cover_image=front_cover,
            reading_direction=reading_direction,
        )
        epub = EbookService.create_epub(
            book.get("title", "Storybook"),
            output_path=str(out / f"{slug}_digital.epub"),
            author=book.get("author", "TaleForge Studio"),
            language=book.get("language", "en"),
            cover_image=front_cover,
            pages=[page.to_dict() for page in structure.pages],
            page_images=images,
            trim_size=args.trim,
            reading_direction=reading_direction,
        )

        market_brief = book.get("market_brief") or {}
        metadata = MetadataService.create_metadata(
            product_id=f"story-{slug}",
            title=book.get("title", "Storybook"),
            subtitle=subtitle,
            category="Picture Book",
            age_group=brief.get("age_band", "4-8"),
            language=book.get("language", "en"),
            price=args.price,
            page_count=structure.page_count,
            language_secondary=book.get("language_secondary", ""),
            keywords=market_brief.get("keywords_combined") or market_brief.get("keywords"),
            keywords_secondary=market_brief.get("keywords_secondary"),
        )
        barcode_mode = args.barcode_mode or ("embedded" if args.embed_barcode else "kdp_blank")
        wrap = renderer.render_wrap_cover_pdf(
            title=book.get("title", "Storybook"),
            subtitle=subtitle,
            author=book.get("author", "TaleForge Studio"),
            back_blurb=metadata.listing_description,
            page_count=structure.page_count,
            crop_marks=False,
            front_image=front_cover,
            back_image=back_cover,
            wrap_image=wrap_cover,
            title_font=str(style_bible.get("font_title", "") or "") or None,
            body_font=str(style_bible.get("font_body", "") or "") or None,
            barcode_mode=barcode_mode,
            isbn=args.isbn,
            reading_direction=reading_direction,
            prepress=prepress,
        )
        meta_path = out / "book_metadata.json"
        meta_path.write_text(metadata.to_json(), encoding="utf-8")

        bundle = ExportService(str(out)).create_bundle(
            book.get("title", "Storybook"),
            [interior, digital, epub, wrap["path"], str(meta_path)],
            metadata=json.loads(meta_path.read_text(encoding="utf-8")),
        )

        print(f"interior      : {interior}")
        print(f"screen PDF    : {digital}")
        print(f"EPUB 3 FXL    : {epub}")
        spine = wrap.get("spec", {}).get("spine_mm", "?")
        print(f"wrap cover    : {wrap['path']}  (spine {spine} mm)")
        print(f"metadata      : {meta_path}")
        print(f"bundle        : {bundle if isinstance(bundle, str) else bundle.get('path')}")
        print(
            f"pages         : {structure.page_count} "
            f"({FRONT_MATTER_PAGES} front + {TRADE_STORY_PAGES} story + "
            f"{BACK_MATTER_PAGES} back) "
            f"| spreads: {structure.spread_pairs} | editorial score: {review.get('score', 'n/a')}"
        )
        if prepress:
            ink = renderer.last_layout_report.get("prepress", {}).get("ink", {})
            print(f"prepress      : PDF/X-1a | max TIC {ink.get('max_tic_pct', 'n/a')}%")
        print(f"barcode       : {wrap.get('barcode', {}).get('mode')} ({wrap.get('barcode', {}).get('side')})")
    return 0


def _cover_art(folder: Optional[Path], side: str) -> Optional[str]:
    if folder is None:
        return None
    if side == "wrap":
        for candidate in (folder / "cover_wrap.png", folder / "cover-wrap.png"):
            if candidate.exists():
                return str(candidate)
        return None
    for name in (f"cover_{side}.png", f"cover-{side}.png", f"{side}_cover.png"):
        candidate = folder / name
        if candidate.exists():
            return str(candidate)
    return None


def _first_existing(folder: Path, names: List[str]) -> Optional[str]:
    for name in names:
        candidate = folder / name
        if candidate.exists():
            return str(candidate)
    return None


def _scene_images(structure: BookStructure, folder: Path) -> List[Optional[str]]:
    """Map story-page images to the 32-page structure.

    Supported names: ``page_001.png`` (story index), ``p05.png`` (book page), and
    ``wide_17.png`` (a spread illustration shared by the left and right pages).
    """
    images: List[Optional[str]] = []
    for page in structure.pages:
        if page.kind != "story":
            images.append(None)
            continue
        story_index = page.page - FRONT_MATTER_PAGES
        if page.spread == "left":
            images.append(_first_existing(folder, [
                f"wide_{page.page:03d}.png", f"wide_{page.page}.png",
                f"page_{story_index:03d}.png",
            ]))
        elif page.spread == "right":
            images.append(_first_existing(folder, [
                f"wide_{page.page - 1:03d}.png", f"wide_{page.page - 1}.png",
            ]))
        else:
            images.append(_first_existing(folder, [
                f"page_{story_index:03d}.png", f"p{story_index:02d}.png",
                f"p{page.page:02d}.png",
            ]))
    return images


def _slug(text: str) -> str:
    keep = [c.lower() if c.isalnum() else "_" for c in text]
    return "".join(keep).strip("_")[:60] or "book"


if __name__ == "__main__":
    raise SystemExit(main())
