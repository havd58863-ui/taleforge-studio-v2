"""Print production: ICC CMYK, total ink coverage, PDF/X and print boxes.

The service is deliberately explicit about what it can and cannot measure:

* images are converted with a real CMYK ICC profile and checked pixel by pixel for
  ``C + M + Y + K <= 240%``;
* PDF pages are measured with Ghostscript ``inkcov`` and, for the maximum rather
  than the average, with ``tiffsep`` separations;
* PDF/X-1a:2001 (or PDF/X-3:2002) is produced by Ghostscript using a generated
  ``PDFX_def.ps`` with an OutputIntent and ``--permit-file-read`` for the ICC folder.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import numpy as np
from PIL import Image, ImageCms

from app.config import strict_production_enabled
from app.services.page_layout_service import (
    KDP_BLEED_MM,
    KDP_SAFE_MARGIN_MM,
    PageLayoutService,
    PageLayoutSpec,
)
from app.services.print_image_service import PrintImageService

DEFAULT_TIC_LIMIT = 240.0
# Leave headroom for the Ghostscript/PDF-X colour conversion, which can lift the
# measured tiffsep total slightly above the image-level check.
TIC_HEADROOM = 12.0
PDFX_VERSIONS = {
    "1a": ("PDF/X-1a:2001", "1"),
    "3": ("PDF/X-3:2002", "3"),
}


def normalize_isbn(value: str) -> str:
    return re.sub(r"[^0-9Xx]", "", str(value or "")).upper()


def isbn13_check_digit(first12: str) -> str:
    digits = normalize_isbn(first12)
    if len(digits) != 12 or not digits.isdigit():
        raise ValueError("ISBN-13 needs exactly 12 digits before the check digit")
    total = sum(int(digit) * (1 if index % 2 == 0 else 3) for index, digit in enumerate(digits))
    return str((10 - total % 10) % 10)


def validate_isbn13(value: str) -> bool:
    digits = normalize_isbn(value)
    if len(digits) != 13 or not digits.isdigit():
        return False
    return digits[-1] == isbn13_check_digit(digits[:12])


def is_dummy_isbn(value: str) -> bool:
    digits = normalize_isbn(value)
    if len(digits) != 13:
        return False
    if digits in {"9780000000000", "9780000000002"}:
        return True
    # A placeholder normally has a real prefix and a body of only zeros.
    return digits[3:12] == "000000000"


class PrepressError(RuntimeError):
    """Raised when a required prepress resource or conversion is missing."""


class PrepressService:
    def __init__(
        self,
        strict: Optional[bool] = None,
        cmyk_profile: Optional[str] = None,
        tic_limit: Optional[float] = None,
        pdfx_version: Optional[str] = None,
    ) -> None:
        self.strict = strict_production_enabled() if strict is None else strict
        self.tic_limit = float(
            tic_limit if tic_limit is not None else os.getenv("PREPRESS_TIC_LIMIT", DEFAULT_TIC_LIMIT)
        )
        self.pdfx_version = (pdfx_version or os.getenv("PREPRESS_PDFX_VERSION", "1a")).lower()
        if self.pdfx_version not in PDFX_VERSIONS:
            self.pdfx_version = "1a"
        self.cmyk_profile = self._resolve_cmyk_profile(cmyk_profile)
        self.print_images = PrintImageService()

    # ------------------------------------------------------------------ profile
    @staticmethod
    def _profile_candidates(explicit: Optional[str]) -> List[Path]:
        candidates: List[Path] = []
        for value in (
            explicit,
            os.getenv("PREPRESS_CMYK_ICC"),
            os.getenv("PRINT_CMYK_ICC"),
            os.getenv("ICC_PROFILE_PATH"),
        ):
            if value:
                candidates.append(Path(value))
        repo = Path(__file__).resolve().parents[2]
        for root in (repo / "assets" / "icc", Path("/usr/share/color/icc")):
            if root.exists():
                for pattern in (
                    "*FOGRA39*.icc", "*FOGRA39*.icm", "*USWebCoatedSWOP*.icc",
                    "*USWebCoatedSWOP*.icm", "*ISOcoated*.icc", "*ISOcoated*.icm",
                    "*Coated*.icc", "ghostscript/default_cmyk.icc",
                ):
                    candidates.extend(sorted(root.rglob(pattern)))
        return candidates

    @staticmethod
    def _is_cmyk_profile(path: Path) -> bool:
        try:
            profile = ImageCms.ImageCmsProfile(str(path))
            return str(profile.profile.xcolor_space).upper() == "CMYK"
        except Exception:
            return False

    def _resolve_cmyk_profile(self, explicit: Optional[str]) -> Optional[str]:
        for candidate in self._profile_candidates(explicit):
            if candidate.exists() and self._is_cmyk_profile(candidate):
                return str(candidate)
        if self.strict:
            raise PrepressError(
                "STRICT_PRODUCTION requires a CMYK ICC profile; set PREPRESS_CMYK_ICC "
                "to a FOGRA39/USWebCoatedSWOP/ISO Coated profile"
            )
        return None

    def status(self) -> Dict[str, Any]:
        return {
            "strict": self.strict,
            "cmyk_profile": self.cmyk_profile,
            "cmyk_ready": bool(self.cmyk_profile),
            "tic_limit": self.tic_limit,
            "ghostscript": shutil.which("gs"),
            "qpdf": shutil.which("qpdf"),
            "pdffonts": shutil.which("pdffonts"),
        }

    # ------------------------------------------------------------------- images
    @staticmethod
    def measure_image_tic(image_path: str) -> Dict[str, Any]:
        with Image.open(image_path) as handle:
            image = handle.convert("CMYK")
            arr = np.asarray(image, dtype=np.float32)
        total = arr.sum(axis=2) / 255.0 * 100.0
        return {
            "max_tic_pct": round(float(total.max()), 2),
            "mean_tic_pct": round(float(total.mean()), 2),
            "over_limit_pct": round(float((total > DEFAULT_TIC_LIMIT).mean() * 100.0), 3),
        }

    @staticmethod
    def enforce_image_tic(
        image_path: str,
        output_path: Optional[str] = None,
        limit: float = DEFAULT_TIC_LIMIT,
    ) -> Dict[str, Any]:
        """Scale CMY down where ``C+M+Y+K`` exceeds the limit; keep K intact."""
        with Image.open(image_path) as handle:
            image = handle.convert("CMYK")
            arr = np.asarray(image, dtype=np.float32)
        before = arr.sum(axis=2) / 255.0 * 100.0
        c, m, y, k = (arr[..., index].copy() for index in range(4))
        cmy = c + m + y
        allowed = (limit / 100.0 * 255.0) - k
        scale = np.ones_like(cmy)
        over = cmy > np.maximum(0.0, allowed)
        scale[over] = np.maximum(0.0, allowed[over]) / np.maximum(1e-6, cmy[over])
        arr[..., 0] = c * scale
        arr[..., 1] = m * scale
        arr[..., 2] = y * scale
        arr = np.clip(arr, 0, 255).astype(np.uint8)
        after = arr.sum(axis=2) / 255.0 * 100.0
        output = Path(output_path or image_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        result = Image.fromarray(arr, mode="CMYK")
        kwargs: Dict[str, Any] = {"dpi": (300, 300)}
        if output.suffix.lower() in (".jpg", ".jpeg"):
            kwargs.update({"quality": 95, "subsampling": 0})
        result.save(output, **kwargs)
        return {
            "path": str(output),
            "limit_pct": round(float(limit), 2),
            "max_before_pct": round(float(before.max()), 2),
            "max_after_pct": round(float(after.max()), 2),
            "mean_after_pct": round(float(after.mean()), 2),
            "over_limit_pct": round(float((after > limit + 0.01).mean() * 100.0), 3),
            "changed": bool((after > limit + 0.01).any()),
        }

    def prepare_image(
        self,
        source_image: str,
        layout: PageLayoutSpec,
        output_path: str,
        mode: str = "cover",
        allow_upscale: bool = True,
    ) -> Dict[str, Any]:
        """Call PrintImageService.prepare, convert to CMYK and enforce TIC."""
        prepared = self.print_images.prepare(
            source_image,
            layout,
            output_path=output_path,
            mode=mode,
            allow_upscale=allow_upscale,
            cmyk=True,
            icc_profile=self.cmyk_profile,
        )
        image_limit = max(0.0, self.tic_limit - TIC_HEADROOM)
        tic = self.enforce_image_tic(prepared["output"], prepared["output"], image_limit)
        prepared["tic"] = tic
        prepared["cmyk"] = True
        prepared["colour_managed"] = bool(self.cmyk_profile)
        return prepared

    def prepare_cover_panel(
        self,
        source_image: str,
        side: str,
        output_path: str,
        trim_size: str = "US_8_5_X_8_5",
        bleed_mm: float = KDP_BLEED_MM,
        safe_margin_mm: float = KDP_SAFE_MARGIN_MM,
    ) -> Dict[str, Any]:
        layout = PageLayoutService.build_interior_layout(
            trim_size=trim_size,
            side="right" if side == "front" else "left",
            page_type="full_bleed",
            bleed_mm=bleed_mm,
            safe_margin_mm=safe_margin_mm,
        )
        return self.prepare_image(source_image, layout, output_path, mode="cover")

    # ----------------------------------------------------------------- PDF ink
    @staticmethod
    def _parse_inkcov(stdout: str) -> List[Dict[str, float]]:
        pages: List[Dict[str, float]] = []
        pattern = re.compile(
            r"(?:Page\s+(\d+)\s+)?([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+CMYK",
            re.IGNORECASE,
        )
        for index, line in enumerate((stdout or "").splitlines(), 1):
            match = pattern.search(line)
            if not match:
                continue
            c, m, y, k = (float(match.group(i)) for i in range(2, 6))
            pages.append({
                "page": int(match.group(1) or index),
                "c_pct": round(c * 100, 2),
                "m_pct": round(m * 100, 2),
                "y_pct": round(y * 100, 2),
                "k_pct": round(k * 100, 2),
                "mean_tic_pct": round((c + m + y + k) * 100, 2),
            })
        return pages

    def measure_pdf_ink(self, pdf_path: str, dpi: int = 72) -> Dict[str, Any]:
        """Return average inkcov and per-page maximum TIC from tiffsep separations."""
        gs = shutil.which("gs")
        if not gs:
            return {"available": False, "reason": "ghostscript not installed", "pages": [], "max_tic_pct": None}
        try:
            cov = subprocess.run(
                [gs, "-q", "-o", "-", "-sDEVICE=inkcov", str(pdf_path)],
                capture_output=True, text=True, timeout=300,
            )
            pages = self._parse_inkcov(cov.stdout)
        except Exception as exc:
            return {"available": False, "reason": f"inkcov failed: {exc}", "pages": [], "max_tic_pct": None}
        maxima: List[Dict[str, Any]] = []
        try:
            with tempfile.TemporaryDirectory(prefix="taleforge-tic-") as tmp:
                out = Path(tmp) / "sep%d.tif"
                subprocess.run(
                    [
                        gs, "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER",
                        "-sDEVICE=tiffsep", f"-r{dpi}",
                        f"-sOutputFile={out}", str(pdf_path),
                    ],
                    capture_output=True, text=True, timeout=600, check=True,
                )
                groups: Dict[str, Dict[str, Path]] = {}
                for file in Path(tmp).glob("sep*"):
                    match = re.match(r"(.*)\((Cyan|Magenta|Yellow|Black)\)\.tif$", file.name)
                    if not match:
                        continue
                    groups.setdefault(match.group(1), {})[match.group(2)] = file
                for prefix, channels in sorted(groups.items()):
                    if not {"Cyan", "Magenta", "Yellow", "Black"} <= set(channels):
                        continue
                    arrays = []
                    for name in ("Cyan", "Magenta", "Yellow", "Black"):
                        with Image.open(channels[name]) as channel:
                            # tiffsep stores 255 for no ink and 0 for solid ink.
                            arrays.append(255.0 - np.asarray(channel.convert("L"), dtype=np.float32))
                    total = sum(arrays) / 255.0 * 100.0
                    maxima.append({
                        "page": prefix,
                        "max_tic_pct": round(float(total.max()), 2),
                        "mean_tic_pct": round(float(total.mean()), 2),
                        "over_limit_pct": round(float((total > self.tic_limit).mean() * 100.0), 3),
                    })
        except Exception as exc:
            return {
                "available": False,
                "reason": f"tiffsep failed: {exc}",
                "pages": pages,
                "max_tic_pct": None,
            }
        for item in maxima:
            match = re.search(r"(\d+)$", str(item["page"]))
            if not match:
                continue
            index = int(match.group(1)) - 1
            if 0 <= index < len(pages):
                pages[index]["mean_tic_pct"] = item["mean_tic_pct"]
                pages[index]["max_tic_pct"] = item["max_tic_pct"]
        max_tic = max((item["max_tic_pct"] for item in maxima), default=None)
        return {
            "available": True,
            "pages": pages,
            "separation_pages": maxima,
            "max_tic_pct": max_tic,
            "tic_limit": self.tic_limit,
            "passed": max_tic is not None and max_tic <= self.tic_limit + 0.01,
        }

    # ------------------------------------------------------------------- PDF/X
    @staticmethod
    def _ps_escape(text: str) -> str:
        return str(text).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    def _pdfx_definition(self, title: str, version: str) -> str:
        if not self.cmyk_profile:
            raise PrepressError("a CMYK ICC profile is required to build a PDF/X OutputIntent")
        label, _ = PDFX_VERSIONS[version]
        profile = self._ps_escape(self.cmyk_profile)
        title = self._ps_escape(title or "TaleForge Studio")
        return f"""%!
