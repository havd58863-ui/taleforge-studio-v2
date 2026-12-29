"""Strict publication quality gate.

A pack is only ``publication_ready`` when the KDP print geometry, 300 dpi
artwork, character/scene consistency against the reference sheet and EPUB
validation all pass. A demo run may build a complete pack, but it is never
publication-ready.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.config import strict_production_enabled
from app.services.page_layout_service import KDP_BLEED_MM, PageLayoutService
from app.services.quality_service import QualityService

GATE_KEYS = (
    "kdp_margins",
    "art_present",
    "art_complete",
    "story_page_coverage",
    "covers_complete",
    "reference_sheet",
    "reference_approval",
    "production_art",
    "dpi_300",
    "character_consistency",
    "scene_consistency",
    "scene_alignment",
    "visual_style_bible",
    "shot_plan",
    "visual_review",
    "strict_production",
    "proofreading",
    "epub",
    "demo_excluded",
)


class PublicationGateService:
    def __init__(
        self,
        trim_size: str = "US_8_5_X_8_5",
        page_count: int = 32,
        min_dpi: float = 300.0,
        min_similarity: float = 0.55,
    ) -> None:
        self.trim_size = trim_size
        self.page_count = int(page_count)
        self.min_dpi = float(min_dpi)
        self.min_similarity = float(min_similarity)

    def _page_mm(
        self, path: Path, page_metadata: Optional[Dict[str, Any]] = None
    ) -> tuple:
        name = path.name.lower()
        if name.startswith("wide_"):
            layout = PageLayoutService.build_spread_canvas_layout(
                trim_size=self.trim_size, bleed_mm=KDP_BLEED_MM
            )
            return layout.page_box_mm
        if name.startswith("cover_"):
            spec = PageLayoutService.build_cover_layout(
                trim_size=self.trim_size, page_count=self.page_count
            )
            if "wrap" in name:
                return spec.page_box_mm
            panel = spec.back if "back" in name else spec.front
            return (
                panel.width_mm + spec.bleed_mm,
                panel.height_mm + 2 * spec.bleed_mm,
            )
        layout = PageLayoutService.build_interior_layout(
            trim_size=self.trim_size,
            side=str((page_metadata or {}).get("outer_side") or "right"),
            page_type="full_bleed",
            bleed_mm=KDP_BLEED_MM,
        )
        return layout.page_box_mm

    @staticmethod
    def art_files(art_dir: Optional[str]) -> List[Path]:
        if not art_dir:
            return []
        folder = Path(art_dir)
        if not folder.exists():
            return []
        files = []
        for pattern in ("page_*.png", "wide_*.png", "cover_*.png"):
            files.extend(sorted(folder.glob(pattern)))
        return [path for path in files if path.is_file()]

    @staticmethod
    def _load_json(path: Optional[str]) -> Optional[Dict[str, Any]]:
        if not path:
            return None
        candidate = Path(path)
        if not candidate.exists():
            return None
        try:
            return json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    @staticmethod
    def reference_pack_fingerprint(manifest: Dict[str, Any]) -> str:
        """Fingerprint the exact reference assets and character descriptors being approved."""
        assets: List[Dict[str, str]] = []
        characters = []
        for character in manifest.get("characters") or []:
            descriptor = {
                key: value
                for key, value in character.items()
                if key not in {"images", "passed"}
            }
            characters.append(descriptor)
            images = character.get("images") or {}
            for view in ("close", "medium", "full"):
                for entry in images.get(view) or []:
                    if not isinstance(entry, dict) or not entry.get("path"):
                        continue
                    path = Path(str(entry["path"])).resolve(strict=True)
                    if not path.is_file():
                        raise ValueError("reference asset is not a file")
                    digest = hashlib.sha256(path.read_bytes()).hexdigest()
                    quality = entry.get("quality") or {}
                    recorded = str((quality.get("metrics") or {}).get("image_sha256") or "")
                    if recorded and recorded != digest:
                        raise ValueError("reference asset changed after quality review")
                    assets.append({
                        "character": str(character.get("slug") or character.get("name") or ""),
                        "view": view,
                        "filename": path.name,
                        "sha256": digest,
                    })

        sheet = manifest.get("sheet") or {}
        sheet_path_value = str(sheet.get("path") or "").strip()
        if sheet_path_value:
            sheet_path = Path(sheet_path_value).resolve(strict=True)
            if not sheet_path.is_file():
                raise ValueError("reference sheet is not a file")
            sheet_digest = hashlib.sha256(sheet_path.read_bytes()).hexdigest()
            sheet_metrics = ((sheet.get("quality") or {}).get("metrics") or {})
            recorded_sheet_digest = str(sheet_metrics.get("image_sha256") or "")
            if recorded_sheet_digest and recorded_sheet_digest != sheet_digest:
                raise ValueError("reference sheet changed after quality review")
            assets.append({"character": "", "view": "sheet", "filename": sheet_path.name, "sha256": sheet_digest})

        if not assets:
            raise ValueError("reference pack contains no fingerprintable assets")
        canonical = json.dumps(
            {"characters": characters, "assets": sorted(assets, key=lambda item: (
                item["character"], item["view"], item["filename"], item["sha256"]
            ))},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def reference_approval(manifest: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """A production reference pack must be approved and cover every character."""
        if not manifest:
            return {
                "passed": False,
                "reason": "approved reference_manifest.json is required",
                "characters": 0,
                "sheet": "",
            }
        characters = manifest.get("characters") or []
        complete = bool(characters)
        for character in characters:
            images = character.get("images") or {}
            character_paths: set[str] = set()
            character_hashes: set[str] = set()
            for view in ("close", "medium", "full"):
                view_paths: set[str] = set()
                view_hashes: set[str] = set()
                for entry in images.get(view) or []:
                    if not isinstance(entry, dict) or entry.get("passed") is not True:
                        continue
                    quality_report = entry.get("quality") or {}
                    quality_metrics = quality_report.get("metrics") or {}
                    recorded_hash = str(quality_metrics.get("content_hash") or "")
                    recorded_sha256 = str(quality_metrics.get("image_sha256") or "")
                    if (
                        quality_report.get("passed") is not True
                        or not recorded_hash
                        or not recorded_sha256
                    ):
                        continue
                    path_value = str(entry.get("path") or "").strip()
                    if not path_value:
                        continue
                    candidate = Path(path_value)
                    try:
                        if not candidate.is_file():
                            continue
                        resolved = candidate.resolve()
                        content_hash = QualityService._hashes(str(resolved))["content_hash"]
                        image_sha256 = hashlib.sha256(
                            resolved.read_bytes()
                        ).hexdigest()
                    except OSError:
                        continue
                    if content_hash != recorded_hash or image_sha256 != recorded_sha256:
                        continue
                    view_paths.add(str(resolved))
                    view_hashes.add(content_hash)
                if len(view_paths) < 3 or len(view_hashes) < 3:
                    complete = False
                    break
                character_paths.update(view_paths)
                character_hashes.update(view_hashes)
            if len(character_paths) < 10 or len(character_hashes) < 10:
                complete = False
            if character.get("passed") is not True:
                complete = False
            if not complete:
                break
        sheet = manifest.get("sheet") or {}
        sheet_quality = sheet.get("quality") or {}
        sheet_metrics = sheet_quality.get("metrics") or {}
        sheet_recorded_hash = str(sheet_metrics.get("content_hash") or "")
        sheet_recorded_sha256 = str(sheet_metrics.get("image_sha256") or "")
        sheet_value = str(sheet.get("path") or "").strip()
        sheet_path = Path(sheet_value) if sheet_value else None
        sheet_current_hash = ""
        sheet_current_sha256 = ""
        if sheet_path is not None and sheet_path.is_file():
            try:
                resolved_sheet = sheet_path.resolve()
                sheet_current_hash = QualityService._hashes(str(resolved_sheet))["content_hash"]
                sheet_current_sha256 = hashlib.sha256(
                    resolved_sheet.read_bytes()
                ).hexdigest()
            except OSError:
                sheet_current_hash = ""
                sheet_current_sha256 = ""
        sheet_ok = bool(
            sheet_quality.get("passed") is True
            and sheet_recorded_hash
            and sheet_current_hash == sheet_recorded_hash
            and sheet_recorded_sha256
            and sheet_current_sha256 == sheet_recorded_sha256
        )
        approval = manifest.get("approval") or {}
        approved_by = str(approval.get("approved_by") or "").strip()
        method = str(approval.get("method") or "").strip()
        approved_at = str(approval.get("approved_at") or "").strip()
        recorded_fingerprint = str(approval.get("pack_fingerprint") or "").strip()
        current_fingerprint = ""
        try:
            current_fingerprint = PublicationGateService.reference_pack_fingerprint(manifest)
        except (OSError, RuntimeError, ValueError):
            current_fingerprint = ""
        timestamp_ok = False
        try:
            parsed_timestamp = datetime.fromisoformat(approved_at.replace("Z", "+00:00"))
            timestamp_ok = parsed_timestamp.tzinfo is not None
        except ValueError:
            timestamp_ok = False
        human_approval_ok = bool(
            manifest.get("approved") is True
            and approved_by
            and approved_by.lower() not in {"automated-quality-gate", "system", "bot"}
            and method == "manual_visual_review"
            and timestamp_ok
            and recorded_fingerprint
            and recorded_fingerprint == current_fingerprint
        )
        passed = human_approval_ok and complete and sheet_ok
        reason = ""
        if not manifest.get("approved"):
            reason = "reference pack is not approved"
        elif not human_approval_ok:
            reason = "human visual approval with a matching reference-pack fingerprint is required"
        elif not complete:
            reason = (
                "each character needs three distinct passing images per view "
                "and at least ten distinct images overall"
            )
        elif not sheet_ok:
            reason = (
                "the approved reference sheet is missing, changed after quality review, "
                "or failed its print gate"
            )
        return {
            "passed": passed,
            "reason": reason,
            "characters": len(characters),
            "sheet": str(sheet_path) if sheet_path is not None else "",
            "sheet_gate": bool(sheet_quality.get("passed")),
        }

    @staticmethod
    def production_art(manifest: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Placeholder or provider-less art can never be publication-ready."""
        if not manifest:
            return {"passed": False, "reason": "art_manifest.json is required", "provider": ""}
        provider = manifest.get("provider") or {}
        name = str(provider.get("provider") or "")
        available = bool(provider.get("available"))
        placeholder = bool(manifest.get("placeholder"))
        passed = bool(not placeholder and available and name not in ("", "none", "placeholder"))
        reason = ""
        if placeholder:
            reason = "placeholder art is not publication-ready"
        elif not available:
            reason = "no live image provider recorded in the art manifest"
        elif not name:
            reason = "art manifest has no provider name"
        return {
            "passed": passed,
            "reason": reason,
            "provider": name,
            "available": available,
            "placeholder": placeholder,
        }

    @staticmethod
    def _reference_candidates(
        manifest: Optional[Dict[str, Any]], fallback: Optional[Path]
    ) -> List[Path]:
        """Prefer real character views over the multi-panel sheet for similarity."""
        candidates: List[Path] = []
        for character in (manifest or {}).get("characters") or []:
            images = character.get("images") or {}
            for view in ("full", "medium", "close"):
                chosen = next(
                    (
                        entry for entry in images.get(view) or []
                        if isinstance(entry, dict)
                        and entry.get("passed") is True
                        and entry.get("path")
                        and Path(entry["path"]).is_file()
                    ),
                    None,
                )
                if chosen:
                    candidates.append(Path(chosen["path"]))
                    break
        if not candidates and fallback is not None:
            candidates.append(fallback)
        return candidates

    def evaluate(
        self,
        art_dir: Optional[str],
        reference_sheet: Optional[str] = None,
        demo: bool = False,
        preflight: Optional[Dict[str, int]] = None,
        epub_report: Optional[Dict[str, Any]] = None,
        reference_manifest: Optional[str] = None,
        art_manifest: Optional[str] = None,
        visual_review: Optional[str] = None,
        proofreading_report: Optional[Dict[str, Any]] = None,
        proofreading_required: Optional[bool] = None,
    ) -> Dict[str, Any]:
        preflight = preflight or {}
        epub_report = epub_report or {}
        reference_manifest_data = self._load_json(reference_manifest)
        art_manifest_data = self._load_json(art_manifest)
        visual_data = self._load_json(visual_review)
        files = self.art_files(art_dir)
        if reference_manifest_data:
            approved_sheet = (reference_manifest_data.get("sheet") or {}).get("path")
            if approved_sheet and Path(approved_sheet).exists():
                reference_sheet = approved_sheet
        reference = Path(reference_sheet) if reference_sheet else None
        if reference is not None and not reference.exists():
            reference = None

        checks: Dict[str, bool] = {}
        notes: List[str] = []
        details: List[Dict[str, Any]] = []

        checks["kdp_margins"] = (
            preflight.get("interior") == 0 and preflight.get("cover") == 0
        )
        if not checks["kdp_margins"]:
            notes.append("KDP interior/cover preflight did not pass")

        checks["art_present"] = bool(files)
        if not files:
            notes.append("no rendered page or cover art was supplied")
        missing_art = (art_manifest_data or {}).get("missing")
        expected_story_pages = (art_manifest_data or {}).get("expected_story_pages")
        generated_story_pages = (art_manifest_data or {}).get("generated_story_pages")
        story_images = (art_manifest_data or {}).get("story_images") or []

        def resolve_art_file(value: Any) -> Optional[Path]:
            if isinstance(value, dict):
                value = value.get("path")
            if not value:
                return None
            candidate = Path(str(value))
            if candidate.is_file():
                return candidate.resolve()
            if art_dir:
                rooted = Path(art_dir) / candidate
                if rooted.is_file():
                    return rooted.resolve()
            return None

        def art_file_exists(value: Any) -> bool:
            return resolve_art_file(value) is not None

        story_image_metadata_by_path: Dict[Path, Dict[str, Any]] = {}
        for image_entry in story_images:
            if isinstance(image_entry, dict):
                resolved_image = resolve_art_file(image_entry)
                if resolved_image is not None:
                    story_image_metadata_by_path[resolved_image] = image_entry

        checks["story_page_coverage"] = bool(
            type(expected_story_pages) is int
            and expected_story_pages > 0
            and generated_story_pages == expected_story_pages
            and len(story_images) == expected_story_pages
            and all(art_file_exists(image_path) for image_path in story_images)
        )
        if not checks["story_page_coverage"]:
            notes.append("art manifest must prove that every required story page has a real image")

        strict_mode = strict_production_enabled()
        direction = str((art_manifest_data or {}).get("reading_direction") or "ltr").lower()
        geometry_metadata_ok = True
        for index, image_entry in enumerate(story_images, start=1):
            if not isinstance(image_entry, dict):
                if strict_mode:
                    geometry_metadata_ok = False
                    break
                continue
            page_number = image_entry.get("page")
            physical_page = image_entry.get("physical_page")
            if type(page_number) is not int or page_number != index:
                geometry_metadata_ok = False
                break
            if type(physical_page) is not int or physical_page < 1:
                geometry_metadata_ok = False
                break
            if image_entry.get("wide") is True:
                if image_entry.get("gutter_side") != "center":
                    geometry_metadata_ok = False
                    break
            else:
                odd_page = physical_page % 2 == 1
                expected_outer = "left" if odd_page == (direction == "rtl") else "right"
                expected_gutter = "left" if expected_outer == "right" else "right"
                if (
                    image_entry.get("outer_side") != expected_outer
                    or image_entry.get("gutter_side") != expected_gutter
                ):
                    geometry_metadata_ok = False
                    break
        checks["page_geometry_metadata"] = geometry_metadata_ok
        if not geometry_metadata_ok:
            notes.append(
                "page art must carry valid physical-page, outside-edge and gutter metadata"
            )

        cover_manifest = (art_manifest_data or {}).get("covers") or {}

        def cover_file_exists(side: str) -> bool:
            entry = cover_manifest.get(side) or {}
            image = entry.get("image") if isinstance(entry, dict) else entry
            image_path = image.get("path") if isinstance(image, dict) else image
            return art_file_exists(image_path)

        checks["covers_complete"] = bool(
            (art_manifest_data or {}).get("covers_complete") is True
            and cover_file_exists("front")
            and cover_file_exists("back")
        )
        if not checks["covers_complete"]:
            notes.append("front and back cover artwork must both exist before publication")
        checks["art_complete"] = bool(
            art_manifest_data
            and missing_art == 0
            and checks["story_page_coverage"]
            and checks["covers_complete"]
        )
        if not checks["art_complete"]:
            notes.append("art manifest must confirm all story pages and both covers are complete")

        checks["reference_sheet"] = reference is not None
        if reference is None:
            notes.append("a character/style reference sheet is required for consistency checks")

        approval = self.reference_approval(reference_manifest_data)
        checks["reference_approval"] = bool(approval["passed"])
        if not approval["passed"]:
            notes.append(
                "reference approval failed: "
                + (approval.get("reason") or "approved character references are required")
            )

        production = self.production_art(art_manifest_data)
        checks["production_art"] = bool(production["passed"])
        if not production["passed"]:
            notes.append(
                "production art failed: "
                + (production.get("reason") or "real provider art is required")
            )

        seen: Dict[str, str] = {}
        if reference is not None:
            seen[QualityService._hashes(str(reference))["content_hash"]] = str(reference)
        reference_candidates = self._reference_candidates(reference_manifest_data, reference)

        dpi_ok = bool(files)
        art_ok = bool(files)
        reference_ok = bool(files) and reference is not None
        duplicate_found = False
        for path in files:
            chosen_reference = reference
            if reference_candidates:
                chosen_reference = max(
                    reference_candidates,
                    key=lambda candidate: QualityService.compare_to_reference(
                        str(path), str(candidate)
                    )["similarity"],
                )
            try:
                quality = QualityService.evaluate_image(
                    str(path),
                    page_mm=self._page_mm(
                        path, story_image_metadata_by_path.get(path.resolve())
                    ),
                    target_dpi=self.min_dpi,
                    reference_image_path=(
                        str(chosen_reference) if chosen_reference is not None else None
                    ),
                    reference_required=chosen_reference is not None,
                    min_reference_similarity=self.min_similarity,
                    seen_hashes=seen,
                )
            except Exception as exc:  # noqa: BLE001 - reported as a gate failure
                dpi_ok = False
                art_ok = False
                reference_ok = False
                details.append({"file": str(path), "error": f"{type(exc).__name__}: {exc}"})
                continue

            metrics = quality["metrics"]
            gate = quality["gate"]
            file_dpi_ok = metrics["effective_dpi"] >= self.min_dpi * 0.97
            dpi_ok = dpi_ok and file_dpi_ok
            art_ok = art_ok and bool(quality["passed"])
            if reference is not None:
                reference_ok = reference_ok and bool(gate["reference_ok"])
            duplicate_found = duplicate_found or not bool(gate["duplicate_ok"])
            seen[metrics["content_hash"]] = str(path)
            reference_metrics = metrics.get("reference") or {}
            details.append(
                {
                    "file": str(path),
                    "passed": bool(quality["passed"]),
                    "effective_dpi": metrics["effective_dpi"],
                    "reference_similarity": reference_metrics.get("similarity"),
                    "reference_file": str(chosen_reference) if chosen_reference else "",
                    "notes": quality["notes"],
                }
            )

        checks["dpi_300"] = dpi_ok
        if not dpi_ok:
            notes.append(f"every image must be at least {self.min_dpi:.0f} dpi")
        checks["character_consistency"] = reference_ok
        if not reference_ok:
            notes.append(
                "character consistency failed: every scene must match the reference sheet "
                f"(similarity >= {self.min_similarity:.2f})"
            )
        checks["scene_consistency"] = art_ok and not duplicate_found
        if not checks["scene_consistency"]:
            notes.append("scene consistency failed: an image missed a print gate or duplicated another")

        style_block = (art_manifest_data or {}).get("visual_style_bible") or {}
        style_path_value = str(style_block.get("path") or "").strip()
        style_path = Path(style_path_value) if style_path_value else None
        checks["visual_style_bible"] = bool(
            style_block.get("passed") is True
            and style_path is not None
            and art_file_exists(style_path)
        )
        if not checks["visual_style_bible"]:
            notes.append("a present, validated visual style bible is required")

        plan_block = (art_manifest_data or {}).get("shot_plan") or {}
        plan_path_value = str(plan_block.get("path") or "").strip()
        plan_path = Path(plan_path_value) if plan_path_value else None
        portrait_risks = plan_block.get("portrait_risks") or []
        checks["shot_plan"] = bool(
            plan_block.get("passed") is True
            and plan_path is not None
            and art_file_exists(plan_path)
            and not portrait_risks
        )
        if not checks["shot_plan"]:
            notes.append(
                "shot plan is missing, failed validation, or has portrait risk on page(s) "
                + ", ".join(str(page) for page in portrait_risks[:8])
            )

        scene_alignment = (art_manifest_data or {}).get("scene_alignment") or {}
        scene_alignment_path_value = str(
            (art_manifest_data or {}).get("scene_alignment_path") or ""
        ).strip()
        scene_alignment_path = (
            Path(scene_alignment_path_value) if scene_alignment_path_value else None
        )
        checks["scene_alignment"] = bool(
            scene_alignment.get("passed") is True
            and scene_alignment_path is not None
            and art_file_exists(scene_alignment_path)
        )
        if not checks["scene_alignment"]:
            notes.append("scene/text alignment must pass before publication")

        checks["strict_production"] = bool(demo or strict_mode)
        if not checks["strict_production"]:
            notes.append("non-demo publication requires STRICT_PRODUCTION or APP_ENV=production")

        if visual_data is None:
            checks["visual_review"] = bool(demo)
            if not demo:
                notes.append("non-demo production requires a complete image-first visual review report")
        else:
            review_pages = visual_data.get("pages")
            review_pages = review_pages if isinstance(review_pages, list) else None
            page_numbers = [
                item.get("page")
                for item in (review_pages or [])
                if isinstance(item, dict)
            ]
            expected_page_numbers = (
                set(range(1, expected_story_pages + 1))
                if type(expected_story_pages) is int and expected_story_pages > 0
                else set()
            )

            def review_matches_current_art(item: Any) -> bool:
                if not isinstance(item, dict) or type(item.get("page")) is not int:
                    return False
                page_number = item["page"]
                if page_number < 1 or page_number > len(story_images):
                    return False
                expected_image = resolve_art_file(story_images[page_number - 1])
                reviewed_image = resolve_art_file(item.get("image"))
                if expected_image is None or reviewed_image != expected_image:
                    return False
                try:
                    current_digest = hashlib.sha256(expected_image.read_bytes()).hexdigest()
                except OSError:
                    return False
                return item.get("image_sha256") == current_digest

            checks["visual_review"] = bool(
                visual_data.get("passed") is True
                and review_pages is not None
                and type(expected_story_pages) is int
                and expected_story_pages > 0
                and expected_story_pages == len(review_pages)
                and len(story_images) == expected_story_pages
                and len(page_numbers) == len(review_pages)
                and all(type(page_number) is int for page_number in page_numbers)
                and set(page_numbers) == expected_page_numbers
                and all(
                    isinstance(item, dict)
                    and item.get("passed") is True
                    and review_matches_current_art(item)
                    for item in review_pages
                )
            )
            if not checks["visual_review"]:
                notes.append("image-first review must pass exactly once for every expected story page")
        # No caller may disable proofreading for a non-demo publication.
        # The parameter can make a demo stricter, but production always requires it.
        require_proofreading = (not demo) or bool(proofreading_required)
        if require_proofreading:
            checks["proofreading"] = bool(
                proofreading_report
                and proofreading_report.get("available") is True
                and proofreading_report.get("passed") is True
            )
            if not checks["proofreading"]:
                notes.append("a present, available and passing proofreading report is required before publication")
        else:
            checks["proofreading"] = True
        checks["epub"] = bool(epub_report.get("passed"))
        if not checks["epub"]:
            notes.append("EPUB 3 fixed-layout validation did not pass")
        checks["demo_excluded"] = not demo
        if demo:
            notes.append("demo run: never publication-ready")

        passed = all(bool(value) for value in checks.values())
        return {
            "passed": passed,
            "publication_ready": passed,
            "checks": checks,
            "notes": notes,
            "art_files": len(files),
            "expected_story_pages": expected_story_pages,
            "generated_story_pages": generated_story_pages,
            "reference_sheet": str(reference) if reference is not None else "",
            "reference_manifest": reference_manifest or "",
            "reference_approval": approval,
            "production_art": production,
            "visual_review": {
                "path": visual_review or "",
                "passed": checks["visual_review"],
                "failures": (visual_data or {}).get("failures", []),
            },
            "proofreading": proofreading_report or {},
            "min_dpi": self.min_dpi,
            "min_reference_similarity": self.min_similarity,
            "details": details,
        }
