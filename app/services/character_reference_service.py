"""Professional character reference packs.

The pack is the production identity anchor: four close-up, four waist-up and
four full-body variants per character, generated from an author-provided or first passing close-up with IP-Adapter,
measured by the print gate, then composited into a clean reference sheet. The
sheet feeds scene generation; the individual views feed LoRA training only after
an explicit human review (the trainer requires at least ten images). Automated
quality checks never substitute for that review.
"""
from __future__ import annotations

import json
import shutil
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from PIL import Image, ImageDraw, ImageOps

from app.config import strict_production_enabled
from app.services.reference_manifest_utils import reference_asset_fingerprint
from app.services.image_engine_service import ImageEngineService
from app.services.image_prompt_compiler import ImagePromptCompiler
from app.services.quality_service import QualityService

ROOT = Path(__file__).resolve().parents[2]
TRAINING_ROOT = ROOT / "training" / "characters"

VIEW_VARIANTS = {
    "close": [
        ("neutral", "friendly neutral expression, looking at camera"),
        ("smile", "gentle smile, bright eyes"),
        ("three_quarter", "three-quarter face, soft shadow, calm expression"),
        ("profile", "profile view, side of the face, same features"),
    ],
    "medium": [
        ("neutral", "standing calm, hands relaxed"),
        ("lantern", "holding the small brass lantern with both hands"),
        ("walking", "walking forward, gentle motion"),
        ("sitting", "seated on a mossy log, hands on knees"),
    ],
    "full": [
        ("neutral", "standing straight, arms at sides"),
        ("three_quarter", "three-quarter body turn, looking back"),
        ("walking", "walking forward, gentle motion"),
        ("sitting", "seated on a mossy log, full body visible"),
    ],
}

VIEW_SIZES = {"close": (2048, 2048), "medium": (2048, 2048), "full": (1536, 2048)}
VIEW_SIMILARITY = {"close": 0.40, "medium": 0.30, "full": 0.25}
# A close-up anchor is useful for the face, but it pulls medium/full views back
# into portrait framing. Weaken it as the camera pulls back.
VIEW_ADAPTER_SCALE = {"close": 0.75, "medium": 0.70, "full": 0.60}


def _slug(text: str) -> str:
    keep = [char.lower() if char.isalnum() else "_" for char in str(text)]
    return "".join(keep).strip("_")[:60] or "character"


def _page_mm(width: int, height: int, dpi: int = 300) -> tuple:
    return (width / dpi * 25.4, height / dpi * 25.4)


