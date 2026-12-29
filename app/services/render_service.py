"""PDF rendering for covers and interior pages.

Geometry  : :mod:`app.services.page_layout_service` (single source of truth)
Typography: :mod:`app.services.text_layout_service` (justification, hyphenation, widows)
Fonts     : :mod:`app.services.fonts` (bundled Andika + Amiri, OFL licensed)
"""
from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from app.services.fonts import FontBook, get_font_book
from app.services.page_layout_service import (
    DEFAULT_DPI,
    KDP_BLEED_MM,
    KDP_GUTTER_MM,
    KDP_SAFE_MARGIN_MM,
    MM_PER_INCH,
    TRIM_SIZES_MM,
    Block,
    PageLayoutService,
    PageLayoutSpec,
)
from app.services.prepress_service import (
    PrepressService,
    is_dummy_isbn,
    normalize_isbn,
    validate_isbn13,
)
from app.services.text_layout_service import TextLayoutService, TextStyle

__all__ = ["RenderService", "TRIM_SIZES_MM", "MM_PER_INCH"]


def _cmyk(c: float, m: float, y: float, k: float, alpha: float = 1.0):
    return colors.CMYKColor(c, m, y, k, alpha=alpha)


def _as_color(value: Any):
    return value if isinstance(value, colors.Color) else colors.HexColor(value)


# Vector colours are DeviceCMYK so PDF/X keeps black at K-only and total ink
# coverage stays under the 240% limit without relying on RGB conversion.
INK = _cmyk(0, 0, 0, 1)
MUTED = _cmyk(0.10, 0.05, 0.00, 0.75)
PAPER = _cmyk(0, 0, 0, 0)
WASH = _cmyk(0.01, 0.01, 0.02, 0.03)
ACCENT = _cmyk(0.45, 0.00, 0.30, 0.10)
GOLD = _cmyk(0.00, 0.10, 0.45, 0.00)
PLACEHOLDER_FILL = _cmyk(0.02, 0.01, 0.03, 0.05)
PLACEHOLDER_LINE = _cmyk(0.05, 0.02, 0.05, 0.15)
SOFT_INK = _cmyk(0.05, 0.03, 0.03, 0.80)
LIGHT_LINE = _cmyk(0.03, 0.02, 0.04, 0.10)
DIM = _cmyk(0.05, 0.03, 0.04, 0.50)

# The screen edition is intentionally RGB. These are never used by the print
# renderer, so the CMYK PDF/X path stays free of RGB colours.
SCREEN_INK = colors.HexColor("#1F2733")
SCREEN_SOFT_INK = colors.HexColor("#39424F")
SCREEN_MUTED = colors.HexColor("#6B7480")
SCREEN_PAPER = colors.HexColor("#FFFDF8")
SCREEN_PANEL = colors.HexColor("#FFFDF8")
SCREEN_RULE = colors.HexColor("#D9D2C3")
SCREEN_PLACEHOLDER = colors.HexColor("#E8DCC7")
SCREEN_ACCENT = colors.HexColor("#2F6B5E")


