"""Build the complete library: picture book + coloring book + digital + listings.

    python scripts/produce_library.py                       # all five editions
    python scripts/produce_library.py --only en de          # a subset
    python scripts/produce_library.py --only en --art-dir art/  # real illustrations
    python scripts/produce_library.py --only en --writer    # StoryWriterService draft
    python scripts/produce_library.py --only en-de --no-art  # fast, flat backgrounds

Every edition is a 32-page trade picture book (24 story pages + front/back matter),
with the art bleeding to the page edge and text kept inside the safe area. Each story page
may be a single page or half of a double-page spread — decided by the book structure
service, not by chance.

Output per edition (output/library/<slug>/):
    CMYK PDF/X picture book · RGB screen PDF · EPUB 3 Fixed-Layout ·
    coloring book PDF (+ SVG vector pages) · wrap cover PDF · metadata.json ·
    KDP listing · Etsy listing · bundle zip
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app  # noqa: E402
from app.config import strict_production_enabled  # noqa: E402
from app.content.library_texts import REFRAIN, STORY, SUBTITLES, TITLES  # noqa: E402
from app.services.amazon_kdp_service import AmazonKDPService  # noqa: E402
from app.services.book_structure_service import (  # noqa: E402
    TRADE_STORY_PAGES,
    BookStructureService,
)
from app.services.ebook_service import EbookService  # noqa: E402
from app.services.editorial_review_service import EditorialReviewService  # noqa: E402
from app.services.etsy_service import EtsyService  # noqa: E402
from app.services.export_service import ExportService  # noqa: E402
from app.services.line_art_service import LineArtService  # noqa: E402
from app.services.llm_client import get_llm  # noqa: E402
from app.services.metadata_service import MetadataService  # noqa: E402
from app.services.placeholder_art_service import PlaceholderArtService  # noqa: E402
from app.services.prepress_service import PrepressService  # noqa: E402
from app.services.page_layout_service import KDP_BLEED_MM, PageLayoutService  # noqa: E402
from app.services.render_service import RenderService  # noqa: E402
from app.services.story_director_service import StoryDirectorService  # noqa: E402
from app.services.story_writer_service import StoryWriterService  # noqa: E402

AUTHOR = "TaleForge Studio"
TRIM = "US_8_5_X_8_5"
COLOR_TRIM = "US_8_5_X_8_5"
PAGE_PX = PageLayoutService.build_interior_layout(
    TRIM, side="right", bleed_mm=KDP_BLEED_MM
).page_px
SPREAD_PX = PageLayoutService.build_spread_canvas_layout(
    TRIM, bleed_mm=KDP_BLEED_MM
).page_px
IDEA = {
    "title": "Luna and the Lantern Forest",
    "setting": "A forest of lanterns at dusk",
    "world": "A forest where every path is lit by a shared lantern",
    "central_conflict": "Luna must give her own light to fill a dark lantern",
    "lesson_value": "Courage is choosing to share",
    "genre": "fantasy",
}
EDITIONS: Dict[str, Dict[str, Any]] = {
    "en":    {"primary": "en", "secondary": None, "price": 9.99, "digital": 3.99},
    "de":    {"primary": "de", "secondary": None, "price": 9.99, "digital": 3.99},
    "es":    {"primary": "es", "secondary": None, "price": 9.99, "digital": 3.99},
    "en-de": {"primary": "en", "secondary": "de", "price": 12.99, "digital": 4.99},
    "es-en": {"primary": "es", "secondary": "en", "price": 12.99, "digital": 4.99},
}


def gate(code: str) -> Dict[str, Any]:
    director = StoryDirectorService()
    brief = director.build_trade_brief(IDEA, 3, 8, language=code, refrain=REFRAIN[code])
    beats = [beat.name for beat in brief.beats for _ in beat.pages]
    pages = [
        {"page": i + 1, "text": text, "scene": text, "beat": beats[i],
         "refrain": REFRAIN[code] in text}
        for i, text in enumerate(STORY[code])
    ]
    return {"brief": brief, "beats": beats, "report": EditorialReviewService().review(pages, brief)}


# Art and line art depend on the scene, not on the language: build once, reuse everywhere.
_ART_CACHE: Dict[str, str] = {}
_LINE_CACHE: Dict[str, Dict[str, Any]] = {}


def _cached_art(art_service: PlaceholderArtService, scene: str, size_px, path: str) -> str:
    key = f"{size_px[0]}x{size_px[1]}:{scene[:80]}"
    if key not in _ART_CACHE:
        _ART_CACHE[key] = art_service.make_scene_art(scene, size_px, path)["path"]
    return _ART_CACHE[key]


def _cached_line(line_service: LineArtService, image: str, base: Path) -> Dict[str, Any]:
    if image not in _LINE_CACHE:
        line = line_service.to_line_art(image, str(base / f"{Path(image).stem}_line.png"),
                                        thickness=4, detail=0.55)
        vector = line_service.vectorize(line.path, str(base / f"{Path(image).stem}_line.svg"))
        printed = line_service.prepare_for_print(line.path, str(base / f"{Path(image).stem}_print.png"))
        _LINE_CACHE[image] = {"print": printed["path"], "svg": vector["path"],
                              "vectorized": vector["vectorized"]}
    return _LINE_CACHE[image]


def build_market(dataset_dir: str):
    """SEO from real market data, for the real title of each edition (data-first default)."""
    try:
        from app.services.market_research_service import MarketResearchService
        from app.services.niche_service import NicheService

        market = MarketResearchService(dataset_dir)
        index = market.build_index()
        if index.basis != "dataset" or index.items == 0:
            print("  market: no dataset — keywords fall back to the built-in rules "
                  "(run: python scripts/market_brief.py --fetch auto)")
            return None
        print("  market: %s titles analysed (%s)" % (index.items, ", ".join(index.sources[:2])))
        return NicheService(dataset_dir, market)
    except Exception as exc:
        print(f"  market: unavailable ({type(exc).__name__}) — using built-in keyword rules")
        return None


def _first_existing(folder: Optional[Path], names: List[str]) -> Optional[str]:
    if folder is None:
        return None
    for name in names:
        candidate = folder / name
        if candidate.exists():
            return str(candidate)
    return None


def _external_art(folder: Path, page, story_index: int, last_wide: Optional[str]) -> Optional[str]:
    if page.spread == "right":
        return last_wide or _first_existing(folder, [
            f"wide_{page.page - 1:03d}.png", f"wide_{page.page - 1}.png",
        ])
    if page.spread == "left":
        return _first_existing(folder, [
            f"wide_{page.page:03d}.png", f"wide_{page.page}.png",
            f"page_{story_index:03d}.png",
        ])
    return _first_existing(folder, [
        f"page_{story_index:03d}.png", f"p{story_index:02d}.png",
        f"p{page.page:02d}.png",
    ])


def _cover_art(folder: Optional[Path], side: str) -> Optional[str]:
    if folder is None:
        return None
    for name in (f"cover_{side}.png", f"cover-{side}.png", f"{side}_cover.png"):
        candidate = folder / name
        if candidate.exists():
            return str(candidate)
    return None


def build_edition(name: str, out_root: Path, art_service: PlaceholderArtService,
                  line_service: LineArtService, with_art: bool, force: bool,
                  market: Optional[Any] = None, art_source: Optional[Path] = None,
                  use_writer: bool = False, prepress: Optional[PrepressService] = None,
                  reading_direction: str = "ltr", embed_barcode: bool = False,
                  isbn: str = "") -> Dict[str, Any]:
    spec = EDITIONS[name]
    primary, secondary = spec["primary"], spec["secondary"]
    if use_writer and secondary:
        raise ValueError("--writer supports single-language editions only (en, de, es)")

    if use_writer:
        brief = StoryDirectorService().build_trade_brief(
            IDEA, 3, 8, language=primary, refrain=REFRAIN[primary]
        )
        written = StoryWriterService(get_llm()).write(
            brief,
            IDEA,
            characters=[
                {"name": "Luna", "role": "young explorer"},
                {"name": "Pip", "role": "lantern spirit companion"},
            ],
            use_llm=True,
        )
        story_primary = [str(page["text"]) for page in written["pages"]]
        if len(story_primary) != TRADE_STORY_PAGES:
            raise ValueError(
                f"writer returned {len(story_primary)} story pages; expected {TRADE_STORY_PAGES}"
            )
        beats = [str(page.get("beat", "")) for page in written["pages"]]
        scenes_primary = [str(page.get("scene", page.get("text", ""))) for page in written["pages"]]
        report = EditorialReviewService().review(written["pages"], brief)
        gates = {primary: {"brief": brief, "beats": beats, "report": report}}
        primary_title = str(written.get("title") or TITLES[primary])
    else:
        gates = {code: gate(code) for code in {primary, secondary or primary}}
        story_primary = list(STORY[primary])
        scenes_primary = list(story_primary)
        beats = gates[primary]["beats"]
        primary_title = TITLES[primary]

    failures = {code: g["report"].passed for code, g in gates.items()}
    if not all(failures.values()) and not force:
        return {"edition": name, "skipped": True,
                "errors": {c: [f.message for f in g["report"].findings if f.severity == "error"][:4]
                           for c, g in gates.items()}}

    folder = out_root / f"luna-{name}"
    folder.mkdir(parents=True, exist_ok=True)
    art_dir = folder / "art"
    line_dir = folder / "line_art"

    structure = BookStructureService().build(
        title=primary_title,
        story=story_primary,
        language=primary,
        subtitle=SUBTITLES[primary],
        author=AUTHOR,
        story_secondary=STORY[secondary] if secondary else None,
        language_secondary=secondary or "",
        beats=beats,
        scenes=scenes_primary,
        reading_direction=reading_direction,
    )

    images: List[Optional[str]] = []
    coloring_pages: List[Dict[str, Any]] = []
    last_wide: Optional[str] = None
    story_index = 0

    for page in structure.pages:
        if page.kind != "story":
            images.append(None)
            continue

        story_index += 1
        if art_source:
            image = _external_art(art_source, page, story_index, last_wide)
            if page.spread == "left":
                last_wide = image
        elif with_art:
            if page.spread == "left":
                last_wide = _cached_art(art_service, page.scene, SPREAD_PX, str(art_dir / f"wide_{page.page}.png"))
                image = last_wide
            elif page.spread == "right":
                image = last_wide
            else:
                image = _cached_art(art_service, page.scene, PAGE_PX, str(art_dir / f"p{page.page:02d}.png"))
        else:
            image = None
        images.append(image)

        # The right half of a spread shares the left image; render it once in
        # the coloring book, not twice.
        if image and page.spread != "right":
            line = _cached_line(line_service, image, line_dir)
            coloring_pages.append({"page": page.page, "image": line["print"],
                                   "svg": line["svg"], "vectorized": line["vectorized"]})

    renderer = RenderService(str(folder))
    picture_book = renderer.render_picture_book_pdf(
        [page.to_dict() for page in structure.pages],
        output_name=f"luna_{name}_picture_book.pdf",
        title=primary_title,
        trim_size=TRIM,
        page_images=images,
        reading_direction=reading_direction,
        prepress=prepress,
    )
    coloring_pdf = renderer.render_coloring_book_pdf(
        [{"kind": "title", "text": SUBTITLES[primary]}] + coloring_pages,
        output_name=f"luna_{name}_coloring_book.pdf",
        title=f"{primary_title} — Coloring Book",
        trim_size=COLOR_TRIM,
    )

    digital_title = primary_title if not secondary else f"{primary_title} / {TITLES[secondary]}"
    front_cover = _cover_art(art_source, "front") or _cover_art(art_dir, "front")
    back_cover = _cover_art(art_source, "back") or _cover_art(art_dir, "back")
    digital_pdf = renderer.render_screen_pdf(
        [page.to_dict() for page in structure.pages],
        output_name=f"luna_{name}_digital.pdf",
        title=digital_title,
        author=AUTHOR,
        trim_size=TRIM,
        page_images=images,
        cover_image=front_cover,
        reading_direction=reading_direction,
    )
    epub = EbookService.create_epub(
        digital_title,
        output_path=str(folder / f"luna_{name}.epub"),
        author=AUTHOR,
        language=primary,
        cover_image=front_cover,
        pages=[page.to_dict() for page in structure.pages],
        page_images=images,
        trim_size=TRIM,
        reading_direction=reading_direction,
    )

    cover = renderer.render_wrap_cover_pdf(
        title=digital_title,
        subtitle=SUBTITLES[primary],
        author=AUTHOR,
        back_blurb=(f"{digital_title}. {SUBTITLES[primary]}. {structure.page_count} pages, 8.5x8.5 in, 300 dpi, "
                    "full-bleed colour interior."),
        page_count=structure.page_count,
        crop_marks=False,
        output_name=f"luna_{name}_cover_wrap.pdf",
        front_image=front_cover,
        back_image=back_cover,
        barcode_mode="embedded" if embed_barcode else "kdp_blank",
        isbn=isbn,
        reading_direction=reading_direction,
        prepress=prepress,
    )

    metadata = MetadataService.create_metadata(
        product_id=f"luna-{name}", title=digital_title,
        subtitle=SUBTITLES[primary], category="Picture Book",
        age_group="3-8", language=primary, price=spec["price"], page_count=structure.page_count,
        keywords=(market.keywords(digital_title)["kdp"] if (market and primary == "en") else None),
    )
    meta_path = folder / "metadata.json"
    meta_path.write_text(metadata.to_json(), encoding="utf-8")

    kdp_listing = AmazonKDPService.build_listing({
        "title": digital_title, "subtitle": SUBTITLES[primary],
        "description": metadata.listing_description, "keywords": metadata.seo_keywords,
        "language": primary, "price": spec["price"], "page_count": structure.page_count,
        "trim_size": "8.5x8.5", "age_range": "3-8",
    })
    kdp = kdp_listing.to_dict() if hasattr(kdp_listing, "to_dict") else vars(kdp_listing)
    (folder / "kdp_listing.json").write_text(json.dumps(kdp, ensure_ascii=False, indent=2), encoding="utf-8")

    etsy_listing = EtsyService.build_listing({
        "title": f"{digital_title} — printable picture book PDF",
        "description": metadata.listing_description,
        "tags": metadata.seo_keywords, "price": spec["digital"],
    })
    etsy = etsy_listing.to_dict() if hasattr(etsy_listing, "to_dict") else vars(etsy_listing)
    (folder / "etsy_listing.json").write_text(json.dumps(etsy, ensure_ascii=False, indent=2), encoding="utf-8")

    bundle = ExportService(str(folder)).create_bundle(
        f"luna_{name}", [picture_book, digital_pdf, epub, coloring_pdf, cover["path"], str(meta_path)],
        metadata=json.loads(meta_path.read_text(encoding="utf-8")),
    )

    return {
        "edition": name,
        "languages": [primary] + ([secondary] if secondary else []),
        "title": digital_title,
        "pages": structure.page_count,
        "spreads": structure.spread_pairs,
        "spread_count": len(structure.spread_pairs),
        "pacing": structure.pacing,
        "barcode": cover.get("barcode"),
        "prepress": cover.get("prepress"),
        "editorial_score": round(sum(g["report"].score for g in gates.values()) / len(gates), 2),
        "gates_passed": all(failures.values()),
        "picture_book": picture_book,
        "digital_pdf": digital_pdf,
        "coloring_book": coloring_pdf,
        "coloring_pages": len(coloring_pages),
        "vectorized_pages": sum(1 for page in coloring_pages if page.get("vectorized")),
        "cover": cover["path"],
        "epub": epub,
        "metadata": str(meta_path),
        "kdp": str(folder / "kdp_listing.json"),
        "etsy": str(folder / "etsy_listing.json"),
        "bundle": bundle,
        "folder": str(folder),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Produce the full library")
    parser.add_argument("--only", nargs="*", choices=list(EDITIONS), help="editions to build")
    parser.add_argument("--out", default=None)
    parser.add_argument("--no-art", action="store_true", help="skip illustrations (fast dry run)")
    parser.add_argument("--art-dir", default=None,
                        help="folder of real illustrations (page_001.png / wide_17.png)")
    parser.add_argument("--writer", action="store_true",
                        help="write single-language editions with StoryWriterService")
    parser.add_argument("--force", action="store_true", help="publish even if the editorial gate fails")
    parser.add_argument("--allow-placeholder", action="store_true",
                        help="allow PlaceholderArtService in strict production")
    parser.add_argument("--demo", action="store_true",
                        help="explicit demo exception: allow placeholder art")
    parser.add_argument("--no-market", action="store_true",
                        help="ignore the market brief (default: use its keywords when present)")
    parser.add_argument("--reading-direction", default="ltr", choices=["ltr", "rtl"])
    parser.add_argument("--embed-barcode", action="store_true",
                        help="draw a vector ISBN-13/EAN-13 barcode on each cover")
    parser.add_argument("--isbn", default="", help="ISBN-13 for --embed-barcode")
    parser.add_argument("--no-prepress", action="store_true",
                        help="skip CMYK/PDF-X normalization (draft only)")
    args = parser.parse_args()

    art_source = Path(args.art_dir) if args.art_dir else None
    if art_source and not art_source.is_dir():
        parser.error(f"--art-dir does not exist: {art_source}")
    placeholder_allowed = args.allow_placeholder or args.demo
    if strict_production_enabled() and not args.no_art and art_source is None and not placeholder_allowed:
        parser.error(
            "STRICT_PRODUCTION refuses PlaceholderArtService; pass --art-dir, "
            "--allow-placeholder, or --demo explicitly"
        )

    app = create_app()
    with app.app_context():
        out_root = Path(args.out or (Path(app.config["OUTPUT_DIR"]) / "library"))
        out_root.mkdir(parents=True, exist_ok=True)
        art_service = PlaceholderArtService(allow_in_strict=placeholder_allowed)
        line_service = LineArtService()
        prepress = None if args.no_prepress else PrepressService()
        if prepress:
            status = prepress.status()
            print(f"prepress: CMYK {status['cmyk_profile'] or 'MISSING'} | TIC <= {prepress.tic_limit:.0f}%")
        market = None if args.no_market else build_market(
            app.config.get("KAGGLE_DATASET_PATH", "./secure_data/datasets"))

        wanted = args.only or list(EDITIONS)
        if args.writer and any(EDITIONS[name]["secondary"] for name in wanted):
            parser.error("--writer supports single-language editions only; use --only en, --only de, or --only es")
        results = []
        for name in wanted:
            started = time.time()
            print(f"\n=== {name} ===")
            result = build_edition(name, out_root, art_service, line_service, not args.no_art,
                                   args.force, market, art_source=art_source,
                                   use_writer=args.writer, prepress=prepress,
                                   reading_direction=args.reading_direction,
                                   embed_barcode=args.embed_barcode, isbn=args.isbn)
            result["seconds"] = round(time.time() - started, 1)
            results.append(result)
            if result.get("skipped"):
                print(f"  SKIPPED: {result['errors']}")
            else:
                print(f"  {result['pages']} pages | {result['spread_count']} spreads | "
                      f"coloring {result['coloring_pages']} pages ({result['vectorized_pages']} SVG) | "
                      f"gate {result['editorial_score']} | {result['seconds']}s")
                print(f"  digital: {result['digital_pdf']} | EPUB: {result['epub']}")

        index = {
            "story": IDEA["title"],
            "languages": ["en", "de", "es"],
            "author": AUTHOR,
            "editions": results,
            "available": {
                "picture_book_pages": 32,
                "story_pages": 24,
                "front_matter": ["half-title", "title page", "copyright", "dedication"],
                "back_matter": ["the end", "about the author", "colophon/activity", "final blank"],
                "trim": TRIM,
                "coloring_trim": COLOR_TRIM,
            },
        }
        (out_root / "library_index.json").write_text(
            json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
        built = [r for r in results if not r.get("skipped")]
        print(f"\nlibrary: {len(built)} editions built, {len(results) - len(built)} skipped")
        print(f"index  : {out_root / 'library_index.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
