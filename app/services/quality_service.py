"""Quality gate for illustration candidates."""
from __future__ import annotations

import hashlib
import io
import math
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Union

import numpy as np
from PIL import Image

MM_PER_INCH = 25.4
_SAFE_IMAGE_FILENAME = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,180}\.(?:png|jpe?g|webp|bmp|tiff?)$",
    re.IGNORECASE,
)

WEIGHTS = {
    "character_consistency": 0.25,
    "facial_clarity": 0.15,
    "anatomy_quality": 0.18,
    "lighting_quality": 0.12,
    "composition_quality": 0.15,
    "color_harmony": 0.10,
    "print_suitability": 0.05,
}


@dataclass
class QualityScore:
    overall: float
    character_consistency: Optional[float]
    facial_clarity: Optional[float]
    anatomy_quality: Optional[float]
    lighting_quality: Optional[float]
    composition_quality: Optional[float]
    color_harmony: Optional[float]
    print_suitability: Optional[float]

    def to_dict(self) -> Dict:
        return asdict(self)

    @property
    def passed(self) -> bool:
        return self.overall >= 88 and (
            self.character_consistency is None or self.character_consistency >= 85
        )


def _relative_image_parts(image_path: object) -> tuple:
    """Validate a caller-supplied image name.

    Only a bare image filename is accepted: no directory separator, no
    traversal, no absolute path and no platform-specific separator.
    """
    if not isinstance(image_path, str) or not image_path:
        raise ValueError("image path must be a safe filename inside the trusted root")
    if image_path.startswith(("/", "~")) or "\\" in image_path or ":" in image_path:
        raise ValueError("image path must be a safe filename inside the trusted root")
    if "/" in image_path or not _SAFE_IMAGE_FILENAME.fullmatch(image_path):
        raise ValueError("image path must be a safe filename inside the trusted root")
    return (image_path,)


def _locate_inside(root: Path, parts: tuple, requested: str) -> Path:
    """Walk ``root`` by listing it, so no caller text is ever opened as a path."""
    current = root
    for part in parts:
        if not current.is_dir():
            raise FileNotFoundError(requested)
        match = None
        for entry in current.iterdir():
            if entry.name == part:
                match = entry
                break
        if match is None:
            raise FileNotFoundError(requested)
        current = match
    target = current.resolve()
    if not target.is_relative_to(root):
        raise ValueError("image path is outside the trusted root")
    if not target.is_file():
        raise FileNotFoundError(requested)
    return target


