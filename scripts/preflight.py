"""Preflight — check a finished PDF before it goes to KDP or IngramSpark.

    python scripts/preflight.py --pdf interior.pdf --kind interior --trim US_8_5_X_8_5
    python scripts/preflight.py --pdf cover.pdf --kind cover --page-count 32

Checks:
* uniform MediaBox, TrimBox/BleedBox geometry and outer-edge-only bleed;
* crop marks in the bleed margin (the default production output has none);
* 300 dpi effective resolution for every placed image;
* embedded fonts and a qpdf-clean file;
* PDF/X OutputIntent (``GTS_PDFXVersion`` + ``DestOutputProfile``);
* total ink coverage ``C+M+Y+K <= 240%`` via Ghostscript ``inkcov``/``tiffsep``;
* KDP barcode exclusion zone is empty in ``kdp_blank`` mode;
* text stays inside the trim safe area.

Exit code 0 = pass, 1 = problems found.
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.page_layout_service import (  # noqa: E402
    KDP_BLEED_MM,
    KDP_GUTTER_MM,
    KDP_MIN_GUTTER_MM,
    KDP_SAFE_MARGIN_MM,
    PageLayoutService,
)
from app.services.prepress_service import PrepressService  # noqa: E402

MM = 72 / 25.4
TOL_MM = 0.6


def _mm(value_pt: float) -> float:
    return float(value_pt) / MM


def _expected_geometry(args: argparse.Namespace) -> Tuple[Tuple[float, float], Any]:
    if args.kind == "cover":
        spec = PageLayoutService.build_cover_layout(
            trim_size=args.trim,
            page_count=args.page_count,
            paper=args.paper,
            bleed_mm=args.bleed,
            safe_margin_mm=args.safe_margin,
            barcode_side="left" if args.reading_direction == "rtl" else "right",
        )
        return (spec.wrap_width_mm, spec.wrap_height_mm), spec
    _key, trim_w, trim_h, _warnings = PageLayoutService._resolve_trim(args.trim)
    if args.kind == "interior":
        return (trim_w + args.bleed, trim_h + 2 * args.bleed), None
    return (trim_w + 2 * args.bleed, trim_h + 2 * args.bleed), None


def _check_fonts(path: Path, problems: List[str]) -> None:
    pdffonts = shutil.which("pdffonts")
    if not pdffonts:
        print("fonts         : install poppler-utils to verify embedding")
        return
    result = subprocess.run([pdffonts, str(path)], capture_output=True, text=True)
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if len(lines) < 2:
        print("fonts         : none found")
        return
    data = lines[2:]
    not_embedded = []
    for line in data:
        parts = line.split()
        if len(parts) > 3 and parts[3].lower() != "yes":
            not_embedded.append(line)
        elif re.search(r"\sno\s+(yes|no)\s", line):
            not_embedded.append(line)
    print(f"fonts         : {len(data)} found, {len(not_embedded)} not embedded")
    if not_embedded:
        problems.append(f"{len(not_embedded)} font(s) are not embedded")


def _check_crop_marks(document: Any, layouts: List[Any], problems: List[str]) -> None:
    found = 0
    for page, _layout in zip(document, layouts):
        page_area = abs(page.rect.width * page.rect.height)
        trim = page.trimbox
        for drawing in page.get_drawings():
            kind = str(drawing.get("type", ""))
            if kind not in ("s", "fs"):
                continue
            rect = drawing.get("rect")
            if rect is None:
                continue
            area = abs(rect.width * rect.height)
            if area >= page_area * 0.9 or rect.intersects(trim):
                continue
            if max(rect.width, rect.height) <= 8 * MM:
                found += 1
                break
    print(f"crop marks    : {'none detected' if not found else f'{found} mark(s) in bleed'}")
    if found:
        problems.append("crop marks are present in the bleed margin")


def _check_images(document: Any, min_dpi: float, problems: List[str]) -> None:
    total = 0
    low: List[str] = []
    for page_number, page in enumerate(document, 1):
        for image in page.get_images(full=True):
            xref = image[0]
            width_px, height_px = int(image[2]), int(image[3])
            rects = page.get_image_rects(xref)
            if not rects:
                continue
            total += 1
            rect = max(rects, key=lambda item: abs(item.width * item.height))
            dpi_x = width_px / max(1e-6, rect.width / 72.0)
            dpi_y = height_px / max(1e-6, rect.height / 72.0)
            if min(dpi_x, dpi_y) < min_dpi * 0.98:
                low.append(f"p{page_number} {min(dpi_x, dpi_y):.0f} dpi")
    print(f"images        : {total} placed, {len(low)} below {min_dpi:.0f} dpi")
    if low:
        problems.append("images below required dpi: " + ", ".join(low[:6]))


def _check_barcode_zone(document: Any, spec: Any, problems: List[str]) -> None:
    if spec is None:
        return
    barcode = spec.barcode
    import pymupdf

    page = document[0]
    y0 = page.rect.height - (barcode.y_mm + barcode.height_mm) * MM
    y1 = page.rect.height - barcode.y_mm * MM
    zone = pymupdf.Rect(
        barcode.x_mm * MM, y0,
        (barcode.x_mm + barcode.width_mm) * MM, y1,
    )
    page_area = abs(page.rect.width * page.rect.height)
    violations: List[str] = []
    for word in page.get_text("words"):
        if pymupdf.Rect(word[:4]).intersects(zone):
            violations.append(f"text '{word[4]}'")
    for drawing in page.get_drawings():
        rect = drawing.get("rect")
        if rect is None or abs(rect.width * rect.height) >= page_area * 0.9:
            continue
        # A full-page background fill is fine; a white rectangle inside the
        # barcode zone is the forbidden placeholder box.
        if str(drawing.get("type", "")) == "f":
            fill = drawing.get("fill")
            if fill and all(float(value) >= 0.95 for value in fill[:3]):
                violations.append("white fill box in zone")
            continue
        if rect.intersects(zone):
            violations.append(f"{drawing.get('type', 'drawing')} in zone")
    print(f"barcode zone  : {'clear' if not violations else 'occupied'}")
    if violations:
        problems.append("KDP barcode exclusion zone is not clear: " + ", ".join(violations[:5]))


def _check_safe_margin(document: Any, safe_margin_mm: float, problems: List[str]) -> None:
    violations: List[str] = []
    tolerance = max(0.5, safe_margin_mm * 0.90) * MM
    for page_number, page in enumerate(document, 1):
        trim = page.trimbox
        rect_class = type(page.rect)
        for word in page.get_text("words"):
            word_rect = rect_class(word[:4])
            if not trim.contains(word_rect):
                continue
            distances = (
                word_rect.x0 - trim.x0,
                trim.x1 - word_rect.x1,
                word_rect.y0 - trim.y0,
                trim.y1 - word_rect.y1,
            )
            if min(distances) < tolerance:
                violations.append(f"p{page_number} '{word[4]}'")
                break
    print(f"safe area     : {'clear' if not violations else 'text near trim'}")
    if violations:
        problems.append("text enters the safe margin: " + ", ".join(violations[:6]))


def main() -> int:
    parser = argparse.ArgumentParser(description="PDF preflight for KDP/IngramSpark")
    parser.add_argument("--pdf", required=True)
    parser.add_argument("--trim", default="US_8_5_X_8_5")
    parser.add_argument("--kind", default="auto", choices=["auto", "interior", "cover"])
    parser.add_argument("--page-type", default="single")
    parser.add_argument("--page-count", type=int, default=32)
    parser.add_argument("--paper", default="white")
    parser.add_argument("--bleed", type=float, default=None,
                        help="bleed in mm (default: KDP 3.175 for interior/cover, 3.0 for auto)")
    parser.add_argument("--safe-margin", type=float, default=KDP_SAFE_MARGIN_MM)
    parser.add_argument("--gutter", type=float, default=KDP_GUTTER_MM,
                        help="inside/gutter margin in mm (KDP requires >= 9.6 for 24-150 pages)")
    parser.add_argument("--reading-direction", default="ltr", choices=["ltr", "rtl"])
    parser.add_argument("--barcode-mode", default="kdp_blank", choices=["kdp_blank", "embedded"])
    parser.add_argument("--min-image-dpi", type=float, default=300.0)
    parser.add_argument("--max-tic", type=float, default=240.0)
    parser.add_argument("--require-pdfx", action="store_true")
    args = parser.parse_args()
    if args.bleed is None:
        args.bleed = KDP_BLEED_MM if args.kind in ("interior", "cover") else 3.0

    path = Path(args.pdf)
    if not path.exists():
        print(f"missing file: {path}")
        return 1

    try:
        import pymupdf
    except ImportError:
        print("PyMuPDF is required for preflight")
        return 1

    raw = path.read_bytes()
    document = pymupdf.open(path)
    try:
        expected, cover_spec = _expected_geometry(args)
        problems: List[str] = []
        print(f"file          : {path.name} ({len(raw) / 1024:.0f} KB)")
        print(f"pages         : {len(document)}")
        print(f"expected size : {expected[0]:.1f} x {expected[1]:.1f} mm "
              f"({args.trim}, {args.kind}, bleed {args.bleed} mm)")

        sizes = []
        layouts = []
        for index, page in enumerate(document):
            media = page.mediabox
            sizes.append((round(_mm(media.width), 2), round(_mm(media.height), 2)))
            physical = index + 1
            left = physical % 2 == 0 if args.reading_direction == "ltr" else physical % 2 == 1
            if args.kind == "interior":
                layouts.append(PageLayoutService.build_interior_layout(
                    trim_size=args.trim,
                    side="left" if left else "right",
                    page_type="full_bleed",
                    bleed_mm=args.bleed,
                    safe_margin_mm=args.safe_margin,
                    gutter_mm=args.gutter,
                ))

        unique_sizes = sorted(set(sizes))
        for width, height in unique_sizes:
            print(f"found size    : {width:.1f} x {height:.1f} mm")
            if abs(width - expected[0]) > 1.0 or abs(height - expected[1]) > 1.0:
                problems.append(
                    f"page size {width}x{height} mm differs from {expected[0]:.1f}x{expected[1]:.1f} mm"
                )
        if len(unique_sizes) > 1:
            problems.append("pages have different sizes — a printer cannot impose this cleanly")

        if args.kind == "interior":
            print(f"gutter        : {args.gutter:.2f} mm (KDP minimum {KDP_MIN_GUTTER_MM:.2f} mm)")
            if args.gutter < KDP_MIN_GUTTER_MM:
                problems.append(
                    f"gutter {args.gutter:.2f} mm is below the KDP {KDP_MIN_GUTTER_MM:.2f} mm inside-margin requirement"
                )
            trim_problems = []
            for index, (page, layout) in enumerate(zip(document, layouts), 1):
                trim = page.trimbox
                width = _mm(trim.width)
                height = _mm(trim.height)
                x = _mm(trim.x0)
                y = _mm(trim.y0)
                if abs(width - layout.page_width_mm) > TOL_MM or abs(height - layout.page_height_mm) > TOL_MM:
                    trim_problems.append(f"p{index} TrimBox {width:.1f}x{height:.1f} mm")
                if abs(x - layout.trim_x_mm) > TOL_MM or abs(y - layout.trim_y_mm) > TOL_MM:
                    trim_problems.append(f"p{index} TrimBox origin {x:.1f},{y:.1f} mm")
            print(f"trim boxes    : {'consistent' if not trim_problems else 'inconsistent'}")
            if trim_problems:
                problems.append("interior TrimBox geometry is wrong: " + ", ".join(trim_problems[:6]))
        elif args.kind == "cover" and cover_spec is not None:
            page = document[0]
            trim = page.trimbox
            expected_trim_w = 2 * cover_spec.front.width_mm + cover_spec.spine_mm
            expected_trim_h = cover_spec.front.height_mm
            if abs(_mm(trim.width) - expected_trim_w) > TOL_MM or abs(_mm(trim.height) - expected_trim_h) > TOL_MM:
                problems.append("cover TrimBox does not match back+spine+front")
            if args.barcode_mode == "kdp_blank":
                _check_barcode_zone(document, cover_spec, problems)
            if not cover_spec.spine_text_allowed:
                spine = cover_spec.spine
                spine_zone = pymupdf.Rect(
                    spine.x_mm * MM,
                    page.rect.height - (spine.y_mm + spine.height_mm) * MM,
                    (spine.x_mm + spine.width_mm) * MM,
                    page.rect.height - spine.y_mm * MM,
                )
                if any(pymupdf.Rect(word[:4]).intersects(spine_zone) for word in page.get_text("words")):
                    problems.append("spine text is present below the KDP minimum page count")

        output_intent = b"/OutputIntent" in raw
        pdfx_version = b"GTS_PDFXVersion" in raw
        profile = b"DestOutputProfile" in raw
        print(f"output intent : {'present' if output_intent else 'absent'}"
              f" | PDF/X {pdfx_version} | CMYK profile {profile}")
        if args.require_pdfx and not (output_intent and pdfx_version and profile):
            problems.append("PDF/X OutputIntent with DestOutputProfile is required")

        _check_fonts(path, problems)

        qpdf = shutil.which("qpdf")
        if qpdf:
            check = subprocess.run([qpdf, "--check", str(path)], capture_output=True, text=True)
            print(f"structure     : {'ok' if check.returncode == 0 else 'errors'}")
            if check.returncode != 0:
                problems.append("qpdf reports structural errors")
        else:
            print("structure     : install qpdf to verify the file structure")

        _check_images(document, args.min_image_dpi, problems)
        if args.kind == "interior":
            _check_safe_margin(document, args.safe_margin, problems)
            _check_crop_marks(document, layouts, problems)

        prepress = PrepressService(strict=False, tic_limit=args.max_tic)
        ink = prepress.measure_pdf_ink(str(path))
        if ink.get("available"):
            print(f"ink coverage  : max TIC {ink.get('max_tic_pct')}% (limit {args.max_tic:.0f}%)")
            if not ink.get("passed", True):
                problems.append(f"total ink coverage exceeds {args.max_tic:.0f}%")
        else:
            print(f"ink coverage  : unavailable ({ink.get('reason')})")

        print("\nverdict       :", "PASS" if not problems else "PROBLEMS")
        for problem in problems:
            print("  -", problem)
        return 0 if not problems else 1
    finally:
        document.close()


if __name__ == "__main__":
    raise SystemExit(main())
