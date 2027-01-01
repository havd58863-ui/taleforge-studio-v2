"""Print preparation — takes any illustration and makes it press-ready.

Steps, in order:

1. **Resolution check** — the artwork must reach the page's pixel size at 300 dpi.
2. **Upscale** — if it falls short: Real-ESRGAN through spandrel (tiled),
   then the optional ncnn binary, otherwise Lanczos + unsharp with a warning.
3. **Fit** — placed on the exact trim+bleed page (no margins cropped away).
4. **Sharpen** — unsharp mask after resampling (restores line-art crispness).
5. **Colour** — optional CMYK conversion (ICC-managed when a printer profile is given).
6. **Metadata** — EXIF stripped.
7. **Gate** — measured quality gate; a page that fails is returned with reasons, never silently accepted.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional

from PIL import Image, ImageOps

from app.services.image_fit_service import ImageFitService
from app.services.page_layout_service import PageLayoutSpec
from app.services.quality_service import QualityService
from app.services.storage_paths import (
    AllowedRoots,
    authorize_existing,
    normalize_allowed_roots,
    reserve_output,
)

MM_PER_INCH = 25.4


class PrintImageService:
    def __init__(self) -> None:
        self.upscaler = os.getenv("REALESRGAN_BIN", "").strip()
        self.ai_upscaler = os.getenv("IMAGE_SUPERRES", "1").strip().lower() in ("1", "true", "yes")

    # ------------------------------------------------------------------ public
    def prepare(
        self,
        source_image: str,
        layout: PageLayoutSpec,
        output_path: Optional[str] = None,
        mode: str = "cover",
        target_dpi: int = 300,
        allow_upscale: bool = True,
        cmyk: bool = False,
        icc_profile: Optional[str] = None,
        *,
        allowed_roots: AllowedRoots,
    ) -> Dict[str, Any]:
        """Upscale, fit and gate one page.

        ``allowed_roots`` is mandatory and names every storage directory this
        call may touch. The source and the destination are authorized
        separately against that set, because artwork usually lives in the
        private reference tree while the prepared page lands in the output
        tree — one shared root would reject that legitimate pairing.
        """
        roots = normalize_allowed_roots(allowed_roots)
        source = authorize_existing(source_image, roots)
        reservation = reserve_output(
            output_path or str(source.with_name(f"{source.stem}.print.png")),
            roots,
            create_parents=True,
        )

        try:
            return self._render_page(
                source=source,
                reservation=reservation,
                layout=layout,
                mode=mode,
                target_dpi=target_dpi,
                cmyk=cmyk,
                icc_profile=icc_profile,
                allow_upscale=allow_upscale,
            )
        except BaseException:
            reservation.close()
            try:
                reservation.path.unlink()
            except FileNotFoundError:
                pass
            raise

    def _render_page(
        self,
        *,
        source,
        reservation,
        layout,
        mode,
        target_dpi,
        cmyk,
        icc_profile,
        allow_upscale,
    ):
        target = reservation.path
        target_w, target_h = layout.page_px
        try:
            with Image.open(source) as probe:
                source_w, source_h = probe.size
        except OSError as exc:
            raise FileNotFoundError(source) from exc

        shortest_ratio = min(source_w / target_w, source_h / target_h)
        upscale_used = None
        working = source

        if shortest_ratio < 0.95:
            if not allow_upscale:
                raise ValueError(
                    f"artwork is {source_w}x{source_h}px but the page needs {target_w}x{target_h}px at {target_dpi} dpi"
                )
            working, upscale_used = self.upscale(source, target_w, target_h)

        output = target
        edges = getattr(layout, "bleed_edges_mm", {})
        fitted = ImageFitService.fit_to_page(
            str(working),
            str(output),
            page_width_mm=layout.page_width_mm,
            page_height_mm=layout.page_height_mm,
            bleed_mm=layout.bleed_mm,
            safe_margin_mm=layout.safe_margin_mm,
            dpi=target_dpi,
            mode=mode,
            sharpen=True,
            bleed_left_mm=edges.get("left"),
            bleed_right_mm=edges.get("right"),
            bleed_top_mm=edges.get("top"),
            bleed_bottom_mm=edges.get("bottom"),
        )

        final_path = fitted
        if cmyk:
            converted = ImageFitService.convert_to_cmyk(fitted, str(output.with_name(output.stem + ".cmyk.jpg")), icc_profile, target_dpi)
            final_path = converted["path"]

        # The gated file is the one this service just wrote, so the gate measures the
        # bytes already in hand: no path derived from the request is handed to the
        # quality service, which keeps every filesystem decision inside this call.
        with Image.open(final_path) as written:
            handle = written.fp
            if handle is None:  # PIL keeps the stream for file-backed images
                raise ValueError(f"{final_path} has no readable stream")
            handle.seek(0)
            page_bytes = handle.read()
        gate = QualityService.evaluate_image(
            Path(final_path).name,
            page_mm=(layout.page_width_mm, layout.page_height_mm),
            target_dpi=target_dpi,
            image_bytes=page_bytes,
        )

        with Image.open(final_path) as final_image:
            final_size = final_image.size

        reservation.keep()
        return {
            "source": str(source),
            "output": final_path,
            "page_px": {"width": target_w, "height": target_h},
            "output_px": {"width": final_size[0], "height": final_size[1]},
            "upscaled": upscale_used,
            "cmyk": bool(cmyk),
            "gate": gate["gate"],
            "score": gate["score"],
            "passed": gate["passed"],
            "metrics": gate["metrics"],
            "notes": gate["notes"],
        }

    # ----------------------------------------------------------------- upscale
    def upscale(self, source: Path, target_w: int, target_h: int) -> tuple:
        """Real-ESRGAN when available (best for illustration), else Lanczos."""
        with Image.open(source) as probe:
            width, height = probe.size
        scale = max(target_w / width, target_h / height)

        if self.ai_upscaler:
            output = source.with_name(f"{source.stem}.superres.png")
            try:
                from app.services.super_resolution_service import SuperResolutionService

                service = SuperResolutionService(
                    model=os.getenv("IMAGE_SUPERRES_MODEL", "anime"),
                    tile=int(os.getenv("IMAGE_SUPERRES_TILE", "512")),
                    overlap=int(os.getenv("IMAGE_SUPERRES_OVERLAP", "64")),
                )
                try:
                    info = service.upscale(source, target_w, target_h, output)
                finally:
                    service.unload()
                return output, f"spandrel:{info.get('model')}"
            except Exception:
                pass  # keep the measured gate authoritative; fall through to other backends

        if self.upscaler and Path(self.upscaler).exists():
            output = source.with_name(f"{source.stem}.x4.png")
            try:
                subprocess.run(
                    [self.upscaler, "-i", str(source), "-o", str(output), "-s", "4", "-n", "realesrgan-x4plus-anime"],
                    check=True, capture_output=True, timeout=900,
                )
                return output, "realesrgan-x4plus-anime"
            except Exception:
                pass  # fall through to Lanczos

        with Image.open(source) as probe:
            image = ImageOps.exif_transpose(probe).convert("RGB")
        new_size = (int(round(width * max(1.0, scale))), int(round(height * max(1.0, scale))))
        output = source.with_name(f"{source.stem}.upscaled.png")
        image.resize(new_size, Image.Resampling.LANCZOS).save(output)
        return output, f"lanczos_x{max(1.0, scale):.2f}"

    def status(self) -> Dict[str, Any]:
        return {
            "ai_upscaler": self.ai_upscaler,
            "ai_backend": "spandrel Real-ESRGAN x4 (tiled)",
            "realesrgan_bin": self.upscaler or None,
            "realesrgan_found": bool(self.upscaler and Path(self.upscaler).exists()),
            "fallback_upscaler": "lanczos + unsharp mask",
            "hint": "Install requirements-optional.txt for the spandrel upscaler, or set REALESRGAN_BIN.",
        }