/ICCProfile ({profile}) def
[ /GTS_PDFXVersion ({label})
  /Title ({title})
  /Trapped /False
/DOCINFO pdfmark
[/_objdef {{icc_PDFX}} /type /stream /OBJ pdfmark
[{{icc_PDFX}} << /N 4 >> /PUT pdfmark
[{{icc_PDFX}} ICCProfile (r) file /PUT pdfmark
[/_objdef {{OutputIntent_PDFX}} /type /dict /OBJ pdfmark
[{{OutputIntent_PDFX}} <<
  /Type /OutputIntent
  /S /GTS_PDFX
  /OutputCondition (Commercial and specialty printing)
  /Info (TaleForge Studio CMYK)
  /OutputConditionIdentifier (CGATS TR001)
  /RegistryName (http://www.color.org)
  /DestOutputProfile {{icc_PDFX}}
>> /PUT pdfmark
[{{Catalog}} <</OutputIntents [ {{OutputIntent_PDFX}} ]>> /PUT pdfmark
"""

    def normalize_pdf_x(
        self,
        input_pdf: str,
        output_pdf: str,
        title: str = "",
        version: str = "1a",
    ) -> Dict[str, Any]:
        gs = shutil.which("gs")
        if not gs:
            raise PrepressError("Ghostscript is required for PDF/X normalization")
        version = version if version in PDFX_VERSIONS else "1a"
        profile_dir = str(Path(self.cmyk_profile).parent) if self.cmyk_profile else ""
        with tempfile.TemporaryDirectory(prefix="taleforge-pdfx-") as tmp:
            definition = Path(tmp) / "PDFX_def.ps"
            definition.write_text(self._pdfx_definition(title, version), encoding="utf-8")
            output = Path(output_pdf)
            output.parent.mkdir(parents=True, exist_ok=True)
            command = [
                gs, "--permit-file-read=" + profile_dir + "/", "-dSAFER",
                "-dBATCH", "-dNOPAUSE", "-dNOOUTERSAVE", "-sDEVICE=pdfwrite",
                "-dPDFX" if version == "1a" else "-dPDFX=3",
                "-dCompatibilityLevel=1.3",
                "-sColorConversionStrategy=CMYK",
                "-dProcessColorModel=/DeviceCMYK",
                "-dEmbedAllFonts=true", "-dSubsetFonts=true", "-dCompressFonts=true",
                "-dAutoRotatePages=/None", "-dDetectDuplicateImages=true",
                f"-sOutputFile={output}", str(definition), str(input_pdf),
            ]
            result = subprocess.run(command, capture_output=True, text=True, timeout=900)
            if result.returncode != 0 or not output.exists():
                raise PrepressError(
                    "Ghostscript PDF/X normalization failed: "
                    + (result.stderr or result.stdout)[-2000:]
                )
        return {
            "path": str(output),
            "version": PDFX_VERSIONS[version][0],
            "icc_profile": self.cmyk_profile,
        }

    # ------------------------------------------------------------------- boxes
    @staticmethod
    def apply_boxes(pdf_path: str, boxes: Sequence[Dict[str, float]]) -> None:
        """Write MediaBox/TrimBox/BleedBox in PDF points for each page."""
        import pymupdf

        document = pymupdf.open(pdf_path)
        try:
            if len(document) != len(boxes):
                raise PrepressError(
                    f"box list has {len(boxes)} entries but PDF has {len(document)} pages"
                )
            for page, box in zip(document, boxes):
                media = pymupdf.Rect(
                    0.0, 0.0,
                    round(float(box["media_w_pt"]), 3),
                    round(float(box["media_h_pt"]), 3),
                )
                trim = pymupdf.Rect(
                    round(float(box["trim_x_pt"]), 3),
                    round(float(box["trim_y_pt"]), 3),
                    round(float(box["trim_x_pt"]) + float(box["trim_w_pt"]), 3),
                    round(float(box["trim_y_pt"]) + float(box["trim_h_pt"]), 3),
                )
                trim = trim & media
                page.set_mediabox(media)
                # set_mediabox stores PDF coordinates at fixed precision and
                # removes every optional page box. Reload to read the exact
                # persisted bounds before defining boxes that must fit inside.
                page = document.reload_page(page)
                actual_media = page.mediabox
                bleed = page.cropbox
                if not actual_media.contains(bleed):
                    raise PrepressError("persisted CropBox is outside MediaBox")
                page.set_bleedbox(bleed)
                page.set_cropbox(bleed)
                page.set_trimbox(trim)
            tmp = Path(str(pdf_path) + ".boxes")
            document.save(tmp, garbage=3, deflate=True)
        finally:
            document.close()
        Path(tmp).replace(pdf_path)

    @staticmethod
    def boxes_for_interior(layouts: Sequence[PageLayoutSpec]) -> List[Dict[str, float]]:
        k = 72.0 / 25.4
        boxes = []
        for layout in layouts:
            width, height = layout.page_box_mm
            boxes.append({
                "media_w_pt": width * k,
                "media_h_pt": height * k,
                "trim_x_pt": layout.trim_x_mm * k,
                "trim_y_pt": layout.trim_y_mm * k,
                "trim_w_pt": layout.page_width_mm * k,
                "trim_h_pt": layout.page_height_mm * k,
            })
        return boxes

    @staticmethod
    def boxes_for_cover(spec: Any) -> List[Dict[str, float]]:
        k = 72.0 / 25.4
        return [{
            "media_w_pt": spec.wrap_width_mm * k,
            "media_h_pt": spec.wrap_height_mm * k,
            "trim_x_pt": spec.bleed_mm * k,
            "trim_y_pt": spec.bleed_mm * k,
            "trim_w_pt": (2 * spec.front.width_mm + spec.spine_mm) * k,
            "trim_h_pt": spec.front.height_mm * k,
        }]
