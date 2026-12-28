"""Image-first visual review for character, anatomy, clothing and scene drift.

The writer model is used as a second pair of eyes after SDXL has been unloaded.
The output budget is deliberately small (1120 tokens) and the review returns a
compact JSON verdict so a failed page can be regenerated or inpainted.
"""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.services.llm_client import LLMClient, LLMError, extract_json

REVIEW_SCHEMA = {
    "passed": "true only if the image is publication quality",
    "identity_match": "all recurring characters match their reference appearance",
    "anatomy_ok": "hands, faces, limbs and eyes are correct",
    "clothing_ok": "clothing and props stay consistent with the reference sheet",
    "scene_match": "the image shows the requested scene and action",
    "text_area_clear": "the reserved text quadrant is quiet and uncluttered",
    "face_area_ratio": "estimated fraction of the frame filled by the face/head, 0..1",
    "subject_area_ratio": "estimated fraction of the frame filled by the main subject/figures, 0..1",
    "environment_visible": "true when the scene's place, action and props are readable",
    "observed_shot_type": "extreme_wide | wide | medium_full | medium | close_up",
    "focal_point_present": "true when the planned focal point/action is visible",
    "style_match": "true when the medium, palette and line match the style bible",
    "composition_ok": "true when the framing follows the planned composition",
    "character_count": "number of recurring named characters visible",
    "severity": "none | minor | major | critical",
    "defects": ["specific, actionable defect"],
    "notes": "one short sentence",
}


