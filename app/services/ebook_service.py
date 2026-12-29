"""Digital exports: EPUB 3 Fixed-Layout and plain-text helpers."""
from __future__ import annotations

import html
import io
import os
import posixpath
import re
import shutil
import subprocess
import uuid
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from defusedxml import ElementTree as ET
from defusedxml.common import DefusedXmlException

from PIL import Image, ImageDraw, ImageOps

from app.config import strict_production_enabled
from app.services.fonts import get_font_book
from app.services.page_layout_service import KDP_BLEED_MM, PageLayoutService

XML_DECL = '<?xml version="1.0" encoding="utf-8"?>'
XHTML_NS = "http://www.w3.org/1999/xhtml"
OPF_NS = "http://www.idpf.org/2007/opf"
DC_NS = "http://purl.org/dc/elements/1.1/"
EPUB_NS = "http://www.idpf.org/2007/ops"
XML_NS = "http://www.w3.org/XML/1998/namespace"
CONTAINER_NS = "urn:oasis:names:tc:opendocument:xmlns:container"

VIEWPORT_WIDTH = 1200
FONT_CSS_FAMILIES = {
    "andika": "Andika",
    "amiri": "Amiri",
    "dejavu": "DejaVu Sans",
    "noto": "Noto Sans",
}


class EbookValidationError(RuntimeError):
    """Raised when an EPUB 3 Fixed-Layout package fails a normative check."""


def _parse_xml(payload: bytes) -> Any:
    """Parse an EPUB XML member while rejecting DTDs and entity declarations."""
    try:
        return ET.fromstring(payload)
    except DefusedXmlException as exc:
        raise ET.ParseError(f"unsafe XML rejected: {exc}") from exc


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _namespace(tag: str) -> str:
    return tag[1:].split("}", 1)[0] if tag.startswith("{") else ""


def _attr(element: ET.Element, name: str, namespace: str = "") -> str:
    key = f"{{{namespace}}}{name}" if namespace else name
    return element.attrib.get(key, "")


def _viewport_for_trim(trim_size: str) -> Tuple[int, int]:
    _key, trim_w, trim_h, _warnings = PageLayoutService._resolve_trim(trim_size)
    width = VIEWPORT_WIDTH
    height = max(1, int(round(width * trim_h / trim_w)))
    return width, height


def _label_for_page(page: Dict[str, Any], index: int) -> str:
    kind = str(page.get("kind", "story") or "story")
    labels = {
        "half_title": "Half-title",
        "title_page": "Title page",
        "copyright": "Copyright",
        "dedication": "Dedication",
        "the_end": "The End",
        "about_author": "About the Author",
        "colophon": "Colophon",
        "final_blank": "Final page",
    }
    if kind in labels:
        return labels[kind]
    return f"Page {page.get('page', index + 1)}"


def _alt_for_page(page: Dict[str, Any], title: str, index: int) -> str:
    text = str(page.get("scene") or page.get("text") or "").strip()
    if not text:
        text = f"Illustration for page {index + 1} of {title}"
    text = re.sub(r"\s+", " ", text)
    if len(text) > 180:
        text = text[:177].rstrip() + "..."
    return text


def _paragraphs(text: str) -> str:
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    if not lines:
        return ""
    return "".join(f"<p>{html.escape(line)}</p>" for line in lines)


