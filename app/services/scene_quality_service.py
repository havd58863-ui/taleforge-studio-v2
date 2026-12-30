"""Turn visual-review defects into directed, per-page regeneration plans.

A retry with the same prompt and a new seed is not a repair. This service maps
each failure to a concrete change: widen the shot, move the focal point, change
the camera, strengthen the style clause, add a targeted negative, or shift the
seed. The plan is consumed by ``scripts/generate_scenes.py --repair-plan``.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

SHOT_ORDER = ("close_up", "medium", "medium_full", "wide", "extreme_wide")


class SceneQualityService:
    @staticmethod
    def wider(shot_type: str) -> str:
        try:
            index = SHOT_ORDER.index(shot_type)
        except ValueError:
            return "wide"
        return SHOT_ORDER[min(len(SHOT_ORDER) - 1, index + 1)]

    @staticmethod
    def closer(shot_type: str) -> str:
        try:
            index = SHOT_ORDER.index(shot_type)
        except ValueError:
            return "medium"
        return SHOT_ORDER[max(0, index - 1)]

    def repair_plan(
        self,
        review: Dict[str, Any],
        manifest: Optional[Dict[str, Any]] = None,
        book: Optional[Dict[str, Any]] = None,
    ) -> Dict[int, Dict[str, Any]]:
        items = {
            int(item.get("page") or 0): item
            for item in (manifest or {}).get("items") or []
            if item.get("page")
        }
        book_pages = {
            int(page.get("page") or index + 1): page
            for index, page in enumerate((book or {}).get("pages") or [])
        }
        pages: Dict[int, Dict[str, Any]] = {}

        def append_text(repair: Dict[str, Any], key: str, value: str) -> None:
            value = str(value or "").strip(" ;")
            if not value:
                return
            existing = str(repair.get(key) or "").strip(" ;")
            if value not in existing:
                repair[key] = f"{existing}; {value}".strip(" ;")

        for failure in review.get("failures") or []:
            failed_page = int(failure.get("page") or 0)
            if not failed_page:
                continue
            failed_item = items.get(failed_page) or {}
            anchor_page = int(failed_item.get("reuse_page") or failed_page)
            item = items.get(anchor_page) or failed_item
            shot = item.get("shot_spec") or failed_item.get("shot_spec") or failure.get("shot_spec") or {}
            planned = str(shot.get("shot_type") or "wide")
            observed = str(failure.get("observed_shot_type") or "").lower()
            defects_list = [str(value) for value in failure.get("defects") or []]
            defects = " ".join(defects_list).lower()
            # Missing cast metadata is a manifest defect, not an image defect.
            # Retrying pixels cannot recover a trustworthy expected character list.
            if "expected character list missing" in defects:
                continue
            repair = pages.setdefault(
                anchor_page,
                {
                    "reason": "visual review",
                    "defects": [],
                    "seed_offset": 0,
                },
            )
            repair["defects"] = list(dict.fromkeys(repair["defects"] + defects_list))

            portrait_failure = (
                "portrait" in defects
                or "shot mismatch" in defects
                or "subject too dominant" in defects
                or "subject_area_ratio" in defects
                or "environment_visible" in defects
                or "environment is not readable" in defects
                or (observed == "close_up" and planned != "close_up")
            )
            if portrait_failure:
                wider = self.wider(planned)
                repair.update({
                    "shot_type": wider,
                    "camera_angle": "eye_level",
                    "subject_scale_target": {
                        "wide": 0.14, "extreme_wide": 0.08,
                        "medium_full": 0.28, "medium": 0.36, "close_up": 0.58,
                    }.get(wider, 0.16),
                    "seed_offset": 311,
                })
                append_text(
                    repair,
                    "prompt_extra",
                    "full environment visible, figures small, action readable, "
                    "deep foreground-midground-background, no portrait",
                )
                append_text(
                    repair,
                    "negative_extra",
                    "portrait, headshot, face filling the frame, studio background, "
                    "camera-facing posed character",
                )
                append_text(repair, "reason", "pull the camera back and restore the place")

            if (
                "focal point" in defects
                or "focal_point" in defects
                or "missing" in defects
                or "action" in defects
            ):
                focal = str(shot.get("focal_point") or "")
                append_text(
                    repair,
                    "prompt_extra",
                    f"clearly show {focal or 'the planned action'}",
                )
                repair.setdefault("seed_offset", 733)
                append_text(repair, "reason", "restore the planned focal action")

            if "style" in defects or "palette" in defects or "medium" in defects:
                style_clause = ""
                if book:
                    style_clause = str(
                        ((book.get("visual_style_bible") or {}).get("prompt_clause"))
                        or ((book.get("brief") or {}).get("style_bible") or {}).get("prompt_clause")
                        or ""
                    )
                append_text(
                    repair,
                    "prompt_extra",
                    style_clause or "same storybook medium and palette",
                )
                append_text(
                    repair,
                    "negative_extra",
                    "photoreal, glossy 3d, plastic skin, beauty-filter face, stock illustration",
                )
                append_text(repair, "reason", "restore the approved visual style")

            if "anatomy" in defects or "finger" in defects or "limb" in defects or "face" in defects:
                append_text(
                    repair,
                    "negative_extra",
                    "extra fingers, extra limbs, deformed hands, broken anatomy, "
                    "distorted face, duplicate character",
                )
                repair.setdefault("seed_offset", 977)
                append_text(repair, "reason", "repair anatomy and facial structure")

            if (
                "character_count" in defects
                or "extra character" in defects
                or "duplicate character" in defects
            ):
                raw_names = []
                for source in (
                    item.get("characters"),
                    failed_item.get("characters"),
                    failure.get("expected_characters"),
                ):
                    if isinstance(source, str):
                        raw_names.append(source)
                    elif isinstance(source, list):
                        raw_names.extend(source)
                names = []
                seen_names = set()
                for value in raw_names:
                    name = str(value.get("name", "") if isinstance(value, dict) else value).strip()
                    if name and name.casefold() not in seen_names:
                        seen_names.add(name.casefold())
                        names.append(name)
                cast_clause = (
                    f"show exactly {len(names)} story characters: {', '.join(names)}; "
                    "no additional people or story animals"
                    if names
                    else "show only the planned story characters; no additional people or figures"
                )
                append_text(repair, "prompt_extra", cast_clause)
                scene_parts = []
                for page_data in (
                    book_pages.get(anchor_page) or {},
                    book_pages.get(failed_page) or {},
                ):
                    scene_text = str(
                        page_data.get("scene") or page_data.get("text") or ""
                    ).strip()
                    if scene_text and scene_text not in scene_parts:
                        scene_parts.append(scene_text)
                focal = str(shot.get("focal_point") or "").strip()
                if focal and focal not in scene_parts:
                    scene_parts.insert(0, focal)
                if scene_parts:
                    append_text(
                        repair,
                        "prompt_extra",
                        f"preserve the exact planned story action: {' | '.join(scene_parts)}",
                    )
                append_text(
                    repair,
                    "negative_extra",
                    "extra characters, duplicate people, background people, additional faces",
                )
                repair["expected_characters"] = names
                repair["seed_offset"] = max(int(repair.get("seed_offset") or 0), 1201)
                append_text(repair, "reason", "match the exact planned character count")

            if "identity" in defects:
                append_text(
                    repair,
                    "prompt_extra",
                    "use the approved reference; preserve the exact character face, hair, "
                    "age, body proportions and signature features",
                )
                append_text(
                    repair,
                    "negative_extra",
                    "wrong identity, altered face, different hairstyle, changed age, "
                    "different body proportions",
                )
                repair["seed_offset"] = max(int(repair.get("seed_offset") or 0), 1409)
                append_text(repair, "reason", "restore character identity")

            if "clothing" in defects:
                append_text(
                    repair,
                    "prompt_extra",
                    "preserve clothing and props exactly; keep each character's approved colours and outfit",
                )
                append_text(
                    repair,
                    "negative_extra",
                    "wrong outfit, costume change, missing signature clothing, altered props",
                )
                repair["seed_offset"] = max(int(repair.get("seed_offset") or 0), 1601)
                append_text(repair, "reason", "restore clothing and prop continuity")

            if "scene" in defects:
                scene_sources = [
                    book_pages.get(anchor_page) or {},
                    book_pages.get(failed_page) or {},
                ]
                scene_parts = []
                for page_data in scene_sources:
                    scene_text = str(
                        page_data.get("scene") or page_data.get("text") or ""
                    ).strip()
                    if scene_text and scene_text not in scene_parts:
                        scene_parts.append(scene_text)
                if not scene_parts:
                    focal = str(shot.get("focal_point") or "").strip()
                    if focal:
                        scene_parts.append(focal)
                if scene_parts:
                    append_text(
                        repair,
                        "prompt_extra",
                        f"depict these exact story beats across the spread: {' | '.join(scene_parts)}",
                    )
                append_text(
                    repair,
                    "negative_extra",
                    "unrelated scenery, missing story action, substituted location or event",
                )
                repair["seed_offset"] = max(int(repair.get("seed_offset") or 0), 1801)
                append_text(repair, "reason", "restore the planned story scene")

            if "composition_ok" in defects or "composition" in defects:
                planned_composition = str(
                    shot.get("composition")
                    or shot.get("foreground")
                    or ""
                ).strip()
                append_text(
                    repair,
                    "prompt_extra",
                    (
                        f"restore the planned composition exactly: {planned_composition}; "
                        "maintain clear foreground, midground and background separation"
                        if planned_composition
                        else "restore the planned composition with clear silhouettes and readable foreground, midground and background"
                    ),
                )
                append_text(
                    repair,
                    "negative_extra",
                    "unbalanced framing, cropped focal subject, blocked silhouettes, "
                    "confused foreground and background, competing focal points",
                )
                append_text(repair, "reason", "restore planned composition and scene readability")

            if "gutter_clear" in defects or "binding gutter" in defects:
                gutter_side = str(
                    item.get("gutter_side")
                    or failed_item.get("gutter_side")
                    or failure.get("gutter_side")
                    or shot.get("gutter_side")
                    or "center"
                ).strip().lower()
                if gutter_side not in {"left", "right", "center"}:
                    gutter_side = "center"
                repair["gutter_side"] = gutter_side
                gutter_description = (
                    "central fold between the two spread pages"
                    if gutter_side == "center"
                    else f"{gutter_side} binding edge"
                )
                append_text(
                    repair,
                    "prompt_extra",
                    f"keep every face, hand, word, title and focal action clear of the {gutter_description}",
                )
                append_text(
                    repair,
                    "negative_extra",
                    "face, hand, text, title or focal object intruding into the binding gutter or central fold",
                )
                append_text(repair, "reason", "protect the binding gutter and central fold")

            if "text" in defects or "clutter" in defects:
                append_text(
                    repair,
                    "negative_extra",
                    "busy pattern in the text quadrant, clutter behind the text panel, "
                    "high-contrast detail in the quiet zone",
                )
                append_text(repair, "reason", "protect the reserved text area")

            if "quality" in defects or "candidate" in defects:
                append_text(
                    repair,
                    "prompt_extra",
                    "crisp, clean, high-resolution print-ready storybook illustration, "
                    "correct full-bleed page geometry and clear focal action",
                )
                append_text(
                    repair,
                    "negative_extra",
                    "low resolution, blur, pixelation, compression artifacts, "
                    "duplicate image, incorrect aspect ratio",
                )
                repair["seed_offset"] = max(int(repair.get("seed_offset") or 0), 2003)
                append_text(repair, "reason", "recover print-quality image output")

            if "close" in defects and planned == "close_up":
                repair["shot_type"] = "close_up"
                append_text(
                    repair,
                    "prompt_extra",
                    "face and shoulders fill the frame, expressive eyes, shallow depth",
                )
            if not int(repair.get("seed_offset") or 0):
                repair["seed_offset"] = 2003

        return pages

    @staticmethod
    def write(plan: Dict[int, Dict[str, Any]], path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema": "taleforge.scene_repair_plan.v1",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "pages": {str(page): repair for page, repair in sorted(plan.items())},
        }
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return target

    @staticmethod
    def load(path: str | Path) -> Dict[Any, Dict[str, Any]]:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if "pages" in payload and isinstance(payload["pages"], dict):
            return {int(page): repair for page, repair in payload["pages"].items()}
        return {int(page): repair for page, repair in payload.items() if str(page).isdigit()}