class VisualReviewService:
    def __init__(self, llm: Optional[LLMClient] = None, max_visual_tokens: int = 1120) -> None:
        self.llm = llm
        self.max_visual_tokens = max(1, int(max_visual_tokens))

    @staticmethod
    def _image_b64(path: str | Path) -> str:
        return base64.b64encode(Path(path).read_bytes()).decode("ascii")

    @staticmethod
    def _as_bool(value: Any) -> Any:
        """Models sometimes return booleans as JSON strings; normalise them."""
        if isinstance(value, bool) or value is None:
            return value
        if isinstance(value, str):
            return value.strip().lower() in {"true", "yes", "1", "pass", "passed"}
        if isinstance(value, (int, float)):
            return bool(value)
        return value

    def review_page(
        self,
        image_path: str | Path,
        page: Optional[Dict[str, Any]] = None,
        prompt: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if self.llm is None or not getattr(self.llm, "available", False):
            return {
                "page": int((page or {}).get("page", 0) or 0),
                "image": str(image_path),
                "passed": None,
                "skipped": True,
                "reason": "visual reviewer is not configured",
            }
        page = page or {}
        prompt = prompt or {}
        system = (
            "You are a global picture-book art director and print production editor. "
            "Inspect the IMAGE FIRST, before the text. Be strict but constructive. "
            "Return only a compact JSON object."
        )
        user = (
            f"PAGE: {page.get('page')}\n"
            f"TEXT: {page.get('text', '')}\n"
            f"SCENE: {page.get('scene', '')}\n"
            f"PLANNED SHOT: {json.dumps(page.get('shot_spec') or {}, ensure_ascii=False)[:1400]}\n"
            f"ART DIRECTION: {json.dumps(prompt, ensure_ascii=False)[:1800]}\n"
            f"REQUIRED JSON SCHEMA: {json.dumps(REVIEW_SCHEMA, ensure_ascii=False)}\n"
            "Mark passed=false for identity drift, extra fingers, broken anatomy, "
            "wrong clothing, a missing story action, or a cluttered text quadrant. "
            "Compare the observed shot size and subject scale with PLANNED SHOT; "
            "a wide/medium page that becomes a portrait is a critical failure. "
            "Use at most 1120 output tokens."
        )
        resolved_image = Path(image_path).resolve()
        image_bytes = resolved_image.read_bytes()
        image_b64 = base64.b64encode(image_bytes).decode("ascii")
        result = self.llm.complete_vision(
            system,
            user,
            image_b64,
            max_tokens=self.max_visual_tokens,
        )
        payload = extract_json(result.text)
        if not isinstance(payload, dict):
            raise LLMError("visual reviewer did not return a JSON object")
        for key in (
            "passed", "identity_match", "anatomy_ok", "clothing_ok",
            "scene_match", "text_area_clear", "environment_visible",
            "focal_point_present", "style_match", "composition_ok",
        ):
            if key in payload:
                payload[key] = self._as_bool(payload[key])
        payload["page"] = int(page.get("page", 0) or 0)
        payload["image"] = str(resolved_image)
        payload["image_sha256"] = hashlib.sha256(image_bytes).hexdigest()
        payload["model"] = result.model
        payload["latency_ms"] = result.latency_ms
        payload["token_budget"] = self.max_visual_tokens
        shot = page.get("shot_spec") or {}
        shot_type = str(shot.get("shot_type", "") or "")
        observed = str(payload.get("observed_shot_type", "") or "").strip().lower()
        compatible = {
            "wide": {"wide", "extreme_wide"},
            "extreme_wide": {"wide", "extreme_wide"},
            "medium": {"medium", "medium_full"},
            "medium_full": {"medium", "medium_full"},
            "close_up": {"close_up", "medium"},
        }
        if shot_type and observed and observed not in compatible.get(shot_type, {shot_type}):
            payload["passed"] = False
            payload.setdefault("defects", []).append(
                f"shot mismatch: planned {shot_type}, observed {observed}"
            )
        if shot_type and shot_type != "close_up":
            try:
                face_ratio = float(payload.get("face_area_ratio", 0) or 0)
            except (TypeError, ValueError):
                face_ratio = 0.0
            limit = float(shot.get("subject_scale_target", 0.35) or 0.35)
            if face_ratio > max(0.35, limit + 0.18):
                payload["passed"] = False
                payload.setdefault("defects", []).append(
                    f"portrait guard: face fills {face_ratio:.0%} of a {shot_type} frame"
                )
            if payload.get("environment_visible") is False:
                payload["passed"] = False
                payload.setdefault("defects", []).append(
                    "portrait guard: environment/action is not readable"
                )
            if payload.get("focal_point_present") is False:
                payload["passed"] = False
                payload.setdefault("defects", []).append("planned focal point is missing")
        if payload.get("style_match") is False:
            payload["passed"] = False
            payload.setdefault("defects", []).append("visual style drifts from the style bible")
        if payload.get("composition_ok") is False:
            payload["passed"] = False
            payload.setdefault("defects", []).append("composition does not follow the shot plan")
        if not isinstance(payload.get("defects"), list):
            payload["defects"] = [str(payload.get("defects"))] if payload.get("defects") else []
        return payload

    @staticmethod
    def _manifest_images(art_root: Path, scene_manifest: Optional[str | Path]) -> Dict[int, str]:
        """Map story pages to their real art file, including wide-spread reuse."""
        candidates = [Path(scene_manifest)] if scene_manifest else []
        candidates.extend([art_root.parent / "scene_prompts.json", art_root / "scene_prompts.json"])
        for candidate in candidates:
            if not candidate.exists():
                continue
            try:
                payload = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            items = payload.get("items") or []
            by_physical = {
                int(item.get("physical_page") or 0): str(item.get("filename"))
                for item in items
                if item.get("filename") and (art_root / str(item["filename"])).exists()
            }
            mapping: Dict[int, str] = {}
            for item in items:
                page_number = int(item.get("page") or 0)
                filename = item.get("filename")
                if not filename:
                    filename = by_physical.get(int(item.get("reuse_page") or 0))
                if page_number and filename and (art_root / str(filename)).exists():
                    mapping[page_number] = str(filename)
            if mapping:
                return mapping
        return {}

    @staticmethod
    def _manifest_items(
        art_root: Path, scene_manifest: Optional[str | Path]
    ) -> Dict[int, Dict[str, Any]]:
        candidates = [Path(scene_manifest)] if scene_manifest else []
        candidates.extend([art_root.parent / "scene_prompts.json", art_root / "scene_prompts.json"])
        for candidate in candidates:
            if not candidate.exists():
                continue
            try:
                payload = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            items = {
                int(item.get("page") or 0): item
                for item in payload.get("items") or []
                if item.get("page")
            }
            if items:
                return items
        return {}

    def review_book(
        self,
        book: Dict[str, Any],
        art_dir: str | Path,
        out_path: Optional[str | Path] = None,
        scene_manifest: Optional[str | Path] = None,
    ) -> Dict[str, Any]:
        art_root = Path(art_dir)
        manifest_images = self._manifest_images(art_root, scene_manifest)
        manifest_items = self._manifest_items(art_root, scene_manifest)
        pages = list(book.get("pages", []))
        reviews: List[Dict[str, Any]] = []
        for index, page in enumerate(pages):
            page_number = int(page.get("page", index + 1))
            image = art_root / manifest_images.get(page_number, f"page_{page_number:03d}.png")
            if not image.exists():
                if not page.get("scene"):
                    continue  # front/back matter has no illustration by design
                reviews.append(
                    {
                        "page": page_number,
                        "image": str(image),
                        "passed": False,
                        "skipped": False,
                        "defects": ["missing illustration"],
                    }
                )
                continue
            try:
                item = manifest_items.get(page_number) or {}
                review_page = {
                    **(page or {}),
                    "shot_spec": item.get("shot_spec") or (page or {}).get("shot_spec") or {},
                    "scene": (page or {}).get("scene") or item.get("summary") or "",
                }
                reviews.append(self.review_page(
                    image, review_page, item.get("spec") or page.get("art_direction")
                ))
            except Exception as exc:  # noqa: BLE001 - one bad page must not hide the rest
                reviews.append(
                    {
                        "page": page_number,
                        "image": str(image),
                        "passed": False,
                        "skipped": False,
                        "defects": [f"review failed: {type(exc).__name__}: {exc}"],
                    }
                )
        failures = [review for review in reviews if review.get("passed") is False]
        expected_story_pages = sum(1 for page in pages if page.get("scene"))
        reviewed_pages = len([
            review for review in reviews if review.get("passed") is True
        ])
        complete_review = bool(expected_story_pages) and (
            len(reviews) == expected_story_pages
            and reviewed_pages == expected_story_pages
        )
        payload = {
            "schema": "taleforge.visual_review.v1",
            "pages": reviews,
            "passed": complete_review and not failures,
            "failures": failures,
            "expected_story_pages": expected_story_pages,
            "reviewed": reviewed_pages,
            "token_budget": self.max_visual_tokens,
        }
        if out_path:
            target = Path(out_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return payload
