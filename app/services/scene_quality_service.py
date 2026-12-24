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
        pages: Dict[int, Dict[str, Any]] = {}
        for failure in review.get("failures") or []:
            page = int(failure.get("page") or 0)
            if not page:
                continue
            item = items.get(page) or {}
            shot = item.get("shot_spec") or failure.get("shot_spec") or {}
            planned = str(shot.get("shot_type") or "wide")
            observed = str(failure.get("observed_shot_type") or "").lower()
            defects = " ".join(str(item) for item in failure.get("defects") or []).lower()
            repair: Dict[str, Any] = {
                "reason": "visual review",
                "defects": failure.get("defects") or [],
            }

            portrait_failure = (
                "portrait" in defects or "shot mismatch" in defects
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
                    "prompt_extra": (
                        "full environment visible, figures small, action readable, "
                        "deep foreground-midground-background, no portrait"
                    ),
                    "negative_extra": (
                        "portrait, headshot, face filling the frame, studio background, "
                        "camera-facing posed character"
                    ),
                    "avoid": ["portrait", "headshot", "full-frame face"],
                    "seed_offset": 311,
                    "reason": "portrait/shot mismatch: pull the camera back and restore the place",
                })
            if "focal point" in defects or "missing" in defects or "action" in defects:
                focal = str(shot.get("focal_point") or "")
                repair["prompt_extra"] = (
                    f"{repair.get('prompt_extra', '')}; clearly show {focal or 'the planned action'}"
                ).strip("; ")
                repair.setdefault("seed_offset", 733)
                repair["reason"] = repair.get("reason", "") + "; restore the planned focal action"
            if "style" in defects or "palette" in defects or "medium" in defects:
                style_clause = ""
                if book:
                    style_clause = str(
                        ((book.get("visual_style_bible") or {}).get("prompt_clause"))
                        or ((book.get("brief") or {}).get("style_bible") or {}).get("prompt_clause")
                        or ""
                    )
                repair["prompt_extra"] = (
                    f"{repair.get('prompt_extra', '')}; {style_clause or 'same storybook medium and palette'}"
                ).strip("; ")
                repair["negative_extra"] = (
                    f"{repair.get('negative_extra', '')}; photoreal, glossy 3d, plastic skin, "
                    "beauty-filter face, stock illustration"
                ).strip("; ")
            if "anatomy" in defects or "finger" in defects or "limb" in defects or "face" in defects:
                repair["negative_extra"] = (
                    f"{repair.get('negative_extra', '')}; extra fingers, extra limbs, deformed hands, "
                    "broken anatomy, distorted face, duplicate character"
                ).strip("; ")
                repair.setdefault("seed_offset", 977)
            if "text" in defects or "clutter" in defects:
                repair["negative_extra"] = (
                    f"{repair.get('negative_extra', '')}; busy pattern in the text quadrant, "
                    "clutter behind the text panel, high-contrast detail in the quiet zone"
                ).strip("; ")
            if "close" in defects and planned == "close_up":
                repair["shot_type"] = "close_up"
                repair["prompt_extra"] = (
                    f"{repair.get('prompt_extra', '')}; face and shoulders fill the frame, "
                    "expressive eyes, shallow depth"
                ).strip("; ")
            pages[page] = repair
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
