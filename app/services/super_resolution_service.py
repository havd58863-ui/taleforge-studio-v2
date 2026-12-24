"""AI super-resolution for print artwork.

Real-ESRGAN is loaded through ``spandrel`` instead of the ``realesrgan``
package, because the latter still imports ``basicsr`` and breaks on modern
torchvision releases. The model runs in overlapping tiles so a 16 GB T4 can
upscale a 1024 px generation to 2048 px without a CUDA OOM.

The SDXL pipeline must be unloaded before this service runs; ``ImageEngineService``
does that in ``generate()`` before handing the native image to this module.
"""
from __future__ import annotations

import gc
import os
import time
from pathlib import Path
from typing import Any, Dict, Optional

import numpy as np
import requests
from PIL import Image

MODEL_ALIASES = {
    "realesrgan-x4plus-anime": "anime",
    "realesrgan_x4plus_anime_6b": "anime",
    "realesrgan_x4plus_anime": "anime",
    "realesrgan-x4plus": "general",
    "realesrgan_x4plus": "general",
}

MODEL_REGISTRY = {
    "anime": (
        "RealESRGAN_x4plus_anime_6B.pth",
        "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.2.4/RealESRGAN_x4plus_anime_6B.pth",
    ),
    "general": (
        "RealESRGAN_x4plus.pth",
        "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.1.0/RealESRGAN_x4plus.pth",
    ),
}


class SuperResolutionError(RuntimeError):
    """Raised when the AI upscaler cannot be loaded or executed."""


def _default_cache_dir() -> Path:
    configured = (
        os.getenv("TALEFORGE_SUPERRES_CACHE", "").strip()
        or os.getenv("REALESRGAN_MODEL_DIR", "").strip()
    )
    if configured:
        return Path(configured)
    if Path("/kaggle/temp").is_dir():
        return Path("/kaggle/temp/taleforge_superres")
    return Path.home() / ".cache" / "taleforge" / "superres"


