"""Art pipeline: reference sheet first, then scenes and covers with identity locks."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.config import strict_production_enabled
from app.services.art_direction_service import ArtDirectionService
from app.services.character_card_service import CharacterCardService
from app.services.image_engine_service import ImageEngineService
from app.services.image_prompt_compiler import ImagePromptCompiler
from app.services.page_layout_service import KDP_BLEED_MM, PageLayoutService
from app.services.production_lessons_service import ProductionLessonsService
from app.services.prompt_service import PromptService
from app.services.quality_service import QualityService
from PIL import Image
from app.services.character_consistency_service import CharacterConsistencyService
from app.services.scene_alignment_service import SceneAlignmentService
from app.services.scene_director_service import SceneDirectionService, ShotSpec
from app.services.style_presets import choose_style_preset, style_bible_for
from app.services.visual_style_bible_service import VisualStyleBibleService


class ArtPipelineService:
    """Compiles and (when a provider exists) renders a consistent picture-book set."""

    def __init__(
        self,
        engine: Optional[ImageEngineService] = None,
        compiler: Optional[ImagePromptCompiler] = None,
        strict: Optional[bool] = None,
    ) -> None:
        self.engine = engine or ImageEngineService()
        lessons = ProductionLessonsService().summary()
        self.compiler = compiler or ImagePromptCompiler(lessons=lessons)
        self.prompts = PromptService()
        self.art_direction = ArtDirectionService()
        self.alignment = SceneAlignmentService()
        self.scene_direction = SceneDirectionService()
        self.style_bible_service = VisualStyleBibleService()
        self.consistency = CharacterConsistencyService()
        self.strict = strict_production_enabled() if strict is None else strict

    @staticmethod
    def characters_from_book(book: Dict[str, Any]) -> List[Dict[str, Any]]:
        characters = book.get("characters") or book.get("idea", {}).get("characters") or []
        if not characters:
            raise ValueError(
                "book has no characters; regenerate it with write_book.py or add a characters list"
            )
        return [CharacterCardService.normalise(character) for character in characters]

    @staticmethod
    def _manifest_reference(character: Dict[str, Any]) -> Optional[str]:
        images = character.get("images") or {}
        for view in ("full", "medium", "close"):
            for entry in images.get(view) or []:
                path = str(entry.get("path", "") or "")
                if entry.get("passed") and path and Path(path).exists():
                    return path
        for view in ("full", "medium", "close"):
            for entry in images.get(view) or []:
                path = str(entry.get("path", "") or "")
                if path and Path(path).exists():
                    return path
        return None

    @classmethod
    def _reference_map(cls, manifest: Optional[Dict[str, Any]]) -> Dict[str, str]:
        mapping: Dict[str, str] = {}
        for item in (manifest or {}).get("characters") or []:
            reference = cls._manifest_reference(item)
            if not reference:
                continue
            for key in (item.get("slug"), item.get("name")):
                if key:
                    mapping[str(key).strip().lower()] = reference
        return mapping

    @staticmethod
    def _characters_in_scene(
        page: Dict[str, Any], characters: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        haystack = f"{page.get('text', '')} {page.get('scene', '')}".lower()
        present = []
        for character in characters:
            names = [str(character.get("name", "") or "").strip()]
            names += [str(alias).strip() for alias in character.get("aliases") or []]
            if any(name and re.search(rf"\b{re.escape(name.lower())}\b", haystack) for name in names):
                present.append(character)
        return present or [characters[0]]

    @classmethod
    def _scene_reference(
        cls,
        present: List[Dict[str, Any]],
        references: Dict[str, str],
        fallback: Optional[str],
    ) -> Optional[str]:
        if len(present) == 1:
            character = present[0]
            for key in (character.get("slug"), character.get("name")):
                if key and str(key).strip().lower() in references:
                    return references[str(key).strip().lower()]
            return fallback
        return fallback

    @staticmethod
    def _ip_adapter_scale(page: Dict[str, Any], spread: bool = False) -> float:
        camera = str(page.get("camera", "") or "").lower()
        scene = str(page.get("scene", "") or "").lower()
        if spread or any(word in f"{camera} {scene}" for word in (
            "wide", "establishing", "landscape", "environment", "full shot", "distant"
        )):
            return 0.45
        if any(word in f"{camera} {scene}" for word in (
            "close", "close-up", "portrait", "face", "headshot"
        )):
            return 0.60
        return 0.50

    @staticmethod
    def _scale_for_shot(shot_type: str, cast_count: int = 1) -> float:
        scale = {
            "extreme_wide": 0.45, "wide": 0.45, "medium_full": 0.50,
            "medium": 0.50, "close_up": 0.60,
        }.get(shot_type, 0.50)
        return round(scale, 2)

    @staticmethod
    def _outer_side_for_page(physical_page: int, reading_direction: str = "ltr") -> str:
        """Return the outside edge for a physical page in LTR or RTL books."""
        odd_page = int(physical_page) % 2 == 1
        rtl = str(reading_direction or "ltr").lower() == "rtl"
        return "left" if odd_page == rtl else "right"

    def compile_scene_prompts(
        self,
        book: Dict[str, Any],
        engine_name: str = "sdxl",
        trim_size: str = "US_8_5_X_8_5",
        reference_sheet_path: Optional[str] = None,
        seed_base: int = 1000,
        identity_method: str = "auto",
        reference_manifest: Optional[Dict[str, Any]] = None,
        output_dir: Optional[str] = None,
        repair_plan: Optional[Dict[Any, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        characters = self.characters_from_book(book)
        if output_dir:
            style_bible = self.style_bible_service.write(
                book, Path(output_dir) / "visual_style_bible.json"
            )
        else:
            style_bible = self.style_bible_service.attach(book)
        consistency = self.consistency.build(
            book, reference_manifest, reference_sheet_path, output_dir
        )
        color_script = self.art_direction.build(book)
        reading_direction = str(book.get("reading_direction") or "ltr").lower()
        layout = PageLayoutService.build_interior_layout(
            trim_size=trim_size, side="right", page_type="full_bleed", bleed_mm=KDP_BLEED_MM
        )
        wide_layout = PageLayoutService.build_spread_canvas_layout(
            trim_size=trim_size, bleed_mm=KDP_BLEED_MM
        )
        book_pages = list(book.get("pages", []))
        spread_pages = [page for page in book_pages if page.get("spread") in ("left", "right")]
        story_pages = [page for page in book_pages if page.get("scene")]
        central_object = str(
            book.get("central_object")
            or book.get("idea", {}).get("central_object", "")
            or ""
        )
        publisher = (book.get("brief") or {}).get("publisher_contract") or {}
        plan = self.scene_direction.plan_book(
            story_pages,
            page_count=max(1, len(story_pages)),
            text_positions=publisher.get("text_positions") or None,
            characters=characters,
        )
        plan_by_page = {int(item.get("page", 0)): item for item in plan.get("pages") or []}
        repairs = {
            int(key): value for key, value in (repair_plan or {}).items()
            if str(key).isdigit() and isinstance(value, dict)
        }
        for page_number, repair in repairs.items():
            if page_number in plan_by_page:
                spec = self.scene_direction.apply_repair(
                    ShotSpec(**plan_by_page[page_number]), repair
                )
                plan_by_page[page_number] = spec.to_dict()
        alignment = self.alignment.check_book(story_pages, characters, central_object)
        items: List[Dict[str, Any]] = []
        index = 0
        style_clause = str(style_bible.get("prompt_clause") or "")
        while index < len(book_pages):
            page = book_pages[index]
            page_number = int(page.get("page", index + 1))
            physical_page = int(page.get("physical_page", page_number))
            spread = str(page.get("spread", "") or "")
            if spread == "left" and index + 1 < len(book_pages):
                partner = book_pages[index + 1]
                partner_physical = int(partner.get("physical_page", int(partner.get("page", page_number + 1))))
                combined = {"text": f"{page.get('text', '')} {partner.get('text', '')}",
                            "scene": f"{page.get('scene', '')} {partner.get('scene', '')}"}
                present = self._characters_in_scene(combined, characters)
                base = plan_by_page.get(page_number) or {}
                shot = ShotSpec(**{**base, "page": page_number}) if base else self.scene_direction.plan(
                    {**page, "scene": combined["scene"], "text": combined["text"]},
                    index=index, page_count=max(1, len(story_pages)), spread=True,
                    text_position=str(page.get("text_position", "") or ""), characters=characters,
                )
                if shot.shot_type not in ("wide", "extreme_wide"):
                    shot = self.scene_direction.apply_repair(
                        shot, {"shot_type": "wide", "reason": "spread keeps the environment readable"}
                    )
                scene_reference = self.consistency.resolve_page(
                    book, [str(c.get("name", "")) for c in present], shot.shot_type,
                    consistency, output_dir,
                )
                adapter_scale = self._scale_for_shot(shot.shot_type, len(present))
                seed = seed_base + page_number + int(repairs.get(page_number, {}).get("seed_offset", 0) or 0)
                recipe = self.prompts.build_prompt(
                    book.get("title", "Scene"), combined["scene"], trim_size,
                    character_tokens=[self.compiler.character_identity(c) for c in present],
                    trigger_words=self.engine.trigger_words,
                )
                direction = ArtDirectionService.page(color_script, page_number)
                scene_context = {
                    "title": f"Spread pages {page_number}-{int(partner.get('page', page_number + 1))}",
                    "summary": combined["scene"],
                    "camera": recipe.camera,
                    "lighting": direction.get("lighting_direction") or recipe.lighting,
                    "mood": recipe.mood,
                    "palette": direction.get("colors") or recipe.palette,
                    "negative_space_quadrant": shot.negative_space_zone,
                    "shot_spec": shot.to_dict(),
                    **shot.to_dict(),
                    "gutter_side": "center",
                    "style_clause": style_clause,
                }
                spec = self.compiler.compile(
                    scene_context,
                    style_bible,
                    present,
                    engine=engine_name,
                    width_px=wide_layout.page_px[0],
                    height_px=wide_layout.page_px[1],
                    reference_image_path=scene_reference.get("path") or reference_sheet_path,
                    seed=seed,
                    identity_method=identity_method,
                    reference_strength=adapter_scale,
                    ip_adapter_scale=adapter_scale,
                    trigger_words=self.engine.trigger_words,
                    spread=True,
                    identity_clauses=scene_reference.get("clauses") or None,
                    style_clause=style_clause,
                )
                alignment_pages = list(page.get("source_pages") or [page, partner])
                page_alignment = self.alignment.check_book(
                    alignment_pages, characters, central_object
                )
                items.append({
                    "page": page_number,
                    "physical_page": physical_page,
                    "spread": "left",
                    "wide": True,
                    "gutter_side": "center",
                    "alignment": page_alignment,
                    "beat": page.get("beat"),
                    "seed": seed,
                    "reference_image_path": scene_reference.get("path") or reference_sheet_path,
                    "reference_kind": scene_reference.get("kind"),
                    "ip_adapter_scale": adapter_scale,
                    "characters": [c.get("name") for c in present],
                    "filename": f"wide_{physical_page:03d}.png",
                    "shot_spec": shot.to_dict(),
                    "spec": spec.to_dict(),
                })
                items.append({
                    "page": int(partner.get("page", page_number + 1)),
                    "physical_page": partner_physical,
                    "spread": "right",
                    "wide": True,
                    "gutter_side": "center",
                    "reuse_page": physical_page,
                    "alignment": page_alignment,
                    "beat": partner.get("beat"),
                    "seed": seed,
                    "reference_image_path": scene_reference.get("path") or reference_sheet_path,
                    "reference_kind": scene_reference.get("kind"),
                    "ip_adapter_scale": adapter_scale,
                    "characters": [c.get("name") for c in present],
                    "spec": None,
                })
                index += 2
                continue

            present = self._characters_in_scene(page, characters)
            base = plan_by_page.get(page_number) or {}
            shot = ShotSpec(**{**base, "page": page_number}) if base else self.scene_direction.plan(
                page, index=index, page_count=max(1, len(story_pages)),
                spread=False, text_position=str(page.get("text_position", "") or ""),
                characters=characters,
            )
            outer_side = self._outer_side_for_page(physical_page, reading_direction)
            page_layout = PageLayoutService.build_interior_layout(
                trim_size=trim_size,
                side=outer_side,
                page_type="full_bleed",
                bleed_mm=KDP_BLEED_MM,
            )
            scene_reference = self.consistency.resolve_page(
                book, [str(c.get("name", "")) for c in present], shot.shot_type,
                consistency, output_dir,
            )
            adapter_scale = self._scale_for_shot(shot.shot_type, len(present))
            recipe = self.prompts.build_prompt(
                book.get("title", "Scene"),
                str(page.get("scene", "")),
                trim_size,
                character_tokens=[self.compiler.character_identity(c) for c in present],
                trigger_words=self.engine.trigger_words,
            )
            seed = seed_base + page_number + int(repairs.get(page_number, {}).get("seed_offset", 0) or 0)
            direction = ArtDirectionService.page(color_script, page_number)
            scene_context = {
                "title": f"Page {page_number}",
                "summary": page.get("scene", ""),
                "camera": recipe.camera,
                "lighting": direction.get("lighting_direction") or recipe.lighting,
                "mood": recipe.mood,
                "palette": direction.get("colors") or recipe.palette,
                "negative_space_quadrant": shot.negative_space_zone,
                "shot_spec": shot.to_dict(),
                **shot.to_dict(),
                "outer_side": outer_side,
                "gutter_side": "left" if outer_side == "right" else "right",
                "style_clause": style_clause,
            }
            spec = self.compiler.compile(
                scene_context,
                style_bible,
                present,
                engine=engine_name,
                width_px=page_layout.page_px[0],
                height_px=page_layout.page_px[1],
                reference_image_path=scene_reference.get("path") or reference_sheet_path,
                seed=seed,
                identity_method=identity_method,
                reference_strength=adapter_scale,
                ip_adapter_scale=adapter_scale,
                trigger_words=self.engine.trigger_words,
                identity_clauses=scene_reference.get("clauses") or None,
                style_clause=style_clause,
            )
            items.append({
                "page": page_number,
                "physical_page": physical_page,
                "spread": spread,
                "wide": False,
                "outer_side": outer_side,
                "gutter_side": "left" if outer_side == "right" else "right",
                "beat": page.get("beat"),
                "seed": seed,
                "reference_image_path": scene_reference.get("path") or reference_sheet_path,
                "reference_kind": scene_reference.get("kind"),
                "ip_adapter_scale": adapter_scale,
                "characters": [c.get("name") for c in present],
                "alignment": self.alignment.check_book([page], characters, central_object),
                "shot_spec": shot.to_dict(),
                "filename": f"page_{page_number:03d}.png",
                "spec": spec.to_dict(),
            })
            index += 1
        return {
            "characters": characters,
            "style_bible": style_bible,
            "visual_style_bible": style_bible,
            "shot_plan": plan,
            "character_consistency": consistency,
            "color_script": color_script,
            "layout": layout,
            "wide_layout": wide_layout,
            "spread_count": len(spread_pages) // 2,
            "scene_alignment": alignment,
            "items": items,
            "repair_plan": repairs,
        }

    def compile_cover_wrap_prompt(
        self,
        book: Dict[str, Any],
        engine_name: str = "sdxl",
        trim_size: str = "US_8_5_X_8_5",
        page_count: int = 32,
        paper: str = "white",
        reference_sheet_path: Optional[str] = None,
        seed_base: int = 9000,
        identity_method: str = "auto",
        reference_manifest: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """One continuous full-wrap illustration: back + spine + front + bleed."""
        from app.services.page_layout_service import PageLayoutService

        characters = self.characters_from_book(book)
        references = self._reference_map(reference_manifest)
        hero = characters[0]
        cover_reference = self._scene_reference([hero], references, reference_sheet_path)
        style_bible = book.get("brief", {}).get("style_bible", {}) or {}
        if not style_bible.get("style_preset"):
            preset = choose_style_preset(
                str(book.get("brief", {}).get("age_band", "4-8")),
                str(book.get("mood", "") or book.get("brief", {}).get("logline", "")),
                book.get("idea") or book,
            )
            style_bible = style_bible_for(preset, style_bible)
        reading_direction = str(book.get("reading_direction") or "ltr").lower()
        spec = PageLayoutService.build_cover_layout(
            trim_size=trim_size,
            page_count=page_count,
            paper=paper,
            reading_direction=reading_direction,
        )
        width, height = spec.page_px
        title = str(book.get("title", "Storybook"))
        palette = style_bible.get("palette") or []
        barcode_corner = "lower-left" if reading_direction == "rtl" else "lower-right"
        prompt = self.compiler.compile(
            {
                "title": f"{title} — full-wrap cover",
                "summary": (
                    "One seamless full-wrap picture-book cover illustration that runs "
                    "continuously across the back cover, spine and front cover. "
                    "The hero is small enough to leave the sky and a quiet corner for type; "
                    f"the {barcode_corner} back-cover corner is calm, uncluttered and free of lettering "
                    "for the KDP barcode. No barcode box, no white panel, no border, no fold line."
                ),
                "camera": "wide_establishing",
                "lighting": "soft_golden_light",
                "mood": "hopeful_wonder",
                "palette": palette,
                "negative_space_quadrant": "bottom_right",
                "shot_type": "wide",
                "camera_angle": "eye_level",
                "shot_spec": {
                    "page": 0,
                    "shot_type": "wide",
                    "camera_angle": "eye_level",
                    "negative_space_zone": "bottom_right",
                    "subject_mask": [0.36, 0.44, 0.64, 0.84],
                    "background_mask": [0.0, 0.0, 1.0, 1.0],
                    "subject_area_ratio": 0.112,
                    "environment_visible": True,
                    "spread": True,
                },
                "expression_and_pose": "hero in a clear emotional moment, body turned into the landscape",
            },
            style_bible,
            [hero],
            engine=engine_name,
            width_px=width,
            height_px=height,
            reference_image_path=cover_reference,
            seed=seed_base,
            identity_method=identity_method,
            reference_strength=0.50,
            ip_adapter_scale=0.45,
            trigger_words=self.engine.trigger_words,
        )
        payload = prompt.to_dict()
        payload["cover_spec"] = spec.to_dict()
        payload["trim_size"] = trim_size
        payload["page_count"] = page_count
        payload["paper"] = paper
        return payload

    def compile_cover_prompts(self, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        """Backward-compatible name; covers are now one wrap, not two panels."""
        return self.compile_cover_wrap_prompt(*args, **kwargs)

    @staticmethod
    def _scene_reference_from_manifest(manifest: Dict[str, Any]) -> Optional[str]:
        """Prefer one full-body character image over the multi-panel reference sheet."""
        for character in manifest.get("characters") or []:
            images = character.get("images") or {}
            for view in ("full", "medium", "close"):
                for variant in images.get(view) or []:
                    path = variant.get("path")
                    if variant.get("passed") and path and Path(path).exists():
                        return str(path)
        return None

    @staticmethod
    def crop_cover_panels(wrap_image: str, output_dir: str, spec: Dict[str, Any]) -> Dict[str, str]:
        """Crop front/back consumers from the one seamless wrap, never regenerate."""
        with Image.open(wrap_image) as handle:
            image = handle.convert("RGB")
        width, height = image.size
        scale = width / max(1.0, float(spec["wrap_width_mm"]))
        bleed = float(spec["bleed_mm"])
        front = spec["front"]
        back = spec["back"]
        boxes = {}
        for side, panel in (("front", front), ("back", back)):
            panel_x = float(panel["x_mm"])
            panel_right = panel_x + float(panel["width_mm"])
            if panel_x <= bleed + 0.01:
                # Left panel owns the outside bleed on the left edge.
                box = (0, 0, int(round(panel_right * scale)), height)
            else:
                # Right panel owns the outside bleed on the right edge.
                box = (int(round(panel_x * scale)), 0, width, height)
            boxes[side] = box
        paths: Dict[str, str] = {}
        for side, box in boxes.items():
            crop = image.crop(box)
            target = Path(output_dir) / f"cover_{side}.png"
            crop.save(target, format="PNG", dpi=(300, 300))
            paths[side] = str(target)
        return paths

    def generate_book_art(
        self,
        book: Dict[str, Any],
        output_dir: str,
        engine_name: str = "sdxl",
        trim_size: str = "US_8_5_X_8_5",
        seed_base: int = 1000,
        reference_sheet_path: Optional[str] = None,
        generate_covers: bool = True,
        max_retries: int = 3,
        allow_placeholder: bool = False,
        identity_method: Optional[str] = None,
        only_pages: Optional[List[int]] = None,
        reference_manifest_path: Optional[str] = None,
        repair_plan: Optional[Dict[Any, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Generate the reference sheet first, then scenes, then covers.

        No placeholder art is created here. If no provider is configured, strict
        production refuses; demo mode returns compiled prompts only.
        """
        output = Path(output_dir)
        output.mkdir(parents=True, exist_ok=True)
        reference_manifest: Optional[Dict[str, Any]] = None
        if reference_manifest_path:
            manifest_file = Path(reference_manifest_path)
            if not manifest_file.exists():
                raise FileNotFoundError(manifest_file)
            reference_manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
            if self.strict and not reference_manifest.get("approved"):
                raise RuntimeError(
                    "character reference pack is not approved; run "
                    "scripts/generate_references.py --approve first"
                )
            sheet_path = (reference_manifest.get("sheet") or {}).get("path")
            if not sheet_path or not Path(sheet_path).exists():
                raise FileNotFoundError(
                    f"approved reference sheet missing: {sheet_path}"
                )
            reference_sheet_path = sheet_path
        method = identity_method or self.engine.identity_method
        compiled = self.compile_scene_prompts(
            book,
            engine_name=engine_name,
            trim_size=trim_size,
            reference_sheet_path=reference_sheet_path,
            seed_base=seed_base,
            identity_method=method,
            reference_manifest=reference_manifest,
            output_dir=str(output),
            repair_plan=repair_plan,
        )
        (output / "visual_story_plan.json").write_text(
            json.dumps(compiled.get("shot_plan") or {}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        (output / "character_consistency.json").write_text(
            json.dumps(compiled.get("character_consistency") or {}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        layout = compiled["layout"]
        characters = compiled["characters"]
        style_bible = compiled["style_bible"]
        alignment = compiled.get("scene_alignment") or {}
        (output / "scene_alignment.json").write_text(
            json.dumps(alignment, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        if self.strict and not alignment.get("passed", True):
            conflicts = alignment.get("blocking") or []
            detail = "; ".join(
                f"p{item.get('page')} {item.get('code')}: {item.get('message')}"
                for item in conflicts[:8]
            )
            raise RuntimeError(f"scene/text alignment failed before SDXL: {detail}")

        if not self.engine.available:
            if self.strict and not allow_placeholder:
                raise RuntimeError(
                    "STRICT_PRODUCTION requires a live image provider; no placeholder art is allowed. "
                    "Pass --allow-placeholder or --demo explicitly for a non-production draft."
                )
            return {
                "generated": False,
                "provider": self.engine.status(),
                "characters": characters,
                "reference_sheet": None,
                "reference_manifest": reference_manifest,
                "items": compiled["items"],
                "covers": None,
                "reason": "no image provider configured",
            }

        seen_hashes: Dict[str, str] = {}
        reference_info: Optional[Dict[str, Any]] = None
        if reference_sheet_path:
            ref_path = Path(reference_sheet_path)
            if not ref_path.exists():
                raise FileNotFoundError(ref_path)
            seen_hashes[QualityService._hashes(str(ref_path))["content_hash"]] = str(ref_path)
            reference_info = {"path": str(ref_path), "reused": True}
        for reference in self._reference_map(reference_manifest).values():
            if Path(reference).exists():
                seen_hashes[QualityService._hashes(reference)["content_hash"]] = reference
        if not reference_sheet_path:
            reference_prompt = self.compiler.compile_reference_sheet(
                characters,
                style_bible,
                engine=engine_name,
                width_px=self.engine.reference_size,
                height_px=self.engine.reference_size,
                seed=seed_base - 1,
                trigger_words=self.engine.trigger_words,
            ).to_dict()
            ref_path = output / "reference_sheet.png"
            reference_result = self.engine.generate_with_quality(
                reference_prompt,
                str(ref_path),
                seed=seed_base - 1,
                page_mm=(
                    self.engine.reference_size / 300 * 25.4,
                    self.engine.reference_size / 300 * 25.4,
                ),
                target_dpi=300,
                expected_aspect=1.0,
                seen_hashes=seen_hashes,
                max_retries=max_retries,
            )
            reference_info = {
                "path": reference_result["result"]["path"],
                "quality": reference_result["quality"],
                "attempts": reference_result["attempts"],
                "reused": False,
            }
            reference_sheet_path = reference_info["path"]

        scene_items: List[Dict[str, Any]] = []
        wide_layout = compiled.get("wide_layout", layout)
        selected_pages = {int(page) for page in (only_pages or [])}
        for item in compiled["items"]:
            if selected_pages and int(item.get("page", 0)) not in selected_pages:
                scene_items.append({**item, "image": None, "skipped": True})
                continue
            if not item.get("spec"):
                scene_items.append({**item, "image": None, "reused": True})
                continue
            page_number = int(item["page"])
            scene_reference = item.get("reference_image_path") or reference_sheet_path
            prompt = {
                **item["spec"],
                "shot_spec": item.get("shot_spec") or {},
                "reference_image_path": scene_reference,
                "identity_method": method,
                "ip_adapter_scale": item.get("ip_adapter_scale"),
            }
            target_layout = (
                wide_layout
                if item.get("wide")
                else PageLayoutService.build_interior_layout(
                    trim_size=trim_size,
                    side=str(item.get("outer_side") or "right"),
                    page_type="full_bleed",
                    bleed_mm=KDP_BLEED_MM,
                )
            )
            filename = item.get("filename") or f"page_{page_number:03d}.png"
            try:
                result = self.engine.generate_with_quality(
                    prompt,
                    str(output / filename),
                    seed=int(item["seed"]),
                    reference_image_path=scene_reference,
                    ip_adapter_scale=item.get("ip_adapter_scale"),
                    page_mm=target_layout.page_box_mm,
                    target_dpi=300,
                    expected_aspect=target_layout.page_px[0] / max(1, target_layout.page_px[1]),
                    seen_hashes=seen_hashes,
                    max_retries=max_retries,
                )
            except Exception as exc:  # noqa: BLE001 - one failed page must not stop the rest
                scene_items.append({
                    **item,
                    "spec": prompt,
                    "reference_image_path": scene_reference,
                    "image": None,
                    "error": f"{type(exc).__name__}: {exc}",
                    "attempts": getattr(exc, "attempts", []),
                })
                continue
            scene_items.append({
                **item,
                "spec": prompt,
                "reference_image_path": scene_reference,
                "image": result["result"],
                "quality": result["quality"],
                "attempts": result["attempts"],
                "candidate_count": result.get("candidate_count", len(result["attempts"])),
                "selected_candidate": result.get("selected_candidate"),
            })

        covers: Optional[Dict[str, Any]] = None
        if generate_covers and not selected_pages:
            cover_prompt = self.compile_cover_wrap_prompt(
                book,
                engine_name=engine_name,
                trim_size=trim_size,
                page_count=int(book.get("page_count", 32) or 32),
                paper=str(book.get("paper", "white") or "white"),
                reference_sheet_path=reference_sheet_path,
                seed_base=seed_base + 900,
                identity_method=method,
                reference_manifest=reference_manifest,
            )
            covers = {"wrap": {"prompt": cover_prompt, "image": None}}
            cover_reference = cover_prompt.get("reference_image_path") or reference_sheet_path
            try:
                result = self.engine.generate_with_quality(
                    cover_prompt,
                    str(output / "cover_wrap.png"),
                    seed=int(cover_prompt["seed"]),
                    reference_image_path=cover_reference,
                    ip_adapter_scale=cover_prompt.get("ip_adapter_scale"),
                    page_mm=(
                        cover_prompt["cover_spec"]["wrap_width_mm"],
                        cover_prompt["cover_spec"]["wrap_height_mm"],
                    ),
                    target_dpi=300,
                    expected_aspect=cover_prompt["width_px"] / max(1, cover_prompt["height_px"]),
                    seen_hashes=seen_hashes,
                    max_retries=max_retries,
                )
                covers["wrap"] = {
                    "prompt": cover_prompt,
                    "image": result["result"],
                    "quality": result["quality"],
                    "attempts": result["attempts"],
                }
                panels = self.crop_cover_panels(
                    result["result"]["path"],
                    str(output),
                    cover_prompt["cover_spec"],
                )
                covers["front"] = {"image": {"path": panels["front"]}, "derived_from": "wrap"}
                covers["back"] = {"image": {"path": panels["back"]}, "derived_from": "wrap"}
            except Exception as exc:  # noqa: BLE001 - a failed cover is reported, not fatal
                covers["wrap"].update({
                    "error": f"{type(exc).__name__}: {exc}",
                    "attempts": getattr(exc, "attempts", []),
                })

        return {
            "generated": True,
            "provider": self.engine.status(),
            "characters": characters,
            "reference_sheet": reference_info,
            "reference_manifest": reference_manifest,
            "items": scene_items,
            "covers": covers,
            "failed_pages": [
                int(item.get("page", 0))
                for item in scene_items
                if item.get("image") is None and not item.get("skipped") and item.get("spec")
            ],
            "failed_covers": [
                side for side, item in (covers or {}).items() if item.get("image") is None
            ],
            "color_script": compiled.get("color_script"),
            "visual_style_bible": compiled.get("visual_style_bible") or {},
            "shot_plan": compiled.get("shot_plan") or {},
            "character_consistency": compiled.get("character_consistency") or {},
            "scene_alignment": compiled.get("scene_alignment") or {},
            "seen_hashes": len(seen_hashes),
        }