class QualityService:
    def evaluate(
        self,
        character_consistency: Optional[float] = 91,
        facial_clarity: Optional[float] = 94,
        anatomy_quality: Optional[float] = 89,
        lighting_quality: Optional[float] = 88,
        composition_quality: Optional[float] = 92,
        color_harmony: Optional[float] = 90,
        print_suitability: Optional[float] = 95,
    ) -> QualityScore:
        values = locals().copy()
        values.pop("self")
        available = {
            field: value for field, value in values.items()
            if value is not None and field in WEIGHTS
        }
        weight_sum = sum(WEIGHTS[field] for field in available)
        overall = (
            sum(available[field] * WEIGHTS[field] for field in available) / weight_sum
            if weight_sum else 0.0
        )
        return QualityScore(overall=round(overall, 2), **values)


    # ------------------------------------------------------------------
    # Objective checks on a real illustration file
    # ------------------------------------------------------------------
    @staticmethod
    def analyze_image(image_path: str, page_mm: tuple = (152.4, 228.6)) -> Dict[str, Any]:
        """Measure sharpness, contrast, exposure and resolution of a rendered illustration."""
        with Image.open(image_path) as handle:
            return QualityService._measure(handle.convert("RGB"), page_mm)

    @staticmethod
    def analyze_image_bytes(data: bytes, page_mm: tuple = (152.4, 228.6)) -> Dict[str, Any]:
        """Measure an illustration supplied as bytes, without touching the filesystem."""
        with Image.open(io.BytesIO(data)) as handle:
            return QualityService._measure(handle.convert("RGB"), page_mm)

    @staticmethod
    def _measure(image: Image.Image, page_mm: tuple = (152.4, 228.6)) -> Dict[str, Any]:
        width, height = image.size
        arr = np.asarray(image, dtype=np.float32)
        gray = arr.mean(axis=2)

        # Laplacian variance: the standard blur/sharpness proxy
        lap = (
            -4 * gray[1:-1, 1:-1]
            + gray[:-2, 1:-1]
            + gray[2:, 1:-1]
            + gray[1:-1, :-2]
            + gray[1:-1, 2:]
        )
        sharpness = float(lap.var())
        contrast = float(gray.std())
        brightness = float(gray.mean())
        highlight_clip = float((gray > 250).mean() * 100)
        shadow_clip = float((gray < 5).mean() * 100)
        saturation = float(((arr.max(axis=2) - arr.min(axis=2)) / (arr.max(axis=2) + 1e-6)).mean())
        blank_ratio = float((np.abs(lap) < 1.0).mean() * 100)

        effective_dpi = min(width / (page_mm[0] / MM_PER_INCH), height / (page_mm[1] / MM_PER_INCH))

        return {
            "width_px": width,
            "height_px": height,
            "effective_dpi": round(effective_dpi, 1),
            "sharpness": round(sharpness, 2),
            "contrast": round(contrast, 2),
            "brightness": round(brightness, 2),
            "highlight_clip_pct": round(highlight_clip, 2),
            "shadow_clip_pct": round(shadow_clip, 2),
            "saturation": round(saturation, 4),
            "flat_area_pct": round(blank_ratio, 2),
        }

    @staticmethod
    def _hashes(image_path: str) -> Dict[str, str]:
        with Image.open(image_path) as handle:
            return QualityService._hash_image(handle.convert("RGB"))

    @staticmethod
    def _hash_image(image: Image.Image) -> Dict[str, str]:
        gray = image.convert("L").resize((32, 32), Image.Resampling.LANCZOS)
        arr = np.asarray(gray, dtype=np.uint8)
        threshold = float(arr.mean())
        bits = "".join("1" if pixel > threshold else "0" for pixel in arr.flatten())
        return {"content_hash": hashlib.sha256(arr.tobytes()).hexdigest(), "perceptual_hash": bits}

    @staticmethod
    def compare_to_reference(image_path: str, reference_path: str) -> Dict[str, Any]:
        """Real, model-free visual similarity between a scene and the reference sheet.

        Colour-histogram correlation measures palette/style continuity; the perceptual
        hash and edge-density term penalise a completely different drawing language.
        """
        with Image.open(image_path) as handle:
            image = handle.convert("RGB").resize((128, 128), Image.Resampling.LANCZOS)
        with Image.open(reference_path) as handle:
            reference = handle.convert("RGB").resize((128, 128), Image.Resampling.LANCZOS)

        def hsv_hist(candidate: Image.Image) -> np.ndarray:
            hist = candidate.convert("HSV").histogram()
            values = np.asarray(hist, dtype=np.float32)
            return values / max(1.0, values.sum())

        hist_image = hsv_hist(image)
        hist_ref = hsv_hist(reference)
        if hist_image.std() == 0 or hist_ref.std() == 0:
            hist_corr = 0.0
        else:
            hist_corr = float(np.corrcoef(hist_image, hist_ref)[0, 1])
        hist_corr = max(0.0, min(1.0, hist_corr))

        def dhash(candidate: Image.Image) -> str:
            gray = candidate.convert("L").resize((17, 16), Image.Resampling.LANCZOS)
            arr = np.asarray(gray, dtype=np.int16)
            return "".join(
                "1" if arr[y, x] > arr[y, x + 1] else "0"
                for y in range(arr.shape[0])
                for x in range(arr.shape[1] - 1)
            )

        hash_image, hash_ref = dhash(image), dhash(reference)
        hamming = sum(a != b for a, b in zip(hash_image, hash_ref))
        hash_similarity = 1.0 - hamming / max(1, len(hash_image))

        def edge_density(candidate: Image.Image) -> float:
            gray = np.asarray(candidate.convert("L"), dtype=np.float32)
            lap = (
                -4 * gray[1:-1, 1:-1]
                + gray[:-2, 1:-1]
                + gray[2:, 1:-1]
                + gray[1:-1, :-2]
                + gray[1:-1, 2:]
            )
            return float(np.abs(lap).mean())

        edge_image, edge_ref = edge_density(image), edge_density(reference)
        edge_similarity = 1.0 - abs(edge_image - edge_ref) / max(1.0, edge_image + edge_ref)

        similarity = max(0.0, min(1.0, 0.55 * hist_corr + 0.30 * hash_similarity + 0.15 * edge_similarity))
        return {
            "similarity": round(similarity, 4),
            "histogram_correlation": round(hist_corr, 4),
            "perceptual_hash_similarity": round(hash_similarity, 4),
            "edge_similarity": round(edge_similarity, 4),
        }

    @staticmethod
    def evaluate_image(
        image_path: str,
        page_mm: tuple = (152.4, 228.6),
        target_dpi: int = 300,
        allow_estimated: bool = True,
        reference_image_path: Optional[str] = None,
        expected_aspect: Optional[float] = None,
        seen_hashes: Optional[Union[Dict[str, str], Set[str]]] = None,
        reference_required: bool = False,
        min_reference_similarity: float = 0.55,
        vision_similarity: Optional[Callable[[str, str], float]] = None,
        allowed_root: Optional[str] = None,
        image_bytes: Optional[bytes] = None,
    ) -> Dict[str, Any]:
        """Measure a real illustration and return an explicit pass/fail gate.

        When an API supplies a storage root, the canonical image path is checked
        against that root here as well as at the HTTP boundary. This keeps the
        file-opening service safe even if a future caller forgets route validation.
        """
        payload: Optional[bytes] = None
        if image_bytes is not None:
            # A caller that already holds the bytes — every HTTP route does, after
            # its own path authorization — passes them instead of a path, so this
            # method never opens anything on behalf of the request.
            if not isinstance(image_bytes, (bytes, bytearray)) or not image_bytes:
                raise ValueError("image bytes are empty")
            payload = bytes(image_bytes)
            if not isinstance(image_path, str) or not image_path:
                raise ValueError("image path must be a safe filename inside the trusted root")
        else:
            if not allowed_root:
                raise ValueError("a trusted root is required for image inspection")
            parts = _relative_image_parts(image_path)
            try:
                resolved_root = Path(allowed_root).resolve(strict=True)
                if not resolved_root.is_dir():
                    raise FileNotFoundError(str(resolved_root))
            except (OSError, RuntimeError) as exc:
                raise FileNotFoundError(image_path) from exc
            image_path = str(_locate_inside(resolved_root, parts, image_path))

        if payload is None:
            metrics = QualityService.analyze_image(image_path, page_mm)
            hashes = QualityService._hashes(image_path)
            metrics.update(hashes)
            metrics["image_sha256"] = hashlib.sha256(Path(image_path).read_bytes()).hexdigest()
        else:
            metrics = QualityService.analyze_image_bytes(payload, page_mm)
            with Image.open(io.BytesIO(payload)) as handle:
                hashes = QualityService._hash_image(handle.convert("RGB"))
            metrics.update(hashes)
            metrics["image_sha256"] = hashlib.sha256(payload).hexdigest()

        expected = expected_aspect or (page_mm[0] / max(1e-6, page_mm[1]))
        actual_aspect = metrics["width_px"] / max(1, metrics["height_px"])
        aspect_delta = abs(actual_aspect - expected) / max(1e-6, expected)
        metrics.update({
            "aspect_ratio": round(actual_aspect, 4),
            "expected_aspect": round(expected, 4),
            "aspect_delta_pct": round(aspect_delta * 100, 2),
        })

        duplicate_of = None
        duplicate = False
        if seen_hashes is not None:
            existing = seen_hashes.keys() if isinstance(seen_hashes, dict) else seen_hashes
            duplicate = hashes["content_hash"] in existing
            if duplicate and isinstance(seen_hashes, dict):
                duplicate_of = seen_hashes.get(hashes["content_hash"])
        metrics["duplicate"] = duplicate
        metrics["duplicate_of"] = duplicate_of

        reference = None
        if reference_image_path and Path(reference_image_path).exists():
            reference = QualityService.compare_to_reference(image_path, reference_image_path)
            if vision_similarity is not None:
                try:
                    judged = float(vision_similarity(image_path, reference_image_path))
                    reference["vision_similarity"] = round(max(0.0, min(1.0, judged)), 4)
                    reference["similarity"] = round(max(reference["similarity"], judged), 4)
                    reference["vision_used"] = True
                except Exception:
                    reference["vision_used"] = False
            metrics["reference"] = reference

        sharpness_score = min(100.0, 100.0 * math.log10(1 + metrics["sharpness"]) / math.log10(1 + 800))
        exposure_penalty = abs(metrics["brightness"] - 128) / 128 * 40
        clipping_penalty = (metrics["highlight_clip_pct"] + metrics["shadow_clip_pct"]) * 2
        lighting_score = max(0.0, 100 - exposure_penalty - clipping_penalty)
        saturation = metrics["saturation"]
        colour_score = max(0.0, 100 - abs(saturation - 0.30) * 250)
        resolution_score = min(100.0, metrics["effective_dpi"] / target_dpi * 100)
        # Storybook art legitimately has large flat areas (sky, snow, paper).
        composition_score = max(0.0, 100 - max(0.0, metrics["flat_area_pct"] - 70) * 2.0)
        print_score = 0.6 * resolution_score + 0.4 * sharpness_score
        reference_score = (
            reference["similarity"] * 100 if reference is not None else None
        )

        score = QualityService().evaluate(
            character_consistency=reference_score,
            facial_clarity=round(sharpness_score, 2),
            anatomy_quality=None,
            lighting_quality=round(lighting_score, 2),
            composition_quality=round(composition_score, 2),
            color_harmony=round(colour_score, 2),
            print_suitability=round(print_score, 2),
        )

        reference_ok = True
        if reference is not None:
            reference_ok = reference["similarity"] >= min_reference_similarity
        elif reference_required:
            reference_ok = False

        gate = {
            "resolution_ok": metrics["effective_dpi"] >= target_dpi * 0.97,
            "aspect_ok": aspect_delta <= 0.02,
            "sharpness_ok": sharpness_score >= 60,
            "contrast_ok": metrics["contrast"] >= 15.0,
            "brightness_ok": 35.0 <= metrics["brightness"] <= 225.0,
            "exposure_ok": metrics["highlight_clip_pct"] <= 2 and metrics["shadow_clip_pct"] <= 5,
            "print_score_ok": print_score >= 85,
            "reference_ok": reference_ok,
            "duplicate_ok": not duplicate,
        }

        estimated_fields = []
        if allow_estimated:
            if reference_score is None:
                estimated_fields.append("character_consistency")
            estimated_fields.append("anatomy_quality")

        return {
            "file": str(image_path),
            "metrics": metrics,
            "score": score.to_dict(),
            "gate": gate,
            "passed": all(gate.values()),
            "estimated_fields": estimated_fields,
            "notes": QualityService.notes_for(
                metrics,
                print_score,
                reference,
                duplicate,
                reference_required,
                min_reference_similarity,
            ),
        }

    @staticmethod
    def notes_for(
        metrics: Dict[str, Any],
        print_score: float,
        reference: Optional[Dict[str, Any]] = None,
        duplicate: bool = False,
        reference_required: bool = False,
        min_reference_similarity: float = 0.55,
    ) -> List[str]:
        notes: List[str] = []
        if metrics["effective_dpi"] < 300:
            notes.append(f"resolution is {metrics['effective_dpi']} dpi; 300 dpi is required for offset print")
        if metrics.get("aspect_delta_pct", 0) > 2:
            notes.append(
                f"aspect ratio is {metrics.get('aspect_ratio')} vs expected {metrics.get('expected_aspect')}"
            )
        if metrics["sharpness"] < 60:
            notes.append("image looks soft — check that the source was not upscaled")
        if metrics["contrast"] < 15:
            notes.append("contrast is too low for print; the illustration may look washed out")
        if not (35 <= metrics["brightness"] <= 225):
            notes.append("brightness is outside the printable exposure range")
        if metrics["highlight_clip_pct"] > 2:
            notes.append("highlights are clipping; detail will vanish on coated stock")
        if metrics["shadow_clip_pct"] > 5:
            notes.append("shadows are crushed; printer may lose separation")
        if metrics["flat_area_pct"] > 90:
            notes.append("almost the whole frame is flat — this does not look like finished artwork")
        if duplicate:
            notes.append("this image duplicates an earlier page")
        if reference is None and reference_required:
            notes.append("reference sheet was required but not supplied")
        elif reference is not None and reference["similarity"] < min_reference_similarity:
            notes.append(
                f"visual similarity to the reference sheet is {reference['similarity']:.2f}; "
                "the character/style drifted"
            )
        if not notes and print_score >= 90:
            notes.append("passes the print gate")
        return notes