class SuperResolutionService:
    """Tiled Real-ESRGAN x4 upscaler backed by spandrel."""

    def __init__(
        self,
        model: Optional[str] = None,
        cache_dir: Optional[str] = None,
        tile: Optional[int] = None,
        overlap: Optional[int] = None,
        device: Optional[str] = None,
        half: Optional[bool] = None,
    ) -> None:
        self.model_name = (
            model
            or os.getenv("IMAGE_SUPERRES_MODEL", "anime").strip()
            or "anime"
        )
        self.cache_dir = Path(cache_dir) if cache_dir else _default_cache_dir()
        self.tile = max(64, int(tile or os.getenv("IMAGE_SUPERRES_TILE", "512")))
        self.overlap = max(8, int(overlap or os.getenv("IMAGE_SUPERRES_OVERLAP", "64")))
        self.overlap = min(self.overlap, self.tile // 2)
        self.device_name = (device or os.getenv("IMAGE_SUPERRES_DEVICE", "auto")).strip().lower()
        self.half = (
            half
            if half is not None
            else os.getenv("IMAGE_SUPERRES_HALF", "1").strip().lower() in ("1", "true", "yes")
        )
        self._descriptor: Any = None
        self._torch: Any = None
        self._dtype: Any = None
        self._device: str = "cpu"

    @property
    def model_path(self) -> Path:
        configured = Path(self.model_name).expanduser()
        if configured.is_file():
            return configured
        key = self.model_name.lower()
        key = MODEL_ALIASES.get(key, key)
        if key.endswith(".pth"):
            key = key[:-4]
        if key not in MODEL_REGISTRY:
            raise SuperResolutionError(
                f"unknown super-resolution model '{self.model_name}'; use 'anime', 'general', or a .pth path"
            )
        filename, url = MODEL_REGISTRY[key]
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        target = self.cache_dir / filename
        if target.is_file() and target.stat().st_size > 1_000_000:
            return target
        partial = target.with_suffix(target.suffix + ".part")
        try:
            with requests.get(url, stream=True, timeout=180) as response:
                response.raise_for_status()
                with partial.open("wb") as handle:
                    for chunk in response.iter_content(1024 * 256):
                        if chunk:
                            handle.write(chunk)
            if partial.stat().st_size <= 1_000_000:
                raise SuperResolutionError(f"downloaded super-resolution model is too small: {target.name}")
            partial.replace(target)
        except Exception as exc:  # noqa: BLE001 - actionable production error
            partial.unlink(missing_ok=True)
            raise SuperResolutionError(
                f"could not download {filename}; set IMAGE_SUPERRES_MODEL to a local .pth path"
            ) from exc
        return target

    def _load(self) -> None:
        if self._descriptor is not None:
            return
        try:
            import torch
            from spandrel import ModelLoader
        except Exception as exc:  # noqa: BLE001 - actionable production error
            raise SuperResolutionError(
                "AI super-resolution needs torch and spandrel; install requirements-optional.txt"
            ) from exc

        descriptor = ModelLoader().load_from_file(str(self.model_path))
        if self.device_name == "auto":
            device = "cuda" if torch.cuda.is_available() else "cpu"
        else:
            device = self.device_name
        if device.startswith("cuda") and not torch.cuda.is_available():
            raise SuperResolutionError("IMAGE_SUPERRES_DEVICE=cuda but CUDA is not available")
        dtype = torch.float16 if device == "cuda" and self.half and descriptor.supports_half else torch.float32
        descriptor.model.to(device=device, dtype=dtype)
        descriptor.model.eval()
        self._descriptor = descriptor
        self._torch = torch
        self._dtype = dtype
        self._device = device

    def _starts(self, length: int, tile: int, overlap: int) -> list[int]:
        if length <= tile:
            return [0]
        step = max(1, tile - overlap)
        starts = list(range(0, max(1, length - tile + 1), step))
        if starts[-1] != length - tile:
            starts.append(length - tile)
        return starts

    def _ramp(self, length: int) -> np.ndarray:
        return np.linspace(0.0, 1.0, max(2, length), dtype=np.float32)

    def _tiled(self, image: Image.Image) -> Image.Image:
        self._load()
        torch = self._torch
        descriptor = self._descriptor
        scale = int(descriptor.scale)
        width, height = image.size
        tile = min(self.tile, max(64, width), max(64, height))
        overlap = min(self.overlap, tile // 2)
        if tile == width and tile == height:
            overlap = 0
        out_w, out_h = width * scale, height * scale
        accum = np.zeros((out_h, out_w, 3), dtype=np.float32)
        weights = np.zeros((out_h, out_w, 1), dtype=np.float32)
        x_starts = self._starts(width, tile, overlap)
        y_starts = self._starts(height, tile, overlap)

        for y0 in y_starts:
            y1 = min(height, y0 + tile)
            for x0 in x_starts:
                x1 = min(width, x0 + tile)
                crop = image.crop((x0, y0, x1, y1)).convert("RGB")
                array = np.asarray(crop, dtype=np.float32) / 255.0
                tensor = torch.from_numpy(array).permute(2, 0, 1).unsqueeze(0)
                tensor = tensor.to(device=self._device, dtype=self._dtype)
                with torch.inference_mode():
                    prediction = descriptor(tensor)
                tile_image = (
                    prediction[0].permute(1, 2, 0).clamp(0, 1).float().cpu().numpy()
                )
                tile_h, tile_w = tile_image.shape[:2]
                ox0, oy0 = x0 * scale, y0 * scale
                ox1, oy1 = ox0 + tile_w, oy0 + tile_h
                mask = np.ones((tile_h, tile_w, 1), dtype=np.float32)
                edge_x = min(overlap * scale, tile_w // 2)
                edge_y = min(overlap * scale, tile_h // 2)
                if edge_x:
                    ramp = self._ramp(edge_x).reshape(1, edge_x, 1)
                    if x0 > 0:
                        mask[:, :edge_x] *= ramp
                    if x1 < width:
                        mask[:, -edge_x:] *= ramp[:, ::-1]
                if edge_y:
                    ramp = self._ramp(edge_y).reshape(edge_y, 1, 1)
                    if y0 > 0:
                        mask[:edge_y, :] *= ramp
                    if y1 < height:
                        mask[-edge_y:, :] *= ramp[::-1]
                accum[oy0:oy1, ox0:ox1] += tile_image * mask
                weights[oy0:oy1, ox0:ox1] += mask

        result = accum / np.maximum(weights, 1e-8)
        return Image.fromarray(np.clip(result * 255.0, 0, 255).round().astype(np.uint8), "RGB")

    def unload(self) -> None:
        """Release the upscaler before the next SDXL attempt reloads."""
        self._descriptor = None
        self._torch = None
        self._dtype = None
        gc.collect()
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.synchronize()
                torch.cuda.empty_cache()
                torch.cuda.ipc_collect()
        except Exception:
            pass

    def upscale(
        self,
        source: str | Path,
        target_w: Optional[int] = None,
        target_h: Optional[int] = None,
        output_path: Optional[str | Path] = None,
    ) -> Dict[str, Any]:
        started = time.time()
        source_path = Path(source)
        if not source_path.is_file():
            raise FileNotFoundError(source_path)
        with Image.open(source_path) as handle:
            image = handle.convert("RGB")
        source_size = image.size
        upscaled = self._tiled(image)
        upscaled_size = upscaled.size
        target_w = int(target_w or source_size[0])
        target_h = int(target_h or source_size[1])
        if upscaled.size != (target_w, target_h):
            upscaled = upscaled.resize((target_w, target_h), Image.Resampling.LANCZOS)
        output = Path(output_path or source_path.with_name(f"{source_path.stem}.superres.png"))
        output.parent.mkdir(parents=True, exist_ok=True)
        upscaled.save(output, format="PNG", dpi=(300, 300))
        return {
            "backend": "spandrel",
            "model": self.model_name,
            "model_path": str(self.model_path),
            "device": self._device,
            "dtype": str(self._dtype).replace("torch.", ""),
            "tile": self.tile,
            "overlap": self.overlap,
            "scale": int(self._descriptor.scale),
            "source_size": list(source_size),
            "upscaled_size": list(upscaled_size),
            "output_size": list(upscaled.size),
            "output": str(output),
            "elapsed_s": round(time.time() - started, 2),
        }