class RenderService:
    def __init__(self, output_dir: str = "./output", fonts: Optional[FontBook] = None) -> None:
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.font_book = fonts or get_font_book()
        self.text = TextLayoutService(self.font_book)
        # kept for backwards compatibility with earlier integrations
        self.font = self.font_book.get("", bold=False) if self.font_book.has_unicode_fonts else None

    def _safe_output_path(self, output_name: str) -> Path:
        name = str(output_name or "").strip()
        if (
            not name
            or name in {".", ".."}
            or Path(name).is_absolute()
            or "/" in name
            or "\\" in name
        ):
            raise ValueError("output_name must be a simple filename")
        root = self.output_dir.resolve()
        target = (root / name).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise ValueError("output_name escapes the render directory") from exc
        return target

    # ------------------------------------------------------------------ helpers
    @property
    def _regular(self) -> str:
        return self.font_book.get("", bold=False)

    def _bold(self, text: str = "") -> str:
        return self.font_book.get(text, bold=True)

    @staticmethod
    def _layout(trim_size: str, page_type: str, bleed_mm: float, dpi: int = DEFAULT_DPI) -> PageLayoutSpec:
        return PageLayoutService.build_layout(trim_size=trim_size, page_type=page_type, bleed_mm=bleed_mm, dpi=dpi)

    @staticmethod
    def _metadata(
        c: canvas.Canvas,
        title: str,
        author: str = "",
        subject: str = "",
        keywords: str = "",
    ) -> None:
        """Embed XMP-friendly document info so printers and stores read clean metadata."""
        c.setTitle(title)
        c.setAuthor(author or "TaleForge Studio")
        c.setSubject(subject or "Children's picture book")
        c.setCreator("TaleForge Studio")
        c.setKeywords(keywords or "children's book, picture book, print-ready")
        c.setProducer("TaleForge Studio / ReportLab")

    def _draw_crop_marks(self, c: canvas.Canvas, total_w: float, total_h: float, bleed_mm: float) -> None:
        """Printer crop marks drawn inside the bleed margin (kept off the artwork)."""
        bleed = bleed_mm * mm
        if bleed < 2 * mm:
            return
        length = min(4 * mm, bleed * 0.9)
        c.saveState()
        c.setStrokeColor(INK)
        c.setLineWidth(0.25)
        corners = [
            (bleed, bleed, 1, 1),
            (total_w - bleed, bleed, -1, 1),
            (bleed, total_h - bleed, 1, -1),
            (total_w - bleed, total_h - bleed, -1, -1),
        ]
        for x, y, dx, dy in corners:
            c.line(x, y, x + dx * length, y)
            c.line(x, y, x, y + dy * length)
        c.restoreState()

    def _draw_trim_guides(self, c: canvas.Canvas, total_w: float, total_h: float, bleed_mm: float) -> None:
        c.saveState()
        c.setStrokeColor(LIGHT_LINE)
        c.setLineWidth(0.4)
        c.setDash(3, 3)
        bleed = bleed_mm * mm
        c.rect(bleed, bleed, total_w - 2 * bleed, total_h - 2 * bleed, fill=0, stroke=1)
        c.restoreState()

    # ------------------------------------------------------------------- cover
    def render_cover_pdf(
        self,
        title: str,
        subtitle: str = "",
        author: str = "",
        output_name: str = "cover.pdf",
        trim_size: str = "US_8_5_X_8_5",
        bleed_mm: float = KDP_BLEED_MM,
        include_guides: bool = False,
        accent: Any = ACCENT,
        crop_marks: bool = False,
        language: str = "en",
    ) -> str:
        layout = self._layout(trim_size, "single", bleed_mm)
        total_w = layout.page_box_mm[0] * mm
        total_h = layout.page_box_mm[1] * mm

        path = self._safe_output_path(output_name)
        c = canvas.Canvas(str(path), pagesize=(total_w, total_h))
        self._metadata(c, title, author, subtitle, keywords="children's picture book, cover")

        unit = min(total_w, total_h)
        c.setFillColor(WASH)
        c.rect(0, 0, total_w, total_h, fill=1, stroke=0)

        c.setFillColor(_as_color(accent))
        c.circle(total_w * 0.97, total_h * 0.90, unit * 0.22, fill=1, stroke=0)
        c.setFillColor(GOLD)
        c.circle(total_w * 0.03, total_h * 0.10, unit * 0.15, fill=1, stroke=0)
        c.setFillColor(PAPER)
        c.rect(0, total_h * 0.34, total_w, total_h * 0.30, fill=1, stroke=0)

        # Title block, set with the typography engine
        title_mm = total_w / mm
        block_w_mm = title_mm * 0.78
        result = self.text.layout(title, block_w_mm, 40, TextStyle(
            font_size=28 if len(title) < 34 else 24,
            alignment="center",
            color=INK,
            bold=True,
            hyphenate=False,
            language=language,
            leading_ratio=1.15,
        ))
        title_style = TextStyle(
            font_size=result.font_size,
            alignment="center",
            color=INK,
            bold=True,
            hyphenate=False,
            language=language,
            leading_ratio=1.15,
        )
        title_top_mm = (total_h / mm) * 0.60
        self.text.draw_block(
            c, title, block_w_mm, 40, (title_mm - block_w_mm) / 2, title_top_mm, bleed_mm, title_style
        )

        y_cursor_mm = title_top_mm - (result.used_height_mm + 6)
        if subtitle:
            sub = self.text.layout(subtitle, title_mm * 0.72, 24, TextStyle(
                font_size=13, alignment="center", color=MUTED, hyphenate=False, language=language
            ))
            self.text.draw_block(
                c, subtitle, title_mm * 0.72, 24, title_mm * 0.14, y_cursor_mm, bleed_mm,
                TextStyle(font_size=sub.font_size, alignment="center", color=MUTED, hyphenate=False, language=language),
            )
            y_cursor_mm -= sub.used_height_mm + 4

        if author:
            c.setFillColor(MUTED)
            c.setFont(self._bold(), 11)
            c.drawCentredString(total_w / 2, (total_h / mm) * 0.20 * mm, author)

        bleed = bleed_mm * mm
        c.setStrokeColor(LIGHT_LINE)
        c.setLineWidth(0.8)
        c.rect(bleed + 8 * mm, bleed + 8 * mm, total_w - 2 * bleed - 16 * mm, total_h - 2 * bleed - 16 * mm, fill=0, stroke=1)

        if include_guides:
            self._draw_trim_guides(c, total_w, total_h, bleed_mm)
        if crop_marks:
            self._draw_crop_marks(c, total_w, total_h, bleed_mm)

        c.showPage()
        c.save()
        return str(path)

    def render_wrap_cover_pdf(
        self,
        title: str,
        subtitle: str = "",
        author: str = "",
        back_blurb: str = "",
        page_count: int = 32,
        trim_size: str = "US_8_5_X_8_5",
        paper: str = "white",
        output_name: str = "cover_wrap.pdf",
        bleed_mm: float = KDP_BLEED_MM,
        crop_marks: bool = False,
        include_guides: bool = False,
        accent: Any = ACCENT,
        language: str = "en",
        front_image: Optional[str] = None,
        back_image: Optional[str] = None,
        wrap_image: Optional[str] = None,
        title_font: Optional[str] = None,
        body_font: Optional[str] = None,
        barcode_mode: str = "kdp_blank",
        isbn: str = "",
        barcode_side: Optional[str] = None,
        reading_direction: str = "ltr",
        prepress: Optional[PrepressService] = None,
    ) -> dict:
        """Full paperback wrap: back cover + spine + front cover + barcode policy.

        ``barcode_mode="kdp_blank"`` leaves the KDP exclusion zone completely
        empty (no white box, no border, no text). ``barcode_mode="embedded"``
        draws only vector EAN-13 bars and rejects a dummy ISBN under
        ``STRICT_PRODUCTION``; it never paints a white placeholder rectangle.
        """
        direction = "rtl" if str(reading_direction).lower() == "rtl" else "ltr"
        barcode_side = barcode_side or ("left" if direction == "rtl" else "right")
        spec = PageLayoutService.build_cover_layout(
            trim_size=trim_size,
            page_count=page_count,
            paper=paper,
            bleed_mm=bleed_mm,
            safe_margin_mm=KDP_SAFE_MARGIN_MM,
            barcode_side=barcode_side,
            reading_direction=direction,
        )
        total_w = spec.wrap_width_mm * mm
        total_h = spec.wrap_height_mm * mm
        margin = spec.safe_margin_mm
        mode = str(barcode_mode or "kdp_blank").lower()
        embedded = mode == "embedded"
        if mode not in {"kdp_blank", "embedded"}:
            raise ValueError("barcode_mode must be 'kdp_blank' or 'embedded'")
        if embedded:
            if not validate_isbn13(isbn):
                raise ValueError("embedded barcode needs a valid ISBN-13 with a correct check digit")
            if prepress and prepress.strict and is_dummy_isbn(isbn):
                raise ValueError("STRICT_PRODUCTION refuses a placeholder ISBN in an embedded barcode")

        prepress_info: Dict[str, Any] = {}
        if wrap_image and Path(wrap_image).exists():
            prepress_info["wrap"] = {"source": str(wrap_image), "prepared": False,
                                     "note": "single full-wrap artwork; PDF/X normalization handles CMYK"}
        elif prepress:
            if front_image and Path(front_image).exists():
                prepared_front = prepress.prepare_cover_panel(
                    front_image, "front", str(self.output_dir / "prepress" / "cover_front.jpg"),
                    trim_size=trim_size, bleed_mm=bleed_mm,
                )
                front_image = prepared_front["output"]
                prepress_info["front"] = prepared_front
            if back_image and Path(back_image).exists():
                prepared_back = prepress.prepare_cover_panel(
                    back_image, "back", str(self.output_dir / "prepress" / "cover_back.jpg"),
                    trim_size=trim_size, bleed_mm=bleed_mm,
                )
                back_image = prepared_back["output"]
                prepress_info["back"] = prepared_back
        if not wrap_image and front_image and back_image and Path(front_image).exists() and Path(back_image).exists():
            wrap_image = self._compose_wrap_from_panels(front_image, back_image, spec)
            prepress_info["composed_wrap"] = str(wrap_image)
        if wrap_image and Path(wrap_image).exists() and prepress:
            tic_path = self.output_dir / "prepress" / "cover_wrap_tic.jpg"
            tic_path.parent.mkdir(parents=True, exist_ok=True)
            prepress_info["wrap_tic"] = prepress.enforce_image_tic(
                str(wrap_image), str(tic_path),
                limit=max(0.0, prepress.tic_limit - 12.0),
            )
            wrap_image = tic_path

        path = self._safe_output_path(output_name)
        c = canvas.Canvas(str(path), pagesize=(total_w, total_h))
        self._metadata(c, title, author, subtitle, keywords="children's picture book, cover wrap")

        def box(block: Block) -> tuple:
            return (
                block.x_mm * mm,
                block.y_mm * mm,
                block.width_mm * mm,
                block.height_mm * mm,
            )

        # One continuous artwork across back + spine + front. Never paint a
        # paper strip or a white barcode rectangle over the wrap.
        has_wrap = bool(wrap_image and Path(wrap_image).exists())
        if has_wrap:
            self._draw_image_box(c, str(wrap_image), 0, 0, total_w, total_h)
        else:
            c.setFillColor(WASH)
            c.rect(0, 0, total_w, total_h, fill=1, stroke=0)
            bx, by, bw, bh = box(spec.front)
            front_art_w = (spec.front.width_mm + bleed_mm) * mm
            has_front = bool(front_image and Path(front_image).exists())
            if has_front:
                self._draw_image_box(c, front_image, bx, 0, front_art_w, total_h)
            if back_image and Path(back_image).exists():
                self._draw_image_box(c, back_image, 0, 0, (spec.back.width_mm + bleed_mm) * mm, total_h)

        # Title / subtitle / author are set directly into the quiet upper area,
        # with contrast sampled from the actual artwork. No white band.
        bx, by, bw, bh = box(spec.front)
        title_color = self._contrast_text_color(
            wrap_image, (spec.front.x_mm, spec.front.y_mm + spec.front.height_mm * 0.58,
                         spec.front.width_mm, spec.front.height_mm * 0.34)
        )
        front_text_w = spec.front.width_mm - 2 * margin
        title_top = spec.front.y_mm + spec.front.height_mm * 0.86
        result = self.text.draw_block(
            c, title, front_text_w, 46, spec.front.x_mm + margin, title_top, 0,
            TextStyle(font_size=30 if len(title) < 34 else 25, alignment="center", color=title_color,
                      bold=True, hyphenate=False, language=language, leading_ratio=1.15,
                      font_family=title_font),
        )
        y_after_title = title_top - result.used_height_mm - 6
        if subtitle:
            sub = self.text.draw_block(
                c, subtitle, front_text_w, 26, spec.front.x_mm + margin, y_after_title, 0,
                TextStyle(font_size=14, alignment="center", color=title_color,
                          hyphenate=False, language=language, font_family=body_font),
            )
            y_after_title -= sub.used_height_mm + 4
        if author:
            c.setFillColor(title_color)
            c.setFont(self._bold(), 12)
            c.drawCentredString(bx + bw / 2, (spec.front.y_mm + margin) * mm, author)

        # Back blurb sits above the reserved barcode zone, directly on the art.
        if back_blurb:
            blurb_color = self._contrast_text_color(
                wrap_image,
                (spec.back.x_mm + margin, spec.back.y_mm + spec.barcode.height_mm + 2 * margin,
                 spec.back.width_mm - 2 * margin,
                 max(10.0, spec.back.height_mm - 2 * margin - spec.barcode.height_mm - margin)),
            )
            reserve_mm = spec.barcode.height_mm + 2 * margin
            blurb_h = max(10.0, spec.back.height_mm - 2 * margin - reserve_mm)
            self.text.draw_block(
                c,
                back_blurb,
                spec.back.width_mm - 2 * margin,
                blurb_h,
                spec.back.x_mm + margin,
                spec.back.y_mm + spec.back.height_mm - margin,
                0,
                TextStyle(font_size=11.5, alignment="justify", color=blurb_color,
                          language=language, font_family=body_font),
            )

        # Barcode policy: kdp_blank paints nothing at all. No white box, no
        # border, no placeholder, no lettering. The art already reserves a calm
        # lower-right corner; Amazon KDP prints its own barcode there.
        bcx, bcy, bcw, bch = box(spec.barcode)
        barcode_info: Dict[str, Any] = {
            "mode": mode,
            "side": spec.barcode_side,
            "isbn": normalize_isbn(isbn) if embedded else "",
            "embedded": embedded,
            "rect": spec.barcode.to_dict(),
            "background_painted": False,
        }
        if embedded:
            from reportlab.graphics import renderPDF
            from reportlab.graphics.barcode import eanbc
            from reportlab.graphics.shapes import Drawing
            from reportlab.lib.colors import CMYKColor

            widget = eanbc.Ean13BarcodeWidget(normalize_isbn(isbn))
            widget.humanReadable = False
            widget.barFillColor = CMYKColor(0, 0, 0, 1)
            widget.barStrokeColor = CMYKColor(0, 0, 0, 1)
            widget.barHeight = bch * 0.76
            widget.barWidth *= bcw / widget.width
            drawing = Drawing(widget.width, widget.barHeight)
            drawing.add(widget.draw())
            renderPDF.draw(drawing, c, bcx, bcy + bch * 0.18)
            barcode_info["vector"] = True
            barcode_info["note"] = "explicit ISBN mode; no white patch is painted"

        # spine text only when KDP allows it
        if spec.spine_text_allowed and title:
            sx, sy, sw, sh = box(spec.spine)
            c.saveState()
            c.translate(sx + sw / 2, sy + sh / 2)
            c.rotate(90)
            c.setFillColor(INK)
            font_name = self._bold(title)
            size = 9 if spec.spine_mm < 6 else 10
            c.setFont(font_name, size)
            text_w = c.stringWidth(title, font_name, size)
            if text_w < sh - 12:
                c.drawCentredString(0, -size * 0.35, title)
            c.restoreState()

        # fold guides
        if include_guides:
            c.saveState()
            c.setStrokeColor(LIGHT_LINE)
            c.setDash(3, 3)
            c.setLineWidth(0.4)
            for fold_mm in (bleed_mm + spec.front.width_mm - spec.spine_mm,
                            bleed_mm + spec.front.width_mm):
                c.line(fold_mm * mm, 0, fold_mm * mm, total_h)
            c.restoreState()

        if crop_marks:
            self._draw_crop_marks(c, total_w, total_h, bleed_mm)

        c.showPage()
        c.save()

        if prepress:
            prepress.apply_boxes(str(path), prepress.boxes_for_cover(spec))
            normalized = path.with_name(path.stem + "_pdfx.pdf")
            prepress.normalize_pdf_x(str(path), str(normalized), title=title, version=prepress.pdfx_version)
            normalized.replace(path)
            prepress.apply_boxes(str(path), prepress.boxes_for_cover(spec))
            prepress_info["ink"] = prepress.measure_pdf_ink(str(path))
            prepress_info["pdfx"] = (
                "PDF/X-1a:2001" if prepress.pdfx_version == "1a" else "PDF/X-3:2002"
            )
            prepress_info["cmyk_profile"] = prepress.cmyk_profile

        return {
            "path": str(path),
            "spec": spec.to_dict(),
            "barcode": barcode_info,
            "prepress": prepress_info,
            "seamless_wrap": has_wrap,
            "barcode_zone_clear": not embedded,
            "spine_text": bool(spec.spine_text_allowed and title),
            "crop_marks": bool(crop_marks),
            "fold_guides": bool(include_guides),
        }

    # ---------------------------------------------------------------- interior
    def render_story_pdf(
        self,
        pages: List[str],
        output_name: str = "storybook.pdf",
        title: str = "",
        trim_size: str = "US_8_5_X_8_5",
        bleed_mm: float = KDP_BLEED_MM,
        page_images: Optional[List[Optional[str]]] = None,
        page_types: Optional[List[str]] = None,
        include_guides: bool = False,
        crop_marks: bool = False,
        language: str = "en",
    ) -> str:
        if not pages:
            pages = [""]

        layouts = [
            self._layout(
                trim_size,
                (page_types[i] if page_types and i < len(page_types) else "single"),
                bleed_mm,
            )
            for i in range(len(pages))
        ]

        path = self._safe_output_path(output_name)
        first_w = layouts[0].page_box_mm[0] * mm
        first_h = layouts[0].page_box_mm[1] * mm
        c = canvas.Canvas(str(path), pagesize=(first_w, first_h))
        self._metadata(c, title or "Storybook", subject="Children's picture book interior")

        bleed_pt = bleed_mm * mm
        overflow_report: List[dict] = []

        for index, (text, layout) in enumerate(zip(pages, layouts), start=1):
            page_w = layout.page_box_mm[0] * mm
            page_h = layout.page_box_mm[1] * mm
            if (page_w, page_h) != (first_w, first_h) or index > 1:
                c.setPageSize((page_w, page_h))

            c.setFillColor(PAPER)
            c.rect(0, 0, page_w, page_h, fill=1, stroke=0)

            # ---- image block ----
            img = layout.image_block
            img_x = bleed_pt + img.x_mm * mm
            img_y = bleed_pt + img.y_mm * mm
            img_w = img.width_mm * mm
            img_h = img.height_mm * mm

            image_path = page_images[index - 1] if page_images and index - 1 < len(page_images) else None
            if image_path and Path(image_path).exists():
                c.drawImage(
                    image_path, img_x, img_y, width=img_w, height=img_h,
                    preserveAspectRatio=True, anchor="c", mask="auto",
                )
            elif layout.page_type != "full_bleed":
                c.saveState()
                c.setFillColor(PLACEHOLDER_FILL)
                c.rect(img_x, img_y, img_w, img_h, fill=1, stroke=0)
                c.setStrokeColor(PLACEHOLDER_LINE)
                c.setDash(4, 4)
                c.setLineWidth(0.8)
                c.rect(img_x, img_y, img_w, img_h, fill=0, stroke=1)
                c.setFillColor(DIM)
                c.setFont(self._regular, 9)
                c.drawCentredString(img_x + img_w / 2, img_y + img_h / 2, "illustration area — 300 dpi, full bleed")
                c.restoreState()

            # ---- text block (justified, hyphenated, widow-controlled) ----
            txt = layout.text_block
            fit = self.text.draw_block(
                c,
                text,
                txt.width_mm,
                max(10.0, txt.height_mm - 6),
                txt.x_mm,
                txt.y_mm + txt.height_mm - 3,
                bleed_mm,
                TextStyle(font_size=15, alignment="justify", color=INK, language=language, leading_ratio=1.5),
                min_font_size=11,
            )
            if not fit.fitted or fit.overflow_text:
                overflow_report.append({"page": index, "overflow": fit.overflow_text})

            # folio
            c.setFillColor(DIM)
            c.setFont(self._regular, 8)
            c.drawCentredString(
                bleed_pt + (layout.safe_area.x_mm + layout.safe_area.width_mm / 2) * mm,
                bleed_pt + (layout.safe_area.y_mm / 2) * mm,
                str(index),
            )

            if include_guides:
                self._draw_trim_guides(c, page_w, page_h, bleed_mm)
            if crop_marks:
                self._draw_crop_marks(c, page_w, page_h, bleed_mm)

            if index < len(pages):
                c.showPage()

        c.save()
        self.last_layout_report = {"overflow": overflow_report, "pages": len(pages)}
        return str(path)


    # ------------------------------------------------------------ bilingual book
    def render_bilingual_pdf(
        self,
        pages: List[Dict[str, str]],
        output_name: str = "bilingual_book.pdf",
        title: str = "",
        trim_size: str = "US_8_5_X_8_5",
        bleed_mm: float = KDP_BLEED_MM,
        page_types: Optional[List[str]] = None,
        page_images: Optional[List[Optional[str]]] = None,
        language_primary: str = "en",
        language_secondary: str = "de",
        crop_marks: bool = False,
    ) -> str:
        """Two languages on one page (stacked) or one per page (facing).

        ``pages`` items need ``primary`` and ``secondary`` keys. For ``facing`` pages the
        renderer expects ``text`` only — pass the already-interleaved list from
        ``BilingualService.build(mode="facing")``.
        """
        if not pages:
            pages = [{"primary": "", "secondary": ""}]

        layouts = [
            self._layout(trim_size, (page_types[i] if page_types and i < len(page_types) else "single"), bleed_mm)
            for i in range(len(pages))
        ]
        path = self._safe_output_path(output_name)
        c = canvas.Canvas(str(path), pagesize=(layouts[0].page_box_mm[0] * mm, layouts[0].page_box_mm[1] * mm))
        self._metadata(c, title or "Bilingual Storybook", subject="Bilingual children's picture book interior")

        bleed_pt = bleed_mm * mm
        overflow: List[Dict[str, object]] = []

        for index, (page, layout) in enumerate(zip(pages, layouts), start=1):
            page_w = layout.page_box_mm[0] * mm
            page_h = layout.page_box_mm[1] * mm
            if index > 1:
                c.setPageSize((page_w, page_h))

            c.setFillColor(PAPER)
            c.rect(0, 0, page_w, page_h, fill=1, stroke=0)

            img = layout.image_block
            img_x = bleed_pt + img.x_mm * mm
            img_y = bleed_pt + img.y_mm * mm
            if page_images and index - 1 < len(page_images) and page_images[index - 1]:
                candidate = page_images[index - 1]
                if Path(candidate).exists():
                    c.drawImage(candidate, img_x, img_y, width=img.width_mm * mm, height=img.height_mm * mm,
                                preserveAspectRatio=True, anchor="c", mask="auto")
            elif layout.page_type != "full_bleed":
                c.saveState()
                c.setFillColor(PLACEHOLDER_FILL)
                c.rect(img_x, img_y, img.width_mm * mm, img.height_mm * mm, fill=1, stroke=0)
                c.setStrokeColor(PLACEHOLDER_LINE)
                c.setDash(4, 4)
                c.rect(img_x, img_y, img.width_mm * mm, img.height_mm * mm, fill=0, stroke=1)
                c.restoreState()

            txt = layout.text_block
            primary_text = str(page.get("primary", page.get("text", "")) or "")
            secondary_text = str(page.get("secondary", "") or "")

            if secondary_text:
                gap = 5.0
                half = max(12.0, (txt.height_mm - gap) / 2)
                top_fit = self.text.draw_block(
                    c, primary_text, txt.width_mm, half,
                    txt.x_mm, txt.y_mm + txt.height_mm - 2, bleed_mm,
                    TextStyle(font_size=13, alignment="left", color=INK,
                              language=language_primary, leading_ratio=1.45),
                    min_font_size=9,
                )
                rule_y = bleed_pt + (txt.y_mm + half + gap / 2) * mm
                c.saveState()
                c.setStrokeColor(PLACEHOLDER_LINE)
                c.setLineWidth(0.6)
                c.line(bleed_pt + txt.x_mm * mm, rule_y,
                       bleed_pt + (txt.x_mm + txt.width_mm) * mm, rule_y)
                c.restoreState()
                bottom_fit = self.text.draw_block(
                    c, secondary_text, txt.width_mm, half,
                    txt.x_mm, txt.y_mm + half + gap / 2 - 2, bleed_mm,
                    TextStyle(font_size=13, alignment="left", color=SOFT_INK,
                              language=language_secondary, leading_ratio=1.45),
                    min_font_size=9,
                )
                if not top_fit.fitted or top_fit.overflow_text:
                    overflow.append({"page": index, "language": language_primary, "overflow": top_fit.overflow_text})
                if not bottom_fit.fitted or bottom_fit.overflow_text:
                    overflow.append({"page": index, "language": language_secondary, "overflow": bottom_fit.overflow_text})
            else:
                single_language = str(page.get("language", language_primary))
                fit = self.text.draw_block(
                    c, primary_text, txt.width_mm, max(10.0, txt.height_mm - 6),
                    txt.x_mm, txt.y_mm + txt.height_mm - 3, bleed_mm,
                    TextStyle(font_size=14, alignment="left", color=INK,
                              language=single_language, leading_ratio=1.5),
                    min_font_size=10,
                )
                if not fit.fitted or fit.overflow_text:
                    overflow.append({"page": index, "overflow": fit.overflow_text})

            c.setFillColor(DIM)
            c.setFont(self._regular, 8)
            c.drawCentredString(
                bleed_pt + (layout.safe_area.x_mm + layout.safe_area.width_mm / 2) * mm,
                bleed_pt + (layout.safe_area.y_mm / 2) * mm,
                str(index),
            )
            if crop_marks:
                self._draw_crop_marks(c, page_w, page_h, bleed_mm)
            if index < len(pages):
                c.showPage()

        c.save()
        self.last_layout_report = {"overflow": overflow, "pages": len(pages), "bilingual": True}
        return str(path)


    # --------------------------------------------------- picture book (trade)
    def render_picture_book_pdf(
        self,
        pages: List[Dict[str, Any]],
        output_name: str = "picture_book.pdf",
        title: str = "",
        trim_size: str = "US_8_5_X_8_5",
        bleed_mm: float = KDP_BLEED_MM,
        page_images: Optional[List[Optional[str]]] = None,
        crop_marks: bool = False,
        include_guides: bool = False,
        safe_margin_mm: float = KDP_SAFE_MARGIN_MM,
        gutter_mm: float = KDP_GUTTER_MM,
        reading_direction: Optional[str] = None,
        prepress: Optional[PrepressService] = None,
        pdfx_version: str = "1a",
    ) -> str:
        """Full-bleed trade picture book with KDP/IngramSpark page geometry.

        Every interior page has the same MediaBox. Only the outer edge carries
        bleed; the gutter edge is a trim edge. Left and right pages therefore
        have different TrimBox offsets but an identical physical page size.
        """
        if not pages:
            raise ValueError("no pages supplied")

        direction = reading_direction or str(pages[0].get("reading_direction", "ltr") or "ltr")
        direction = "rtl" if direction.lower() == "rtl" else "ltr"
        layouts: List[PageLayoutSpec] = []
        for index, page in enumerate(pages):
            physical = int(page.get("page", index + 1) or index + 1)
            left = physical % 2 == 0 if direction == "ltr" else physical % 2 == 1
            kind = str(page.get("kind", "story"))
            layouts.append(PageLayoutService.build_interior_layout(
                trim_size=trim_size,
                side="left" if left else "right",
                page_type="full_bleed" if kind == "story" else "single",
                bleed_mm=bleed_mm,
                safe_margin_mm=safe_margin_mm,
                gutter_mm=gutter_mm,
            ))

        first_layout = layouts[0]
        page_w = first_layout.page_box_mm[0] * mm
        page_h = first_layout.page_box_mm[1] * mm
        path = self._safe_output_path(output_name)
        c = canvas.Canvas(str(path), pagesize=(page_w, page_h))
        self._metadata(c, title or "Picture book", subject="Children's picture book interior — full bleed")
        overflow: List[Dict[str, Any]] = []
        prepared_cache: Dict[tuple, str] = {}
        previous_image: Optional[str] = None

        for index, page in enumerate(pages):
            layout = layouts[index]
            c.setPageSize((page_w, page_h))
            c.setFillColor(PAPER)
            c.rect(0, 0, page_w, page_h, fill=1, stroke=0)

            kind = str(page.get("kind", "story"))
            image_path = page_images[index] if page_images and index < len(page_images) else None
            spread = str(page.get("spread", "") or "")
            if not image_path and spread == "right" and previous_image:
                image_path = previous_image
            if image_path and spread == "left":
                previous_image = image_path
            has_image = bool(image_path and Path(image_path).exists())

            if prepress and has_image:
                image_path = self._prepared_interior_image(
                    prepress, str(image_path), page, layout, trim_size,
                    bleed_mm, safe_margin_mm, prepared_cache,
                )
                has_image = Path(image_path).exists()

            if kind != "story":
                self._draw_matter_page(c, page, page_w, page_h, layout, title)
            else:
                if has_image:
                    self._draw_cover_image(
                        c, image_path, page_w, page_h,
                        offset_x=0.0 if spread in ("", "left") else -page_w,
                        wide=bool(spread),
                    )
                else:
                    c.setFillColor(PLACEHOLDER_FILL)
                    c.rect(0, 0, page_w, page_h, fill=1, stroke=0)

                if "spread_text" in page:
                    carries_text = bool(page.get("spread_text"))
                else:
                    carries_text = spread not in ({"right"} if direction == "ltr" else {"left"})
                fit = None
                if carries_text:
                    page["_image_path"] = image_path if has_image else ""
                    fit = self._draw_text_panel(c, page, layout, page_w)
                if fit and (not fit.fitted or fit.overflow_text):
                    overflow.append({"page": index + 1, "overflow": fit.overflow_text})

                c.setFillColor(MUTED)
                c.setFont(self._regular, 8)
                c.drawCentredString(
                    (layout.trim_x_mm + layout.safe_area.x_mm + layout.safe_area.width_mm / 2) * mm,
                    (layout.trim_y_mm + layout.safe_area.y_mm + 3) * mm,
                    str(page.get("page", index + 1)),
                )

            if include_guides:
                self._draw_layout_guides(c, layout)
            if crop_marks:
                self._draw_crop_marks(c, page_w, page_h, bleed_mm)
            if index < len(pages) - 1:
                c.showPage()

        c.save()

        prepress_info: Dict[str, Any] = {}
        if prepress:
            prepress.apply_boxes(str(path), prepress.boxes_for_interior(layouts))
            normalized = path.with_name(path.stem + "_pdfx.pdf")
            version = prepress.pdfx_version
            prepress.normalize_pdf_x(str(path), str(normalized), title=title, version=version)
            normalized.replace(path)
            prepress.apply_boxes(str(path), prepress.boxes_for_interior(layouts))
            prepress_info = {
                "pdfx": prepress.cmyk_profile and ("PDF/X-1a:2001" if version == "1a" else "PDF/X-3:2002"),
                "cmyk_profile": prepress.cmyk_profile,
                "ink": prepress.measure_pdf_ink(str(path)),
            }

        self.last_layout_report = {
            "overflow": overflow,
            "pages": len(pages),
            "full_bleed": True,
            "reading_direction": direction,
            "page_box_mm": [round(first_layout.page_box_mm[0], 3), round(first_layout.page_box_mm[1], 3)],
            "trim_boxes_mm": [layout.trim_box_mm for layout in layouts],
            "prepress": prepress_info,
        }
        return str(path)

    # ------------------------------------------------------------ screen PDF
    def render_screen_pdf(
        self,
        pages: List[Dict[str, Any]],
        output_name: str = "screen.pdf",
        title: str = "",
        author: str = "TaleForge Studio",
        trim_size: str = "US_8_5_X_8_5",
        page_images: Optional[List[Optional[str]]] = None,
        cover_image: Optional[str] = None,
        reading_direction: Optional[str] = None,
        safe_margin_mm: float = KDP_SAFE_MARGIN_MM,
        gutter_mm: float = KDP_GUTTER_MM,
        image_quality: int = 78,
        screen_dpi: int = 180,
    ) -> str:
        """RGB tablet/phone edition: trim-size pages, no bleed, no crop marks.

        This is deliberately separate from the CMYK PDF/X print interior. Text
        stays vector, every font is an embedded TTF, and the PDF carries
        metadata plus a bookmark for every page.
        """
        if not pages:
            raise ValueError("no pages supplied")
        if not self.font_book.has_unicode_fonts:
            raise RuntimeError("screen PDF requires embedded TTF fonts (Andika/Amiri)")

        direction = reading_direction or str(pages[0].get("reading_direction", "ltr") or "ltr")
        direction = "rtl" if direction.lower() == "rtl" else "ltr"
        layout = PageLayoutService.build_layout(
            trim_size=trim_size,
            page_type="full_bleed",
            bleed_mm=0.0,
            safe_margin_mm=safe_margin_mm,
            gutter_mm=gutter_mm,
        )
        page_w = layout.page_width_mm * mm
        page_h = layout.page_height_mm * mm
        path = self._safe_output_path(output_name)
        c = canvas.Canvas(
            str(path), pagesize=(page_w, page_h),
            initialFontName=self._regular, initialFontSize=12,
        )
        self._metadata(
            c,
            title or "Picture book",
            author=author,
            subject="Digital screen edition — RGB, trim size, embedded fonts",
            keywords="children's picture book, digital edition, tablet, phone, RGB",
        )
        c.showOutline()
        bookmarks: List[str] = []

        def bookmark(key: str, label: str) -> None:
            c.bookmarkPage(key)
            c.addOutlineEntry(label, key, level=0, closed=False)
            bookmarks.append(label)

        tempdir_obj = tempfile.TemporaryDirectory(prefix="taleforge-screen-")
        temp_dir = Path(tempdir_obj.name)
        compressed_cache: Dict[tuple[str, bool], str] = {}

        def screen_image(path: str, wide: bool = False) -> str:
            key = (str(path), wide)
            if key in compressed_cache:
                return compressed_cache[key]
            width_px = max(600, int(round(page_w / mm / 25.4 * screen_dpi * (2 if wide else 1))))
            height_px = max(600, int(round(page_h / mm / 25.4 * screen_dpi)))
            compressed_cache[key] = self._compressed_screen_image(
                str(path), temp_dir, width_px, height_px, image_quality, max_bytes=300_000
            )
            return compressed_cache[key]

        has_cover = bool(cover_image and Path(cover_image).exists())
        if has_cover:
            c.setPageSize((page_w, page_h))
            c.setFillColor(SCREEN_PAPER)
            c.rect(0, 0, page_w, page_h, fill=1, stroke=0)
            self._draw_cover_image(c, screen_image(str(cover_image)), page_w, page_h)
            self._draw_screen_cover_text(c, title, author, page_w, page_h)
            bookmark("cover", "Cover")
            if pages:
                c.showPage()

        previous_image: Optional[str] = None
        for index, page in enumerate(pages):
            c.setPageSize((page_w, page_h))
            c.setFillColor(SCREEN_PAPER)
            c.rect(0, 0, page_w, page_h, fill=1, stroke=0)
            kind = str(page.get("kind", "story"))
            image_path = page_images[index] if page_images and index < len(page_images) else None
            spread = str(page.get("spread", "") or "")
            if not image_path and spread == "right" and previous_image:
                image_path = previous_image
            if image_path and spread == "left":
                previous_image = image_path
            has_image = bool(image_path and Path(image_path).exists())

            if kind != "story":
                if has_image:
                    self._draw_cover_image(
                        c, screen_image(str(image_path), wide=bool(spread)), page_w, page_h,
                        offset_x=0.0 if spread in ("", "left") else -page_w,
                        wide=bool(spread),
                    )
                self._draw_screen_matter_page(c, page, page_w, page_h, layout, title)
            else:
                if has_image:
                    self._draw_cover_image(
                        c, screen_image(str(image_path), wide=bool(spread)), page_w, page_h,
                        offset_x=0.0 if spread in ("", "left") else -page_w,
                        wide=bool(spread),
                    )
                else:
                    self._draw_screen_placeholder(c, page_w, page_h)
                if "spread_text" in page:
                    carries_text = bool(page.get("spread_text"))
                else:
                    carries_text = spread not in ({"right"} if direction == "ltr" else {"left"})
                if carries_text:
                    page["_image_path"] = image_path if has_image else ""
                    self._draw_screen_text_panel(c, page, layout)
                c.setFillColor(SCREEN_MUTED)
                c.setFont(self._regular, 8)
                c.drawCentredString(
                    page_w / 2,
                    (layout.safe_area.y_mm + 3) * mm,
                    str(page.get("page", index + 1)),
                )

            bookmark(f"page-{index + 1}", self._screen_label(page, index))
            if index < len(pages) - 1:
                c.showPage()

        c.save()
        size_bytes = path.stat().st_size
        self.last_screen_report = {
            "pages": len(pages) + (1 if has_cover else 0),
            "trim_mm": [round(layout.page_width_mm, 3), round(layout.page_height_mm, 3)],
            "bleed_mm": 0.0,
            "rgb": True,
            "cover": has_cover,
            "bookmarks": bookmarks,
            "size_bytes": size_bytes,
            "size_mb": round(size_bytes / (1024 * 1024), 2),
            "within_send_to_kindle_limit": size_bytes <= 15_500_000,
            "image_quality": image_quality,
            "screen_dpi": screen_dpi,
        }
        tempdir_obj.cleanup()
        return str(path)

    @staticmethod
    def _screen_label(page: Dict[str, Any], index: int) -> str:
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
        kind = str(page.get("kind", "story") or "story")
        return labels.get(kind, f"Page {page.get('page', index + 1)}")

    def _draw_screen_cover_text(self, c, title: str, author: str, page_w: float, page_h: float) -> None:
        panel_w = page_w - 32 * mm
        panel_h = page_h * 0.20
        panel_x = 16 * mm
        panel_y = page_h * 0.055
        c.setFillColor(SCREEN_PANEL)
        c.setStrokeColor(SCREEN_RULE)
        c.roundRect(panel_x, panel_y, panel_w, panel_h, 4 * mm, stroke=1, fill=1)
        self.text.draw_block(
            c, title or "Picture book", panel_w / mm - 12, panel_h / mm - 8,
            (panel_x + 6 * mm) / mm, (panel_y + panel_h - 4 * mm) / mm, 0,
            TextStyle(font_size=28, alignment="center", color=SCREEN_INK, leading_ratio=1.15),
            min_font_size=16,
        )
        c.setFillColor(SCREEN_MUTED)
        c.setFont(self._regular, 12)
        c.drawCentredString(page_w / 2, panel_y + 4 * mm, author or "TaleForge Studio")

    def _draw_screen_placeholder(self, c, page_w: float, page_h: float) -> None:
        c.setFillColor(SCREEN_PLACEHOLDER)
        c.rect(0, 0, page_w, page_h, fill=1, stroke=0)
        c.setFillColor(SCREEN_ACCENT)
        c.circle(page_w * 0.78, page_h * 0.78, page_w * 0.20, fill=1, stroke=0)
        c.setFillColor(SCREEN_PAPER)
        c.circle(page_w * 0.22, page_h * 0.24, page_w * 0.13, fill=1, stroke=0)

    def _draw_screen_text_panel(self, c, page: Dict[str, Any], layout: PageLayoutSpec) -> None:
        safe = layout.safe_area
        primary = str(page.get("text", "") or "")
        secondary = str(page.get("text_secondary", "") or "")
        language = str(page.get("language", "en") or "en")
        language_secondary = str(page.get("language_secondary", "") or "de")
        spread = str(page.get("spread", "") or "")
        panel_h_mm = 52.0 if spread else 34.0
        if secondary:
            panel_h_mm += 12.0
        panel_h_mm = min(panel_h_mm, max(10.0, safe.height_mm - 10.0))
        panel_x = safe.x_mm * mm
        panel_w = safe.width_mm * mm
        # No panel, no white box: type sits directly on the illustration.
        screen_color = self._contrast_text_color(
            str(page.get("_image_path", "") or ""),
            (safe.x_mm, safe.y_mm, safe.width_mm, panel_h_mm),
        )
        body_font = str(page.get("font_body", "") or "") or None
        pad = 4.0
        width_mm = safe.width_mm - pad * 2
        top_y_mm = safe.y_mm + 8.0 + panel_h_mm - pad
        if secondary:
            half = (panel_h_mm - pad * 2 - 4) / 2
            self.text.draw_block(
                c, primary, width_mm, half, safe.x_mm + pad, top_y_mm, 0,
                TextStyle(font_size=15, alignment="left", color=screen_color, language=language,
                          leading_ratio=1.5, font_family=body_font),
                min_font_size=10,
            )
            rule_y = (safe.y_mm + 8.0 + pad + half + 2) * mm
            c.setStrokeColor(screen_color)
            c.setLineWidth(0.45)
            c.line(panel_x + 2 * mm, rule_y, panel_x + panel_w - 2 * mm, rule_y)
            self.text.draw_block(
                c, secondary, width_mm, half, safe.x_mm + pad,
                safe.y_mm + 8.0 + pad + half, 0,
                TextStyle(font_size=14, alignment="left", color=screen_color,
                          language=language_secondary, leading_ratio=1.5, font_family=body_font),
                min_font_size=9,
            )
            return
        self.text.draw_block(
            c, primary, width_mm, panel_h_mm - pad * 2,
            safe.x_mm + pad, top_y_mm, 0,
            TextStyle(font_size=16, alignment="left", color=screen_color, language=language,
                      leading_ratio=1.55, font_family=body_font),
            min_font_size=10,
        )

    def _draw_screen_matter_page(
        self, c, page: Dict[str, Any], page_w: float, page_h: float,
        layout: PageLayoutSpec, book_title: str,
    ) -> None:
        kind = str(page.get("kind", ""))
        text = str(page.get("text", "") or "")
        language = str(page.get("language", "en") or "en")
        safe = layout.safe_area
        if kind == "half_title":
            self.text.draw_block(
                c, (book_title or "").upper(), safe.width_mm, 20,
                safe.x_mm, page_h / mm - 20, 0,
                TextStyle(font_size=10, alignment="center", color=SCREEN_MUTED, language=language),
                min_font_size=8,
            )
        elif kind == "title_page":
            lines = [line for line in text.split("\n") if line.strip()]
            title_text = lines[0] if lines else book_title
            subtitle_text = "\n".join(lines[1:]) if len(lines) > 1 else ""
            self.text.draw_block(
                c, title_text, safe.width_mm, 32, safe.x_mm, page_h / mm * 0.72, 0,
                TextStyle(font_size=26, alignment="center", color=SCREEN_INK,
                          language=language, leading_ratio=1.15),
                min_font_size=16,
            )
            if subtitle_text:
                self.text.draw_block(
                    c, subtitle_text, safe.width_mm, 22, safe.x_mm, page_h / mm * 0.62, 0,
                    TextStyle(font_size=14, alignment="center", color=SCREEN_SOFT_INK,
                              language=language, leading_ratio=1.35),
                    min_font_size=10,
                )
            c.setFillColor(SCREEN_MUTED)
            c.setFont(self._regular, 11)
            c.drawCentredString(page_w / 2, page_h * 0.46, "TaleForge Studio")
        elif kind == "the_end":
            self.text.draw_block(
                c, text or "The End", safe.width_mm, 30, safe.x_mm, page_h / mm * 0.58, 0,
                TextStyle(font_size=22, alignment="center", color=SCREEN_INK, language=language),
                min_font_size=14,
            )
        else:
            self.text.draw_block(
                c, text, safe.width_mm, safe.height_mm,
                safe.x_mm, safe.y_mm + safe.height_mm, 0,
                TextStyle(font_size=11, alignment="left", color=SCREEN_SOFT_INK,
                          language=language, leading_ratio=1.6),
                min_font_size=9,
            )

    def _prepared_interior_image(
        self,
        prepress: PrepressService,
        image_path: str,
        page: Dict[str, Any],
        layout: PageLayoutSpec,
        trim_size: str,
        bleed_mm: float,
        safe_margin_mm: float,
        cache: Dict[tuple, str],
    ) -> str:
        resolved = str(Path(image_path).resolve())
        spread = str(page.get("spread", "") or "")
        if spread:
            key = (resolved, "wide")
            if key not in cache:
                wide_layout = PageLayoutService.build_spread_canvas_layout(
                    trim_size=trim_size, bleed_mm=bleed_mm, safe_margin_mm=safe_margin_mm
                )
                output = self.output_dir / "prepress" / f"wide_{Path(image_path).stem}.jpg"
                cache[key] = prepress.prepare_image(
                    image_path, wide_layout, str(output), mode="cover"
                )["output"]
            return cache[key]
        key = (resolved, layout.outer_side)
        if key not in cache:
            output = self.output_dir / "prepress" / f"{Path(image_path).stem}_{layout.outer_side}.jpg"
            cache[key] = prepress.prepare_image(
                image_path, layout, str(output), mode="cover"
            )["output"]
        return cache[key]

    @staticmethod
    def _contrast_text_color(image_path: Optional[str], rect_mm: tuple) -> Any:
        """Pick near-white or near-black type from the artwork's local luminance."""
        if not image_path or not Path(image_path).exists():
            return INK
        try:
            from PIL import Image as _Image

            with _Image.open(image_path) as handle:
                image = handle.convert("L")
                width, height = image.size
                x, y, w, h = rect_mm
                # rect_mm uses bottom-left origin; PIL uses top-left.
                top = max(0, int((1.0 - (y + h) / 228.6) * height))
                bottom = min(height, int((1.0 - y / 228.6) * height))
                left = max(0, int(x / 152.4 * width))
                right = min(width, int((x + w) / 152.4 * width))
                patch = image.crop((left, top, max(left + 1, right), max(top + 1, bottom)))
                stat = sum(patch.getdata()) / max(1, len(patch.getdata()))
            return PAPER if stat < 120 else INK
        except Exception:
            return INK

    @staticmethod
    def _compose_wrap_from_panels(front_image: str, back_image: str, spec: Any) -> str:
        """Legacy fallback: build one canvas and feather the spine, never a white line."""
        from PIL import Image as _Image, ImageFilter as _ImageFilter

        k = 300 / 25.4
        width = int(round(spec.wrap_width_mm * k))
        height = int(round(spec.wrap_height_mm * k))
        canvas = _Image.new("RGB", (width, height), (245, 240, 230))
        back = _Image.open(back_image).convert("RGB")
        front = _Image.open(front_image).convert("RGB")
        back_w = int(round((spec.back.width_mm + spec.bleed_mm) * k))
        front_w = int(round((spec.front.width_mm + spec.bleed_mm) * k))
        canvas.paste(back.resize((back_w, height), _Image.Resampling.LANCZOS), (0, 0))
        canvas.paste(front.resize((front_w, height), _Image.Resampling.LANCZOS), (width - front_w, 0))
        spine_x = int(round((spec.bleed_mm + spec.back.width_mm) * k))
        spine_w = max(1, int(round(spec.spine_mm * k)))
        strip = canvas.crop((max(0, spine_x - spine_w), 0, min(width, spine_x + 2 * spine_w), height))
        strip = strip.filter(_ImageFilter.GaussianBlur(radius=max(1, spine_w / 2)))
        canvas.paste(strip.resize((spine_w, height), _Image.Resampling.LANCZOS), (spine_x, 0))
        target = Path(front_image).parent / "cover_wrap_composed.png"
        canvas.save(target, format="PNG", dpi=(300, 300))
        return str(target)

    def _draw_image_box(self, c, image_path: str, x: float, y: float,
                        width: float, height: float) -> None:
        """Cover-fit an image into an arbitrary box, clipping at the box edges."""
        from PIL import Image as _Image

        with _Image.open(image_path) as probe:
            image_w, image_h = probe.size
        scale = max(width / max(1, image_w), height / max(1, image_h))
        draw_w, draw_h = image_w * scale, image_h * scale
        dx = x - (draw_w - width) / 2
        dy = y - (draw_h - height) / 2
        c.saveState()
        clip = c.beginPath()
        clip.rect(x, y, width, height)
        c.clipPath(clip, stroke=0, fill=0)
        c.drawImage(image_path, dx, dy, width=draw_w, height=draw_h, mask="auto")
        c.restoreState()

    @staticmethod
    def _compressed_screen_image(
        image_path: str,
        temp_dir: Path,
        max_width: int,
        max_height: int,
        quality: int = 78,
        max_bytes: int = 320_000,
    ) -> str:
        from PIL import Image as _Image
        from PIL import ImageOps as _ImageOps

        with _Image.open(image_path) as handle:
            image = _ImageOps.exif_transpose(handle).convert("RGB")
        image.thumbnail((max_width, max_height), _Image.Resampling.LANCZOS)
        digest = hashlib.sha1(
            f"{image_path}:{max_width}x{max_height}:{quality}".encode("utf-8"),
            usedforsecurity=False,
        ).hexdigest()[:12]
        target = Path(temp_dir) / f"screen-{digest}.jpg"

        def encode(candidate: _Image.Image, level: int) -> bytes:
            import io
            buffer = io.BytesIO()
            candidate.save(
                buffer, format="JPEG", quality=level,
                optimize=True, progressive=True,
            )
            return buffer.getvalue()

        data = b""
        for level in (quality, 72, 68, 64, 60, 56):
            data = encode(image, level)
            if len(data) <= max_bytes:
                break
        scaled = image
        while len(data) > max_bytes and min(scaled.size) > 320:
            scaled = scaled.copy()
            scaled.thumbnail(
                (max(320, int(scaled.width * 0.85)), max(320, int(scaled.height * 0.85))),
                _Image.Resampling.LANCZOS,
            )
            data = encode(scaled, 68)
        target.write_bytes(data)
        return str(target)

    def _draw_cover_image(self, c, image_path: str, page_w: float, page_h: float,
                          offset_x: float = 0.0, wide: bool = False) -> None:
        """Cover-fit the art so it fills the page(s) edge to edge, then clip."""
        from PIL import Image as _Image

        with _Image.open(image_path) as probe:
            image_w, image_h = probe.size
        target_w = page_w * (2 if wide else 1)
        scale = max(target_w / image_w, page_h / image_h)
        draw_w, draw_h = image_w * scale, image_h * scale
        x = offset_x - (draw_w - target_w) / 2
        y = -(draw_h - page_h) / 2

        c.saveState()
        clip = c.beginPath()
        clip.rect(0, 0, page_w, page_h)
        c.clipPath(clip, stroke=0, fill=0)
        c.drawImage(image_path, x, y, width=draw_w, height=draw_h, mask="auto")
        c.restoreState()

    def _draw_text_panel(self, c, page: Dict[str, Any], layout, page_w: float):
        """Set story text directly in the planned negative-space zone.

        There is no white panel and no rounded box: the artwork remains visible
        edge to edge. Type colour is sampled from the local art luminance.
        """
        safe = layout.safe_area
        trim_x = layout.trim_x_mm
        trim_y = layout.trim_y_mm
        primary = str(page.get("text", "") or "")
        secondary = str(page.get("text_secondary", "") or "")
        language = str(page.get("language", "en") or "en")
        language_secondary = str(page.get("language_secondary", "") or "de")
        zone = str(page.get("text_position") or page.get("negative_space_zone") or "bottom").lower()
        if zone not in ("top", "bottom", "left", "right", "top_left", "top_right", "bottom_left", "bottom_right"):
            zone = "bottom"

        vertical = zone in ("top", "bottom", "top_left", "top_right", "bottom_left", "bottom_right")
        panel_h_mm = (56.0 if secondary else 42.0) if vertical else max(42.0, safe.height_mm * 0.72)
        panel_h_mm = min(panel_h_mm, max(10.0, safe.height_mm - 10.0))
        panel_w_mm = safe.width_mm if vertical else max(30.0, safe.width_mm * 0.54)
        panel_x_mm = trim_x + safe.x_mm
        if zone in ("right", "top_right", "bottom_right"):
            panel_x_mm = trim_x + safe.x_mm + safe.width_mm - panel_w_mm
        if zone in ("top", "top_left", "top_right"):
            panel_y_mm = trim_y + safe.y_mm + safe.height_mm - panel_h_mm
        else:
            panel_y_mm = trim_y + safe.y_mm

        image_path = str(page.get("_image_path", "") or "")
        text_color = self._contrast_text_color(
            image_path,
            (panel_x_mm, panel_y_mm, panel_w_mm, panel_h_mm),
        )
        # German is typically 20-30% longer; bilingual pages carry two texts.
        base_size = 12.5 if secondary else 14.5
        min_size = 8.0 if secondary else 9.5
        body_font = str(page.get("font_body", "") or "") or None
        pad = 3.0
        width_mm = panel_w_mm - pad * 2
        top_y_mm = panel_y_mm + panel_h_mm - pad

        if secondary:
            gap = 4.0
            half = max(10.0, (panel_h_mm - pad * 2 - gap) / 2)
            fit = self.text.draw_block(
                c, primary, width_mm, half, panel_x_mm + pad, top_y_mm, 0,
                TextStyle(font_size=base_size, alignment="left", color=text_color,
                          language=language, leading_ratio=1.38, font_family=body_font),
                min_font_size=min_size,
            )
            rule_y = (panel_y_mm + pad + half + gap / 2) * mm
            c.saveState()
            c.setStrokeColor(text_color)
            c.setLineWidth(0.45)
            c.line(panel_x_mm * mm + 2 * mm, rule_y,
                   (panel_x_mm + panel_w_mm) * mm - 2 * mm, rule_y)
            c.restoreState()
            bottom = self.text.draw_block(
                c, secondary, width_mm, half, panel_x_mm + pad,
                panel_y_mm + pad + half + gap / 2, 0,
                TextStyle(font_size=base_size, alignment="left", color=text_color,
                          language=language_secondary, leading_ratio=1.38, font_family=body_font),
                min_font_size=min_size,
            )
            return fit if fit.fitted and not fit.overflow_text else bottom

        return self.text.draw_block(
            c, primary, width_mm, panel_h_mm - pad * 2,
            panel_x_mm + pad, top_y_mm, 0,
            TextStyle(font_size=base_size, alignment="left", color=text_color,
                      language=language, leading_ratio=1.48, font_family=body_font),
            min_font_size=min_size,
        )

    def _draw_layout_guides(self, c, layout: PageLayoutSpec) -> None:
        c.saveState()
        c.setStrokeColor(LIGHT_LINE)
        c.setLineWidth(0.4)
        c.setDash(3, 3)
        c.rect(
            layout.trim_x_mm * mm, layout.trim_y_mm * mm,
            layout.page_width_mm * mm, layout.page_height_mm * mm,
            fill=0, stroke=1,
        )
        c.restoreState()

    def _draw_matter_page(self, c, page: Dict[str, Any], page_w: float, page_h: float,
                          layout: PageLayoutSpec, book_title: str) -> None:
        """Half-title, title page, copyright, dedication, the end, colophon…"""
        kind = str(page.get("kind", ""))
        text = str(page.get("text", "") or "")
        secondary = str(page.get("text_secondary", "") or "")
        language = str(page.get("language", "en") or "en")
        language_secondary = str(page.get("language_secondary", "") or "de")
        trim_x = layout.trim_x_mm
        trim_y = layout.trim_y_mm
        trim_w = layout.page_width_mm
        trim_h = layout.page_height_mm
        centre_x = (trim_x + trim_w / 2) * mm

        safe = layout.safe_area
        safe_x = trim_x + safe.x_mm
        if kind == "half_title":
            self.text.draw_block(
                c, (book_title or "").upper(), safe.width_mm, 20,
                safe_x, trim_y + trim_h - 24, 0,
                TextStyle(font_size=10, alignment="center", color=MUTED, language=language),
                min_font_size=8,
            )
            if secondary:
                self.text.draw_block(
                    c, secondary.upper(), safe.width_mm, 14,
                    safe_x, trim_y + trim_h - 38, 0,
                    TextStyle(font_size=9, alignment="center", color=MUTED,
                              language=language_secondary),
                    min_font_size=8,
                )
        elif kind == "title_page":
            lines = [line for line in text.split("\n") if line.strip()]
            title_text = lines[0] if lines else book_title
            subtitle_text = "\n".join(lines[1:]) if len(lines) > 1 else ""
            self.text.draw_block(
                c, title_text, safe.width_mm, 32,
                safe_x, trim_y + trim_h * 0.70, 0,
                TextStyle(font_size=26, alignment="center", color=INK,
                          language=language, leading_ratio=1.15),
                min_font_size=16,
            )
            if subtitle_text:
                self.text.draw_block(
                    c, subtitle_text, safe.width_mm, 22,
                    safe_x, trim_y + trim_h * 0.62, 0,
                    TextStyle(font_size=14, alignment="center", color=SOFT_INK,
                              language=language, leading_ratio=1.35),
                    min_font_size=10,
                )
            if secondary:
                secondary_lines = [line for line in secondary.split("\n") if line.strip()]
                secondary_title = secondary_lines[0] if secondary_lines else secondary
                secondary_subtitle = "\n".join(secondary_lines[1:]) if len(secondary_lines) > 1 else ""
                self.text.draw_block(
                    c, secondary_title, safe.width_mm, 24,
                    safe_x, trim_y + trim_h * 0.54, 0,
                    TextStyle(font_size=18, alignment="center", color=SOFT_INK,
                              language=language_secondary, leading_ratio=1.2),
                    min_font_size=12,
                )
                if secondary_subtitle:
                    self.text.draw_block(
                        c, secondary_subtitle, safe.width_mm, 18,
                        safe_x, trim_y + trim_h * 0.49, 0,
                        TextStyle(font_size=12, alignment="center", color=MUTED,
                                  language=language_secondary, leading_ratio=1.35),
                        min_font_size=9,
                    )
            c.setFillColor(MUTED)
            c.setFont(self._regular, 11)
            author_y = trim_y + trim_h * (0.40 if secondary else 0.46)
            c.drawCentredString(centre_x, author_y * mm, "TaleForge Studio")
        elif kind == "the_end":
            self.text.draw_block(
                c, text or "The End", safe.width_mm, 30,
                safe_x, trim_y + trim_h * 0.58, 0,
                TextStyle(font_size=22, alignment="center", color=INK, language=language),
                min_font_size=14,
            )
            if secondary:
                self.text.draw_block(
                    c, secondary, safe.width_mm, 20,
                    safe_x, trim_y + trim_h * 0.50, 0,
                    TextStyle(font_size=16, alignment="center", color=SOFT_INK,
                              language=language_secondary),
                    min_font_size=11,
                )
        else:
            box_w = trim_w - 36.0
            if secondary:
                half_h = max(18.0, (trim_h - 90.0) / 2)
                self.text.draw_block(
                    c, text, box_w, half_h,
                    trim_x + 18.0, trim_y + trim_h - 45.0, 0,
                    TextStyle(font_size=10.5, alignment="left", color=SOFT_INK,
                              language=language, leading_ratio=1.55),
                    min_font_size=8,
                )
                self.text.draw_block(
                    c, secondary, box_w, half_h,
                    trim_x + 18.0, trim_y + trim_h / 2 - 6.0, 0,
                    TextStyle(font_size=10.5, alignment="left", color=MUTED,
                              language=language_secondary, leading_ratio=1.55),
                    min_font_size=8,
                )
            else:
                self.text.draw_block(
                    c, text, box_w, trim_h - 90.0,
                    trim_x + 18.0, trim_y + trim_h - 45.0, 0,
                    TextStyle(font_size=10.5, alignment="left", color=SOFT_INK, language=language,
                              leading_ratio=1.6),
                    min_font_size=9,
                )

    # -------------------------------------------------------- coloring book
    def render_coloring_book_pdf(
        self,
        pages: List[Dict[str, Any]],
        output_name: str = "coloring_book.pdf",
        title: str = "",
        trim_size: str = "US_8_5_X_8_5",
        bleed_mm: float = KDP_BLEED_MM,
    ) -> str:
        """Title page + one line-art page per illustration, full page, KDP-friendly."""
        layout = self._layout(trim_size, "full_bleed", bleed_mm)
        page_w = layout.page_box_mm[0] * mm
        page_h = layout.page_box_mm[1] * mm
        # A spread reuses one wide image on both pages. Render it once so the
        # coloring book never contains two identical pages for one spread.
        unique_pages: List[Dict[str, Any]] = []
        seen_images: set = set()
        for page in pages:
            if page.get("kind") == "title":
                unique_pages.append(page)
                continue
            image_path = page.get("image")
            if not image_path or not Path(image_path).exists():
                continue
            resolved = str(Path(image_path).resolve())
            if resolved in seen_images:
                continue
            seen_images.add(resolved)
            unique_pages.append(page)
        pages = unique_pages

        path = self._safe_output_path(output_name)
        c = canvas.Canvas(str(path), pagesize=(page_w, page_h))
        self._metadata(c, title or "Coloring book", subject="Children's coloring book interior")

        for index, page in enumerate(pages):
            c.setPageSize((page_w, page_h))
            c.setFillColor(PAPER)
            c.rect(0, 0, page_w, page_h, fill=1, stroke=0)
            image_path = page.get("image")
            if page.get("kind") == "title":
                c.setFillColor(INK)
                c.setFont(self._bold(title), 24)
                c.drawCentredString(page_w / 2, page_h * 0.58, title or "Coloring Book")
                c.setFont(self._regular, 12)
                c.setFillColor(MUTED)
                c.drawCentredString(page_w / 2, page_h * 0.52, page.get("text", ""))
            elif image_path and Path(image_path).exists():
                self._draw_cover_image(c, image_path, page_w, page_h)
                c.setFillColor(DIM)
                c.setFont(self._regular, 9)
                c.drawCentredString(page_w / 2, 8 * mm, str(page.get("page", index + 1)))
            if index < len(pages) - 1:
                c.showPage()
        c.save()
        self.last_layout_report = {"pages": len(pages), "coloring": True}
        return str(path)

    # ------------------------------------------------------------ coloring book
    def render_coloring_pdf(
        self,
        image_paths: Iterable[str],
        output_name: str = "coloring_book.pdf",
        trim_size: str = "US_8_5_X_8_5",
        bleed_mm: float = 0.0,
        crop_marks: bool = False,
    ) -> str:
        layout = self._layout(trim_size, "single", bleed_mm)
        total_w = layout.page_box_mm[0] * mm
        total_h = layout.page_box_mm[1] * mm

        path = self._safe_output_path(output_name)
        c = canvas.Canvas(str(path), pagesize=(total_w, total_h))
        self._metadata(c, "Coloring Book", subject="Children's coloring book interior")

        margin = 8 * mm
        box_w = total_w - 2 * margin
        box_h = total_h - 2 * margin

        items = [p for p in image_paths if Path(p).exists()]
        if not items:
            c.setFont(self._regular, 11)
            c.drawString(margin, total_h / 2, "No coloring pages were supplied.")

        for idx, image_path in enumerate(items):
            c.drawImage(
                image_path, margin, margin, width=box_w, height=box_h,
                preserveAspectRatio=True, anchor="c", mask="auto",
            )
            c.setFont(self._regular, 8)
            c.drawCentredString(total_w / 2, margin / 2, str(idx + 1))
            if crop_marks:
                self._draw_crop_marks(c, total_w, total_h, max(bleed_mm, 0))
            if idx < len(items) - 1:
                c.showPage()

        c.save()
        return str(path)

    # ------------------------------------------------------------------- utils
    @staticmethod
    def wrap_text(text: str, max_chars: int = 50) -> List[str]:
        words = text.split()
        lines: List[str] = []
        current = ""
        for word in words:
            candidate = f"{current} {word}".strip()
            if len(candidate) <= max_chars:
                current = candidate
            else:
                if current:
                    lines.append(current)
                current = word
        if current:
            lines.append(current)
        return lines

    def _draw_wrapped_center(
        self, c, text: str, cx: float, top_y: float, max_width: float, font_size: int, font_name: str
    ) -> None:
        approximate_chars = max(12, int(max_width / (font_size * 0.52)))
        y = top_y
        for line in self.wrap_text(text, approximate_chars):
            c.drawCentredString(cx, y, line)
            y -= font_size * 1.25