class CharacterReferenceService:
    def __init__(
        self,
        engine: Optional[ImageEngineService] = None,
        compiler: Optional[ImagePromptCompiler] = None,
        strict: Optional[bool] = None,
    ) -> None:
        self.engine = engine or ImageEngineService()
        self.compiler = compiler or ImagePromptCompiler()
        self.strict = strict_production_enabled() if strict is None else strict

    @staticmethod
    def characters_from_book(book: Dict[str, Any]) -> List[Dict[str, Any]]:
        characters = book.get("characters") or book.get("idea", {}).get("characters") or []
        if not characters:
            raise ValueError("book has no characters; add a characters list before references")
        return [dict(character) for character in characters]

    def generate(
        self,
        book: Dict[str, Any],
        output_dir: str,
        approve: bool = False,
        copy_to_training: bool = True,
        max_retries: int = 2,
        seed_base: int = 7000,
        engine_name: str = "sdxl",
    ) -> Dict[str, Any]:
        characters = self.characters_from_book(book)
        # The identity pack is IP-Adapter driven; ControlNet adds little here and
        # pushes SDXL past 16 GB during multi-view generation.
        self.engine.controlnet = ""
        self.engine.max_side = min(1024, int(getattr(self.engine, "max_side", 1024)))
        self.engine.offload = "sequential"
        style_bible = (
            book.get("brief", {}).get("style_bible")
            or book.get("style_bible")
            or {}
        )
        output = Path(output_dir)
        output.mkdir(parents=True, exist_ok=True)

        if not self.engine.available:
            message = (
                "STRICT_PRODUCTION requires a live image provider; character references "
                "cannot be approved from placeholders"
            )
            if self.strict:
                raise RuntimeError(message)
            return {
                "schema": "taleforge.character_references.v1",
                "book": book.get("title"),
                "approved": False,
                "reason": message,
                "approval": {
                    "status": "blocked_quality_gate",
                    "requested": bool(approve),
                    "approved_by": None,
                    "approved_at": None,
                    "method": None,
                    "asset_fingerprint": None,
                },
                "characters": [],
                "sheet": None,
                "training_dir": str(TRAINING_ROOT),
                "training_copy_requested": bool(copy_to_training),
            }

        seen: Dict[str, str] = {}
        manifest_characters: List[Dict[str, Any]] = []
        for character_index, character in enumerate(characters):
            name = str(character.get("name") or f"Character {character_index + 1}")
            slug = _slug(name)
            char_dir = output / slug
            char_dir.mkdir(parents=True, exist_ok=True)
            images: Dict[str, List[Dict[str, Any]]] = {"close": [], "medium": [], "full": []}
            supplied = [
                character.get("reference_image"),
                *(character.get("reference_images") or []),
            ]
            close_anchor = next(
                (str(path) for path in supplied if path and Path(str(path)).is_file()),
                None,
            )
            medium_anchor: Optional[str] = None
            full_anchor: Optional[str] = None

            for view in ("close", "medium", "full"):
                width, height = VIEW_SIZES[view]
                for variant_index, (variant, directive) in enumerate(
                    VIEW_VARIANTS[view], start=1
                ):
                    seed = seed_base + character_index * 100 + {
                        "close": 0, "medium": 20, "full": 40,
                    }[view] + variant_index
                    if view == "close":
                        # Seed the first generated view from the author's image
                        # when one was supplied; otherwise the first generated
                        # close-up becomes the identity anchor for later views.
                        reference = close_anchor
                    elif view == "medium":
                        reference = medium_anchor or close_anchor
                    else:
                        reference = full_anchor or medium_anchor or close_anchor
                    prompt = self.compiler.compile_character_view(
                        character,
                        style_bible,
                        view=view,
                        variant=directive,
                        engine=engine_name,
                        width_px=width,
                        height_px=height,
                        seed=seed,
                        trigger_words=self.engine.trigger_words,
                        reference_image_path=reference,
                    )
                    path = char_dir / f"{view}_{variant_index:02d}.png"
                    try:
                        result = self.engine.generate_with_quality(
                            prompt.to_dict(),
                            str(path),
                            seed=seed,
                            reference_image_path=reference,
                            page_mm=_page_mm(width, height),
                            target_dpi=300,
                            expected_aspect=width / height,
                            seen_hashes=seen,
                            max_retries=max_retries,
                            min_reference_similarity=VIEW_SIMILARITY[view],
                            ip_adapter_scale=VIEW_ADAPTER_SCALE[view],
                        )
                        images[view].append(
                            {
                                "path": str(path),
                                "variant": variant,
                                "prompt": prompt.to_dict(),
                                "quality": result["quality"],
                                "attempts": result["attempts"],
                                "passed": True,
                            }
                        )
                        if view == "close" and close_anchor is None:
                            close_anchor = str(path)
                        elif view == "medium" and medium_anchor is None:
                            medium_anchor = str(path)
                        elif view == "full" and full_anchor is None:
                            full_anchor = str(path)
                    except Exception as exc:  # noqa: BLE001 - recorded in the manifest
                        traceback.print_exc()
                        images[view].append(
                            {
                                "path": str(path),
                                "variant": variant,
                                "prompt": prompt.to_dict(),
                                "passed": False,
                                "error": f"{type(exc).__name__}: {exc}",
                                "attempts": getattr(exc, "attempts", []),
                            }
                        )
                        # Keep trying the remaining close variants: one soft
                        # first frame must not abort the whole identity pack.

            passing = {
                view: sum(1 for entry in entries if entry.get("passed"))
                for view, entries in images.items()
            }
            char_ok = (
                all(count >= 3 for count in passing.values())
                and sum(passing.values()) >= 10
            )
            manifest_characters.append(
                {
                    "name": name,
                    "slug": slug,
                    "consistency_token": character.get("consistency_token"),
                    "visual_summary": character.get("visual_summary"),
                    "images": images,
                    "passing": passing,
                    "passed": char_ok,
                }
            )

        sheet = self._compose_sheet(manifest_characters, output)
        quality_ready = bool(
            manifest_characters
            and all(character["passed"] for character in manifest_characters)
            and sheet["quality"]["passed"]
            and Path(str(sheet.get("path") or "")).is_file()
        )
        manifest = {
            "schema": "taleforge.character_references.v1",
            "book": book.get("title"),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "engine": self.engine.status(),
            "approved": False,
            "approval": {
                "status": "pending_human_review" if quality_ready else "blocked_quality_gate",
                "requested": bool(approve),
                "approved_by": None,
                "approved_at": None,
                "method": None,
                "asset_fingerprint": None,
                "checks": {
                    "all_characters": all(
                        character["passed"] for character in manifest_characters
                    ),
                    "close_medium_full": all(
                        bool(character["images"]["close"])
                        and bool(character["images"]["medium"])
                        and bool(character["images"]["full"])
                        for character in manifest_characters
                    ),
                    "sheet": bool(sheet["quality"]["passed"]),
                },
            },
            "characters": manifest_characters,
            "sheet": sheet,
            "training_dir": str(TRAINING_ROOT),
            "training_copy_requested": bool(copy_to_training),
        }
        (output / "reference_manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return manifest

    @staticmethod
    def approve_manifest(
        manifest_path: str,
        approved_by: str,
        confirm_visual_review: bool = False,
        copy_to_training: bool = False,
    ) -> Dict[str, Any]:
        """Record an explicit human review of the exact current reference assets."""
        reviewer = str(approved_by or "").strip()
        if not reviewer:
            raise ValueError("reviewer identity is required")
        if not confirm_visual_review:
            raise ValueError(
                "explicit visual review confirmation is required before approval"
            )
        path = Path(manifest_path)
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"cannot read reference manifest: {path}") from exc

        characters = manifest.get("characters") or []
        complete = bool(characters)
        for character in characters:
            images = character.get("images") or {}
            if not character.get("passed"):
                complete = False
                break
            for view in ("close", "medium", "full"):
                entries = images.get(view) or []
                if not entries or not any(
                    entry.get("passed")
                    and Path(str(entry.get("path") or "")).is_file()
                    for entry in entries
                ):
                    complete = False
                    break
            if not complete:
                break
        sheet = manifest.get("sheet") or {}
        sheet_path = Path(str(sheet.get("path") or ""))
        sheet_ok = bool(
            (sheet.get("quality") or {}).get("passed") and sheet_path.is_file()
        )
        if not complete or not sheet_ok:
            raise ValueError(
                "reference pack must pass every character view and the reference-sheet quality gate"
            )

        fingerprint = reference_asset_fingerprint(manifest)
        approval = dict(manifest.get("approval") or {})
        approval.update(
            {
                "status": "approved",
                "approved_by": reviewer,
                "approved_at": datetime.now(timezone.utc).isoformat(),
                "method": "human_review",
                "asset_fingerprint": fingerprint,
                "visual_review_confirmed": True,
            }
        )
        manifest["approval"] = approval
        manifest["approved"] = True

        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        temporary.replace(path)
        if copy_to_training:
            CharacterReferenceService._copy_to_training(manifest.get("characters") or [])
            manifest["approval"]["training_copy_completed"] = True
            path.write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        return manifest

    @staticmethod
    def _first_passing(entries: List[Dict[str, Any]]) -> Optional[str]:
        for entry in entries:
            if entry.get("passed") and Path(str(entry.get("path", ""))).exists():
                return str(entry["path"])
        for entry in entries:
            if Path(str(entry.get("path", ""))).exists():
                return str(entry["path"])
        return None

    def _compose_sheet(
        self, characters: List[Dict[str, Any]], output: Path
    ) -> Dict[str, Any]:
        cell_w, cell_h = 640, 800
        rows = max(1, len(characters))
        sheet = Image.new("RGB", (cell_w * 3, cell_h * rows), "white")
        labeled = sheet.copy()
        draw = ImageDraw.Draw(labeled)
        for row, character in enumerate(characters):
            for column, view in enumerate(("close", "medium", "full")):
                source = self._first_passing(character["images"][view])
                if not source:
                    continue
                with Image.open(source) as handle:
                    fitted = ImageOps.fit(
                        handle.convert("RGB"),
                        (cell_w, cell_h),
                        Image.Resampling.LANCZOS,
                    )
                box = (column * cell_w, row * cell_h)
                sheet.paste(fitted, box)
                labeled.paste(fitted, box)
                draw.rectangle(
                    [
                        column * cell_w,
                        (row + 1) * cell_h - 36,
                        (column + 1) * cell_w,
                        (row + 1) * cell_h,
                    ],
                    fill=(0, 0, 0),
                )
                draw.text(
                    (column * cell_w + 12, (row + 1) * cell_h - 28),
                    f"{character['name']} - {view}",
                    fill=(255, 255, 255),
                )

        sheet_path = output / "reference_sheet.png"
        labeled_path = output / "reference_sheet_labeled.png"
        sheet.save(sheet_path, dpi=(300, 300))
        labeled.save(labeled_path, dpi=(300, 300))
        quality = QualityService.evaluate_image(
            str(sheet_path),
            page_mm=_page_mm(sheet.width, sheet.height),
            target_dpi=300,
            expected_aspect=sheet.width / max(1, sheet.height),
            reference_required=False,
            min_reference_similarity=0.0,
        )
        return {
            "path": str(sheet_path),
            "labeled_path": str(labeled_path),
            "width": sheet.width,
            "height": sheet.height,
            "quality": quality,
        }

    @staticmethod
    def _copy_to_training(characters: List[Dict[str, Any]]) -> None:
        for character in characters:
            target = TRAINING_ROOT / character["slug"]
            target.mkdir(parents=True, exist_ok=True)
            for view in ("close", "medium", "full"):
                for entry in character["images"][view]:
                    source = Path(str(entry.get("path", "")))
                    if entry.get("passed") and source.exists():
                        shutil.copy2(source, target / source.name)
            (target / "reference.json").write_text(
                json.dumps(character, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