class EbookService:
    last_validation_report: Dict[str, Any] = {}

    @staticmethod
    def create_ebook_from_text(title: str, paragraphs: List[str], output_path: str) -> str:
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(f"{title}\n\n" + "\n\n".join(paragraphs), encoding="utf-8")
        return str(output)

    @staticmethod
    def create_epub(
        title: str,
        paragraphs: Optional[List[str]] = None,
        output_path: str = "book.epub",
        author: str = "TaleForge Studio",
        language: str = "en",
        cover_image: Optional[str] = None,
        pages: Optional[Sequence[Dict[str, Any]]] = None,
        page_images: Optional[Sequence[Optional[str]]] = None,
        trim_size: str = "US_8_5_X_8_5",
        reading_direction: str = "ltr",
        strict: Optional[bool] = None,
        image_quality: int = 80,
        max_epub_bytes: int = 15_500_000,
    ) -> str:
        """Build a print-quality EPUB 3 Fixed-Layout picture book.

        ``pages`` is the BookStructure page list (or any list of page dicts with
        ``page``/``kind``/``text``/``spread``/``spread_text``). ``page_images`` is
        aligned with ``pages``. When only ``paragraphs`` are supplied, each
        paragraph becomes a text-only fixed-layout page; that keeps the legacy
        API valid without pretending to have illustrations.
        """
        strict = strict_production_enabled() if strict is None else bool(strict)
        direction = "rtl" if str(reading_direction).lower() == "rtl" else "ltr"
        page_dicts = EbookService._normalise_pages(pages, paragraphs, title, direction, language)
        image_paths = list(page_images or [])
        if len(image_paths) < len(page_dicts):
            image_paths.extend([None] * (len(page_dicts) - len(image_paths)))

        existing_images = [
            path for path in image_paths
            if path and Path(path).exists()
        ]
        if strict and not cover_image:
            raise EbookValidationError(
                "STRICT_PRODUCTION requires a real cover image for the EPUB 3 Fixed-Layout export"
            )
        if strict and not existing_images:
            raise EbookValidationError(
                "STRICT_PRODUCTION requires at least one interior illustration for the EPUB export"
            )

        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        book_id = str(uuid.uuid4())
        modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        viewport = _viewport_for_trim(trim_size)
        viewport_content = f"width={viewport[0]}, height={viewport[1]}"
        image_count = len(existing_images) + 1
        image_budget = max(
            100_000,
            min(420_000, int(max_epub_bytes * 0.72) // max(1, image_count)),
        )

        fonts = EbookService._font_assets()
        cover_side = "left" if direction == "rtl" else "right"
        cover_layout = PageLayoutService.build_interior_layout(
            trim_size=trim_size,
            side=cover_side,
            page_type="full_bleed",
            bleed_mm=KDP_BLEED_MM,
        )
        cover_bytes = EbookService._cover_bytes(
            cover_image,
            title,
            author,
            viewport,
            strict=strict,
            quality=image_quality,
            max_bytes=image_budget,
            crop_box=cover_layout.trim_box_px,
            expected_size=cover_layout.page_px,
        )
        images: Dict[str, bytes] = {"images/cover.jpg": cover_bytes}
        page_image_hrefs: List[Optional[str]] = []
        for index, (page, image_path) in enumerate(zip(page_dicts, image_paths), start=1):
            href = None
            if image_path and Path(image_path).exists():
                split_side = None
                if page.get("spread") in ("left", "right") and index < len(page_dicts):
                    neighbour_index = index if page.get("spread") == "left" else index - 2
                    if 0 <= neighbour_index < len(image_paths):
                        neighbour = image_paths[neighbour_index]
                        if neighbour and Path(neighbour).exists() and Path(neighbour).resolve() == Path(image_path).resolve():
                            split_side = str(page.get("spread"))
                href = f"images/page-{index:03d}.jpg"
                if split_side in ("left", "right"):
                    spread_layout = PageLayoutService.build_spread_canvas_layout(
                        trim_size=trim_size, bleed_mm=KDP_BLEED_MM
                    )
                    x0, y0, x1, y1 = spread_layout.trim_box_px
                    half_width = (x1 - x0) // 2
                    crop_box = (
                        (x0, y0, x0 + half_width, y1)
                        if split_side == "left"
                        else (x0 + half_width, y0, x1, y1)
                    )
                    expected_size = spread_layout.page_px
                else:
                    physical_page = int(page.get("page", index) or index)
                    odd_page = physical_page % 2 == 1
                    rtl = direction == "rtl"
                    outer_side = "left" if odd_page == rtl else "right"
                    page_layout = PageLayoutService.build_interior_layout(
                        trim_size=trim_size,
                        side=outer_side,
                        page_type="full_bleed",
                        bleed_mm=KDP_BLEED_MM,
                    )
                    crop_box = page_layout.trim_box_px
                    expected_size = page_layout.page_px
                images[href] = EbookService._image_bytes(
                    image_path,
                    viewport,
                    split_side=split_side,
                    quality=image_quality,
                    max_bytes=image_budget,
                    crop_box=crop_box,
                    expected_size=expected_size,
                    strict=strict,
                )
            page_image_hrefs.append(href)

        docs: Dict[str, bytes] = {}
        docs["pages/cover.xhtml"] = EbookService._cover_xhtml(
            title, author, viewport_content, language, direction
        ).encode("utf-8")
        for index, page in enumerate(page_dicts, start=1):
            docs[f"pages/page-{index:03d}.xhtml"] = EbookService._page_xhtml(
                page, index, page_image_hrefs[index - 1], viewport_content,
                language, direction, title,
            ).encode("utf-8")
        docs["nav.xhtml"] = EbookService._nav_xhtml(
            title, page_dicts, language, direction, viewport_content
        ).encode("utf-8")
        docs["styles/book.css"] = EbookService._css(fonts, viewport).encode("utf-8")
        docs["content.opf"] = EbookService._opf(
            title, author, language, direction, book_id, modified,
            page_dicts, page_image_hrefs, fonts,
        ).encode("utf-8")
        docs["META-INF/container.xml"] = EbookService._container().encode("utf-8")

        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
            for name, data in docs.items():
                target = name if name.startswith("META-INF/") else f"OEBPS/{name}"
                archive.writestr(target, data, compress_type=zipfile.ZIP_DEFLATED)
            for href, data in images.items():
                archive.writestr(f"OEBPS/{href}", data, compress_type=zipfile.ZIP_DEFLATED)
            for family, weights in fonts.items():
                for weight, path in weights.items():
                    archive.write(
                        path,
                        f"OEBPS/fonts/{Path(path).name}",
                        compress_type=zipfile.ZIP_DEFLATED,
                    )

        report = EbookService.validate_epub_fxl(
            str(output),
            require_images=bool(existing_images),
            require_fonts=bool(fonts),
            require_cover=True,
        )
        size_bytes = output.stat().st_size
        report["size_bytes"] = size_bytes
        report["size_mb"] = round(size_bytes / (1024 * 1024), 2)
        report["within_send_to_kindle_limit"] = size_bytes <= max_epub_bytes
        report["max_epub_bytes"] = max_epub_bytes
        EbookService.last_validation_report = report
        if not report["passed"]:
            details = "; ".join(report["errors"][:8])
            raise EbookValidationError(f"EPUB 3 Fixed-Layout validation failed: {details}")
        return str(output)

    # ------------------------------------------------------------------ inputs
    @staticmethod
    def _normalise_pages(
        pages: Optional[Sequence[Dict[str, Any]]],
        paragraphs: Optional[List[str]],
        title: str,
        direction: str,
        language: str,
    ) -> List[Dict[str, Any]]:
        if pages:
            result = []
            for index, page in enumerate(pages, start=1):
                if hasattr(page, "to_dict"):
                    page = page.to_dict()
                item = dict(page)
                item.setdefault("page", index)
                item.setdefault("kind", "story")
                item.setdefault("reading_direction", direction)
                result.append(item)
            return result
        values = [str(item) for item in (paragraphs or []) if str(item).strip()]
        if not values:
            values = [title]
        return [
            {
                "page": index,
                "kind": "story",
                "text": value,
                "scene": value,
                "spread": "",
                "spread_text": True,
                "reading_direction": direction,
                "language": language,
            }
            for index, value in enumerate(values, start=1)
        ]

    @staticmethod
    def _font_assets() -> Dict[str, Dict[str, str]]:
        book = get_font_book()
        assets: Dict[str, Dict[str, str]] = {}
        for family, weights in book.registered_files.items():
            if family not in FONT_CSS_FAMILIES:
                continue
            unique: Dict[str, str] = {}
            seen_paths: set = set()
            for weight, path in weights.items():
                if path in seen_paths:
                    continue
                seen_paths.add(path)
                unique[weight] = path
            assets[family] = unique
        return assets

    # ------------------------------------------------------------------ images
    @staticmethod
    def _fit_image(image: Image.Image, viewport: Tuple[int, int]) -> Image.Image:
        image = ImageOps.exif_transpose(image).convert("RGB")
        return ImageOps.fit(
            image, viewport, method=Image.Resampling.LANCZOS, centering=(0.5, 0.5)
        )

    @staticmethod
    def _jpeg_bytes(
        image: Image.Image,
        quality: int = 80,
        max_bytes: Optional[int] = None,
    ) -> bytes:
        def encode(candidate: Image.Image, level: int) -> bytes:
            buffer = io.BytesIO()
            candidate.save(
                buffer, format="JPEG", quality=level,
                optimize=True, progressive=True,
            )
            return buffer.getvalue()

        data = b""
        for level in (quality, 76, 72, 68, 64, 60, 56):
            data = encode(image, level)
            if max_bytes is None or len(data) <= max_bytes:
                return data
        scaled = image.copy()
        while max_bytes is not None and len(data) > max_bytes and min(scaled.size) > 320:
            scaled.thumbnail(
                (max(320, int(scaled.width * 0.85)), max(320, int(scaled.height * 0.85))),
                Image.Resampling.LANCZOS,
            )
            data = encode(scaled, 70)
        return data

    @staticmethod
    def _image_bytes(
        source: str,
        viewport: Tuple[int, int],
        split_side: Optional[str] = None,
        quality: int = 80,
        max_bytes: Optional[int] = None,
        crop_box: Optional[Tuple[int, int, int, int]] = None,
        expected_size: Optional[Tuple[int, int]] = None,
        strict: bool = False,
    ) -> bytes:
        with Image.open(source) as handle:
            image = ImageOps.exif_transpose(handle).convert("RGB")
        layout_matches = True
        if expected_size is not None:
            layout_matches = (
                abs(image.width - expected_size[0]) <= 1
                and abs(image.height - expected_size[1]) <= 1
            )
            if strict and not layout_matches:
                raise EbookValidationError(
                    f"EPUB image geometry mismatch for {source}: "
                    f"expected {expected_size[0]}x{expected_size[1]}, "
                    f"received {image.width}x{image.height}"
                )
        if crop_box is not None and layout_matches:
            x0, y0, x1, y1 = crop_box
            x0 = max(0, x0)
            y0 = max(0, y0)
            x1 = min(image.width, x1)
            y1 = min(image.height, y1)
            if x1 <= x0 or y1 <= y0:
                if strict:
                    raise EbookValidationError(f"EPUB trim crop is outside image bounds: {source}")
            else:
                image = image.crop((x0, y0, x1, y1))
        elif split_side in ("left", "right") and (crop_box is None or not layout_matches):
            # Backward-compatible split for non-strict legacy callers with old-sized spreads.
            width, height = image.size
            half = width // 2
            box = (0, 0, half, height) if split_side == "left" else (width - half, 0, width, height)
            image = image.crop(box)
        return EbookService._jpeg_bytes(
            EbookService._fit_image(image, viewport), quality=quality, max_bytes=max_bytes
        )

    @staticmethod
    def _cover_bytes(
        cover_image: Optional[str],
        title: str,
        author: str,
        viewport: Tuple[int, int],
        strict: bool = False,
        quality: int = 80,
        max_bytes: Optional[int] = None,
        crop_box: Optional[Tuple[int, int, int, int]] = None,
        expected_size: Optional[Tuple[int, int]] = None,
    ) -> bytes:
        if cover_image and Path(cover_image).exists():
            return EbookService._image_bytes(
                cover_image,
                viewport,
                quality=quality,
                max_bytes=max_bytes,
                crop_box=crop_box,
                expected_size=expected_size,
                strict=strict,
            )
        if strict:
            raise EbookValidationError("STRICT_PRODUCTION requires a cover image file")
        width, height = viewport
        image = Image.new("RGB", (width, height), "#F4E0C0")
        draw = ImageDraw.Draw(image)
        draw.ellipse((-width * 0.25, height * 0.55, width * 0.7, height * 1.2), fill="#D9A441")
        draw.ellipse((width * 0.55, -height * 0.15, width * 1.2, height * 0.5), fill="#2F4858")
        draw.ellipse((width * 0.62, height * 0.18, width * 0.9, height * 0.46), fill="#F4E0C0")
        return EbookService._jpeg_bytes(image, quality=quality, max_bytes=max_bytes)

    # ------------------------------------------------------------------ XHTML
    @staticmethod
    def _xhtml_document(
        title: str,
        language: str,
        direction: str,
        viewport_content: str,
        body: str,
        css_href: str,
    ) -> str:
        return "\n".join(
            [
                XML_DECL,
                "<!DOCTYPE html>",
                f'<html xmlns="{XHTML_NS}" xmlns:epub="{EPUB_NS}" '
                f'lang="{html.escape(language)}" xml:lang="{html.escape(language)}" dir="{direction}">',
                "<head>",
                '<meta charset="utf-8"/>',
                f'<meta name="viewport" content="{viewport_content}"/>',
                f"<title>{html.escape(title)}</title>",
                f'<link rel="stylesheet" type="text/css" href="{css_href}"/>',
                "</head>",
                f'<body class="{direction}">{body}</body>',
                "</html>",
            ]
        )

    @staticmethod
    def _cover_xhtml(
        title: str, author: str, viewport_content: str, language: str, direction: str
    ) -> str:
        body = (
            f'<div class="page cover"><img class="page-art" src="../images/cover.jpg" '
            f'alt="Front cover of {html.escape(title)}"/>'
            f'<div class="cover-title"><h1>{html.escape(title)}</h1>'
            f"<p>{html.escape(author)}</p></div></div>"
        )
        return EbookService._xhtml_document(
            f"Cover — {title}", language, direction, viewport_content, body, "../styles/book.css"
        )

    @staticmethod
    def _page_xhtml(
        page: Dict[str, Any],
        index: int,
        image_href: Optional[str],
        viewport_content: str,
        default_language: str,
        default_direction: str,
        book_title: str,
    ) -> str:
        language = str(page.get("language", default_language) or default_language)
        direction = "rtl" if str(page.get("reading_direction", default_direction)).lower() == "rtl" else "ltr"
        alt = _alt_for_page(page, book_title, index)
        art = (
            f'<img class="page-art" src="../{html.escape(image_href)}" alt="{html.escape(alt)}"/>'
            if image_href else '<div class="paper"></div>'
        )
        primary = _paragraphs(str(page.get("text", "") or ""))
        secondary = _paragraphs(str(page.get("text_secondary", "") or ""))
        secondary_lang = html.escape(str(page.get("language_secondary", "") or "de"))
        text = ""
        if primary or secondary:
            text = '<div class="text-panel">'
            text += primary
            if secondary:
                text += f'<div class="secondary" lang="{secondary_lang}" xml:lang="{secondary_lang}">{secondary}</div>'
            text += "</div>"
        body = f'<div class="page">{art}{text}</div>'
        return EbookService._xhtml_document(
            _label_for_page(page, index - 1), language, direction,
            viewport_content, body, "../styles/book.css",
        )

    @staticmethod
    def _nav_xhtml(
        title: str, pages: Sequence[Dict[str, Any]], language: str, direction: str,
        viewport_content: str,
    ) -> str:
        toc_items = ['<li><a href="pages/cover.xhtml">Cover</a></li>']
        for index, page in enumerate(pages, start=1):
            toc_items.append(
                f'<li><a href="pages/page-{index:03d}.xhtml">{html.escape(_label_for_page(page, index - 1))}</a></li>'
            )
        first_story = next(
            (index for index, page in enumerate(pages, start=1) if str(page.get("kind", "story")) == "story"),
            1,
        )
        body = (
            '<nav epub:type="toc" id="toc"><h1>Contents</h1><ol>'
            + "".join(toc_items)
            + "</ol></nav>"
            '<nav epub:type="landmarks" id="landmarks" hidden="hidden"><h2>Landmarks</h2><ol>'
            '<li><a epub:type="cover" href="pages/cover.xhtml">Cover</a></li>'
            f'<li><a epub:type="bodymatter" href="pages/page-{first_story:03d}.xhtml">Start of content</a></li>'
            "</ol></nav>"
        )
        return "\n".join(
            [
                XML_DECL,
                "<!DOCTYPE html>",
                f'<html xmlns="{XHTML_NS}" xmlns:epub="{EPUB_NS}" '
                f'lang="{html.escape(language)}" xml:lang="{html.escape(language)}" dir="{direction}">',
                "<head><meta charset=\"utf-8\"/>"
                f'<meta name="viewport" content="{viewport_content}"/>'
                f"<title>{html.escape(title)}</title>"
                '<link rel="stylesheet" type="text/css" href="styles/book.css"/></head>',
                f"<body>{body}</body></html>",
            ]
        )

    @staticmethod
    def _css(fonts: Dict[str, Dict[str, str]], viewport: Tuple[int, int]) -> str:
        rules = [
            "html, body { margin: 0; padding: 0; }",
            "body { background: #ffffff; color: #1f2733; }",
            "body.rtl { text-align: right; }",
            f".page {{ position: relative; width: {viewport[0]}px; height: {viewport[1]}px; overflow: hidden; background: #fffdf8; }}",
            ".page-art { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; }",
            ".paper { position: absolute; inset: 0; background: #fffdf8; }",
            ".text-panel { position: absolute; left: 7%; right: 7%; bottom: 6%; padding: 2.2% 2.6%; "
            "background: rgba(255,253,248,0.94); border: 1px solid #d9d2c3; border-radius: 14px; "
            "font-size: 30px; line-height: 1.45; color: #1f2733; }",
            ".text-panel p { margin: 0 0 0.42em 0; }",
            ".text-panel p:last-child { margin-bottom: 0; }",
            ".secondary { margin-top: 0.6em; padding-top: 0.6em; border-top: 1px solid #d9d2c3; font-size: 0.92em; }",
            ".cover-title { position: absolute; left: 8%; right: 8%; bottom: 8%; text-align: center; color: #1f2733; }",
            ".cover-title h1 { margin: 0; font-size: 58px; line-height: 1.08; overflow-wrap: break-word; }",
            ".cover-title p { margin: 18px 0 0; font-size: 28px; }",
        ]
        for family, weights in fonts.items():
            css_family = FONT_CSS_FAMILIES.get(family, family)
            for weight, path in weights.items():
                css_weight = "700" if weight == "bold" else "400"
                rules.append(
                    f"@font-face {{ font-family: '{css_family}'; src: url('../fonts/{Path(path).name}'); "
                    f"font-weight: {css_weight}; font-style: normal; }}"
                )
        if fonts:
            first = FONT_CSS_FAMILIES.get(next(iter(fonts)), next(iter(fonts)))
            rules.append(f"body {{ font-family: '{first}', sans-serif; }}")
        if "amiri" in fonts:
            rules.append("body.rtl, [lang='ar'] { font-family: 'Amiri', serif; }")
        return "\n".join(rules)

    # ------------------------------------------------------------------- OPF
    @staticmethod
    def _opf(
        title: str,
        author: str,
        language: str,
        direction: str,
        book_id: str,
        modified: str,
        pages: Sequence[Dict[str, Any]],
        image_hrefs: Sequence[Optional[str]],
        fonts: Dict[str, Dict[str, str]],
    ) -> str:
        manifest = [
            '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
            '<item id="css" href="styles/book.css" media-type="text/css"/>',
            '<item id="cover-page" href="pages/cover.xhtml" media-type="application/xhtml+xml"/>',
            '<item id="cover-image" href="images/cover.jpg" media-type="image/jpeg" properties="cover-image"/>',
        ]
        for index, href in enumerate(image_hrefs, start=1):
            if href:
                manifest.append(
                    f'<item id="img-{index:03d}" href="{html.escape(href)}" media-type="image/jpeg"/>'
                )
        for index, page in enumerate(pages, start=1):
            manifest.append(
                f'<item id="page-{index:03d}" href="pages/page-{index:03d}.xhtml" '
                'media-type="application/xhtml+xml"/>'
            )
        for family, weights in fonts.items():
            for weight, path in weights.items():
                manifest.append(
                    f'<item id="font-{family}-{weight}" href="fonts/{Path(path).name}" media-type="font/ttf"/>'
                )

        spine = ['<itemref idref="cover-page" properties="rendition:page-spread-center"/>']
        for index, page in enumerate(pages, start=1):
            spread = str(page.get("spread", "") or "")
            if spread == "left":
                properties = ' properties="page-spread-left"'
            elif spread == "right":
                properties = ' properties="page-spread-right"'
            else:
                properties = ' properties="rendition:page-spread-center"'
            spine.append(f'<itemref idref="page-{index:03d}"{properties}/>')

        metadata = [
            f'<dc:identifier id="bookid">urn:uuid:{book_id}</dc:identifier>',
            f"<dc:title>{html.escape(title)}</dc:title>",
            f"<dc:creator>{html.escape(author)}</dc:creator>",
            f"<dc:language>{html.escape(language)}</dc:language>",
            f'<meta property="dcterms:modified">{modified}</meta>',
            '<meta property="rendition:layout">pre-paginated</meta>',
            '<meta property="rendition:orientation">auto</meta>',
            '<meta property="rendition:spread">landscape</meta>',
            '<meta property="schema:accessMode">textual</meta>',
            '<meta property="schema:accessMode">visual</meta>',
            '<meta property="schema:accessibilityFeature">alternativeText</meta>',
            '<meta property="schema:accessibilityFeature">tableOfContents</meta>',
            '<meta property="schema:accessibilityHazard">none</meta>',
            '<meta property="schema:accessibilitySummary">Fixed-layout picture book with text alternatives for every illustration.</meta>',
            '<meta property="dcterms:conformsTo">EPUB Accessibility 1.1</meta>',
        ]
        return "\n".join(
            [
                XML_DECL,
                f'<package xmlns="{OPF_NS}" version="3.0" unique-identifier="bookid">',
                f'<metadata xmlns:dc="{DC_NS}">',
                *metadata,
                "</metadata>",
                "<manifest>" + "".join(manifest) + "</manifest>",
                f'<spine page-progression-direction="{direction}">' + "".join(spine) + "</spine>",
                "</package>",
            ]
        )

    @staticmethod
    def _container() -> str:
        return "\n".join(
            [
                XML_DECL,
                f'<container version="1.0" xmlns="{CONTAINER_NS}">',
                "<rootfiles>",
                '<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>',
                "</rootfiles></container>",
            ]
        )

    # -------------------------------------------------------------- validation
    @staticmethod
    def validate_epub_fxl(
        epub_path: str,
        require_images: bool = True,
        require_fonts: bool = True,
        require_cover: bool = True,
        run_epubcheck: bool = True,
        require_epubcheck: bool = False,
    ) -> Dict[str, Any]:
        """Strict structural validator for EPUB 3 Fixed-Layout picture books."""
        errors: List[str] = []
        warnings: List[str] = []
        report: Dict[str, Any] = {
            "path": str(epub_path),
            "errors": errors,
            "warnings": warnings,
            "epubcheck": {"available": False},
        }
        path = Path(epub_path)
        if not path.exists():
            errors.append("EPUB file does not exist")
            report["passed"] = False
            return report
        try:
            archive = zipfile.ZipFile(path)
        except zipfile.BadZipFile as exc:
            errors.append(f"not a ZIP archive: {exc}")
            report["passed"] = False
            return report
        with archive:
            names = archive.namelist()
            if not names or names[0] != "mimetype":
                errors.append("mimetype must be the first ZIP entry")
            if "mimetype" in names:
                info = archive.getinfo("mimetype")
                if info.compress_type != zipfile.ZIP_STORED:
                    errors.append("mimetype must be stored uncompressed")
                if archive.read("mimetype") != b"application/epub+zip":
                    errors.append("mimetype content is wrong")
            else:
                errors.append("mimetype is missing")
            for required in ("META-INF/container.xml", "OEBPS/content.opf", "OEBPS/nav.xhtml"):
                if required not in names:
                    errors.append(f"missing {required}")
            if "META-INF/container.xml" in names:
                try:
                    container = _parse_xml(archive.read("META-INF/container.xml"))
                    rootfiles = [el for el in container.iter() if _local(el.tag) == "rootfile"]
                    if not rootfiles or rootfiles[0].attrib.get("full-path") != "OEBPS/content.opf":
                        errors.append("container.xml rootfile must point to OEBPS/content.opf")
                except ET.ParseError as exc:
                    errors.append(f"container.xml is not XML: {exc}")

            if "OEBPS/content.opf" not in names:
                report["passed"] = False
                return report
            try:
                package = _parse_xml(archive.read("OEBPS/content.opf"))
            except ET.ParseError as exc:
                errors.append(f"content.opf is not XML: {exc}")
                report["passed"] = False
                return report
            if package.attrib.get("version") != "3.0":
                errors.append("package version must be 3.0")
            if not package.attrib.get("unique-identifier"):
                errors.append("package unique-identifier is missing")

            metadata_values: Dict[str, List[str]] = defaultdict(list)
            for element in package.iter():
                if _local(element.tag) == "meta" and element.attrib.get("property"):
                    metadata_values[element.attrib["property"]].append((element.text or "").strip())
            for dc_name in ("title", "identifier", "language"):
                found = any(
                    _local(element.tag) == dc_name and (element.text or "").strip()
                    for element in package.iter()
                )
                if not found:
                    errors.append(f"missing dc:{dc_name}")
            if "dcterms:modified" not in metadata_values:
                errors.append("missing dcterms:modified")
            if metadata_values.get("rendition:layout") != ["pre-paginated"]:
                errors.append("rendition:layout must be pre-paginated")
            if metadata_values.get("rendition:orientation", [""])[0] not in {"auto", "portrait", "landscape"}:
                errors.append("rendition:orientation must be auto, portrait or landscape")
            if metadata_values.get("rendition:spread", [""])[0] != "landscape":
                errors.append("rendition:spread must be landscape")
            if "schema:accessMode" not in metadata_values:
                errors.append("missing schema:accessMode")
            features = metadata_values.get("schema:accessibilityFeature", [])
            if "alternativeText" not in features:
                errors.append("missing schema:accessibilityFeature alternativeText")
            if "schema:accessibilitySummary" not in metadata_values:
                errors.append("missing schema:accessibilitySummary")

            manifest: Dict[str, Dict[str, str]] = {}
            for element in package.iter():
                if _local(element.tag) == "item":
                    item_id = element.attrib.get("id")
                    href = element.attrib.get("href")
                    if not item_id or not href:
                        errors.append("manifest item is missing id or href")
                        continue
                    manifest[item_id] = {
                        "href": href,
                        "media-type": element.attrib.get("media-type", ""),
                        "properties": element.attrib.get("properties", ""),
                    }
            if not any("nav" in item["properties"].split() for item in manifest.values()):
                errors.append("manifest is missing the nav document")
            cover_items = [
                item for item in manifest.values() if "cover-image" in item["properties"].split()
            ]
            if require_cover and not cover_items:
                errors.append("manifest is missing a cover-image item")
            if len(cover_items) > 1:
                errors.append("manifest must contain exactly one cover-image item")
            image_items = [
                item for item in manifest.values()
                if item["media-type"].startswith("image/") and "cover-image" not in item["properties"].split()
            ]
            if require_images and not image_items:
                errors.append("manifest has no interior images")
            font_items = [
                item for item in manifest.values() if item["media-type"].startswith("font/")
            ]
            if require_fonts and not font_items:
                errors.append("manifest has no embedded fonts")

            spine = next((el for el in package.iter() if _local(el.tag) == "spine"), None)
            if spine is None:
                errors.append("spine is missing")
                itemrefs = []
            else:
                itemrefs = [el for el in spine if _local(el.tag) == "itemref"]
            if not itemrefs:
                errors.append("spine has no itemrefs")
            center_count = 0
            for itemref in itemrefs:
                idref = itemref.attrib.get("idref", "")
                if idref not in manifest:
                    errors.append(f"spine references unknown manifest id {idref!r}")
                props = set(itemref.attrib.get("properties", "").split())
                spread_props = {
                    "page-spread-left", "page-spread-right", "rendition:page-spread-center",
                } & props
                if len(spread_props) > 1:
                    errors.append(f"spine item {idref!r} combines page-spread properties")
                if "rendition:page-spread-center" in spread_props:
                    center_count += 1
            if require_cover and center_count == 0:
                errors.append("cover/single pages need rendition:page-spread-center")
            if itemrefs:
                first_props = set(itemrefs[0].attrib.get("properties", "").split())
                if "rendition:page-spread-center" not in first_props:
                    errors.append("the cover spine item must be rendition:page-spread-center")

            viewport_values: List[str] = []
            for item in manifest.values():
                if item["media-type"] != "application/xhtml+xml":
                    continue
                href = posixpath.normpath(posixpath.join("OEBPS", item["href"]))
                if href not in names:
                    errors.append(f"manifest document missing from ZIP: {item['href']}")
                    continue
                try:
                    document = _parse_xml(archive.read(href))
                except ET.ParseError as exc:
                    errors.append(f"{item['href']} is not XML: {exc}")
                    continue
                html_root = next((el for el in document.iter() if _local(el.tag) == "html"), None)
                if html_root is None:
                    errors.append(f"{item['href']} has no html root")
                    continue
                lang = html_root.attrib.get("lang") or html_root.attrib.get(f"{{{XML_NS}}}lang")
                if not lang:
                    errors.append(f"{item['href']} is missing lang")
                viewport = next(
                    (el for el in document.iter()
                     if _local(el.tag) == "meta" and el.attrib.get("name") == "viewport"),
                    None,
                )
                if viewport is None:
                    errors.append(f"{item['href']} is missing the viewport meta")
                else:
                    viewport_values.append(viewport.attrib.get("content", ""))
                    if not re.fullmatch(r"width=\d+,\s*height=\d+", viewport.attrib.get("content", "")):
                        errors.append(f"{item['href']} has a malformed viewport")
                for image in document.iter():
                    if _local(image.tag) != "img":
                        continue
                    alt = image.attrib.get("alt", "").strip()
                    if not alt:
                        errors.append(f"{item['href']} has an image without alt text")
                    src = image.attrib.get("src", "")
                    src_path = posixpath.normpath(posixpath.join(posixpath.dirname(href), src))
                    if src_path not in names:
                        errors.append(f"{item['href']} references a missing image: {src}")
            if viewport_values and len(set(viewport_values)) != 1:
                errors.append("all XHTML documents must use the same viewport")
            report["viewport"] = viewport_values[0] if viewport_values else None
            report["spine"] = [el.attrib.get("idref", "") for el in itemrefs]

            for item in manifest.values():
                href = posixpath.normpath(posixpath.join("OEBPS", item["href"]))
                if item["media-type"].startswith(("image/", "font/")) and href not in names:
                    errors.append(f"manifest asset missing from ZIP: {item['href']}")

            if "OEBPS/nav.xhtml" in names:
                try:
                    nav = _parse_xml(archive.read("OEBPS/nav.xhtml"))
                    nav_types = [
                        el.attrib.get(f"{{{EPUB_NS}}}type", "")
                        for el in nav.iter() if _local(el.tag) == "nav"
                    ]
                    if "toc" not in nav_types:
                        errors.append("nav.xhtml is missing the toc navigation")
                    if "landmarks" not in nav_types:
                        errors.append("nav.xhtml is missing the landmarks navigation")
                    links = [
                        el.attrib.get("href", "") for el in nav.iter()
                        if _local(el.tag) == "a"
                    ]
                    if not any(link and link != "nav.xhtml" for link in links):
                        errors.append("nav.xhtml toc has no document links")
                    landmark_types = {
                        token
                        for el in nav.iter() if _local(el.tag) == "a"
                        for token in el.attrib.get(f"{{{EPUB_NS}}}type", "").split()
                    }
                    if "cover" not in landmark_types or "bodymatter" not in landmark_types:
                        errors.append("nav.xhtml landmarks must include cover and bodymatter")
                except ET.ParseError as exc:
                    errors.append(f"nav.xhtml is not XML: {exc}")

        if run_epubcheck:
            check = EbookService.run_epubcheck(str(path))
            report["epubcheck"] = check
            if require_epubcheck and not check.get("available"):
                errors.append("official EPUBCheck is required but unavailable")
            elif check.get("available") and check.get("returncode") != 0:
                errors.append("EPUBCheck reported errors")
        report["passed"] = not errors
        return report

    @staticmethod
    def run_epubcheck(epub_path: str) -> Dict[str, Any]:
        jar = os.getenv("EPUBCHECK_JAR", "").strip()
        java = shutil.which("java")
        executable = shutil.which("epubcheck")
        command: Optional[List[str]] = None
        if jar and Path(jar).exists() and java:
            command = [java, "-jar", jar, epub_path]
        elif executable and zipfile.is_zipfile(executable) and java:
            # Debian/Ubuntu ship /usr/bin/epubcheck as a symlink to a JAR.
            command = [java, "-jar", executable, epub_path]
        elif executable and not zipfile.is_zipfile(executable):
            command = [executable, epub_path]
        if command is None:
            reason = "epubcheck not installed"
            if executable and not java:
                reason = "epubcheck is a JAR but java is not installed"
            return {"available": False, "reason": reason}
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=300)
        except Exception as exc:  # pragma: no cover - environment dependent
            return {"available": True, "returncode": -1, "error": str(exc)}
        return {
            "available": True,
            "returncode": result.returncode,
            "stdout": result.stdout[-4000:],
            "stderr": result.stderr[-4000:],
        }
