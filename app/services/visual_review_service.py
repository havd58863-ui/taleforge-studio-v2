"""Image-first visual review for character, anatomy, clothing and scene drift.

The writer model is used as a second pair of eyes after SDXL has been unloaded.
The output budget is deliberately small (1120 tokens) and the review returns a
compact JSON verdict so a failed page can be regenerated or inpainted.
"""
from __future__ import annotations

import base64
import hashlib
from io import BytesIO
import json
import math
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.services.llm_client import LLMClient, LLMError, extract_json
from PIL import Image, ImageOps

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
    "gutter_clear": "true when faces, hands, text and focal action stay clear of the binding gutter",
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
    def _as_bool(value: Any) -> Any:
        """Models sometimes return booleans as JSON strings; normalise them."""
        if isinstance(value, bool) or value is None:
            return value
        if isinstance(value, str):
            return value.strip().lower() in {"true", "yes", "1", "pass", "passed"}
        if isinstance(value, (int, float)):
            return bool(value)
        return value

    @staticmethod
    def _character_names(value: Any) -> List[str]:
        if isinstance(value, str):
            values = [value]
        elif isinstance(value, list):
            values = value
        else:
            values = []
        names: List[str] = []
        seen = set()
        for item in values:
            name = str(item.get("name", "") if isinstance(item, dict) else item).strip()
            key = name.casefold()
            if name and key not in seen:
                seen.add(key)
                names.append(name)
        return names

    @staticmethod
    def _ratio(value: Any) -> Optional[float]:
        if isinstance(value, bool):
            return None
        try:
            ratio = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return ratio if math.isfinite(ratio) and 0.0 <= ratio <= 1.0 else None

    @staticmethod
    def _reference_path(
        value: Any,
        art_root: Optional[Path] = None,
        allowed_root: Optional[Path] = None,
    ) -> Optional[Path]:
        raw = str(value or "").strip()
        if not raw:
            return None
        candidate = Path(raw).expanduser()
        root = None
        if allowed_root is not None:
            try:
                root = allowed_root.resolve(strict=True)
                if not root.is_dir():
                    return None
            except (OSError, RuntimeError):
                return None
        if candidate.is_absolute():
            choices = [candidate]
        else:
            choices = [
                *(([root / candidate]) if root is not None else []),
                Path.cwd() / candidate,
                *(([art_root.parent / candidate, art_root / candidate]) if art_root else []),
            ]
        for choice in choices:
            try:
                resolved = choice.resolve(strict=True)
                if root is not None:
                    resolved.relative_to(root)
            except (OSError, RuntimeError, ValueError):
                continue
            if resolved.is_file():
                return resolved
        return None

    @staticmethod
    def _comparison_image(reference_bytes: bytes, generated_bytes: bytes) -> bytes:
        """Build a deterministic side-by-side image for direct identity comparison."""
        with Image.open(BytesIO(reference_bytes)) as source:
            reference = source.convert("RGB")
        with Image.open(BytesIO(generated_bytes)) as source:
            generated = source.convert("RGB")

        panel_height = 1024
        aspect = generated.width / max(1, generated.height)
        panel_width = max(768, min(1536, int(round(panel_height * aspect))))
        panel_size = (panel_width, panel_height)
        gap = 32
        canvas = Image.new(
            "RGB",
            (panel_width * 2 + gap, panel_height),
            (242, 240, 234),
        )
        for source, x in ((reference, 0), (generated, panel_width + gap)):
            fitted = ImageOps.contain(source, panel_size, Image.Resampling.LANCZOS)
            left = x + (panel_width - fitted.width) // 2
            top = (panel_height - fitted.height) // 2
            canvas.paste(fitted, (left, top))

        output = BytesIO()
        canvas.save(output, format="PNG", optimize=True)
        return output.getvalue()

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
        expected_characters = self._character_names(
            page.get("expected_characters") or page.get("characters")
        )
        reference_value = page.get("reference_image_path")
        reference_path = self._reference_path(reference_value)
        if not reference_value or reference_path is None:
            return {
                "page": int(page.get("page", 0) or 0),
                "image": str(image_path),
                "passed": False,
                "skipped": False,
                "defects": [
                    "approved character reference image is required for direct visual identity review"
                ],
                "expected_characters": expected_characters,
                "expected_character_count": len(expected_characters),
                "reference_image": None,
            }
        image_layout_instruction = (
            "IMAGE INPUT LAYOUT: LEFT PANEL is the approved character reference; "
            "RIGHT PANEL is the generated story page. Compare the visible face, hair, "
            "age, body proportions, signature features, clothing, props, palette and "
            "illustration style directly between the two panels. Do not infer identity "
            "from text alone."
            if reference_path
            else "No approved reference image was supplied; do not claim direct visual identity verification."
        )
        user = (
            f"PAGE: {page.get('page')}\n"
            f"TEXT: {page.get('text', '')}\n"
            f"SCENE: {page.get('scene', '')}\n"
            f"EXPECTED CHARACTERS (exact visible cast): {', '.join(expected_characters)} "
            f"(exactly {len(expected_characters)} characters)\n"
            f"PLANNED SHOT: {json.dumps(page.get('shot_spec') or {}, ensure_ascii=False)[:1400]}\n"
            f"BINDING GUTTER: {page.get('gutter_side') or 'not applicable'}\n"
            f"APPROVED REFERENCE: {page.get('reference_image_path') or 'not supplied'}\n"
            f"ART DIRECTION: {json.dumps(prompt, ensure_ascii=False)[:1800]}\n"
            f"{image_layout_instruction}\n"
            f"REQUIRED JSON SCHEMA: {json.dumps(REVIEW_SCHEMA, ensure_ascii=False)}\n"
            "Mark passed=false for identity drift, extra fingers, broken anatomy, "
            "wrong clothing, a missing story action, or a cluttered text quadrant. "
            "Compare the observed shot size and subject scale with PLANNED SHOT; "
            "a wide/medium page that becomes a portrait is a critical failure. "
            "When BINDING GUTTER is left, right or center, set gutter_clear=false if a face, "
            "hand, text or focal action intrudes into that binding area or center fold. "
            "character_count must exactly equal the expected visible cast; reject missing, "
            "duplicated or extra story characters. Every required boolean in the schema must "
            "be present and true for the page to pass. Use at most 1120 output tokens."
        )
        resolved_image = Path(image_path).resolve(strict=True)
        image_bytes = resolved_image.read_bytes()
        reference_path = self._reference_path(page.get("reference_image_path"))
        comparison_bytes = image_bytes
        reference_bytes = b""
        if reference_path is not None:
            if reference_path == resolved_image:
                raise ValueError("approved reference and generated page must be different files")
            reference_bytes = reference_path.read_bytes()
            comparison_bytes = self._comparison_image(reference_bytes, image_bytes)
        image_b64 = base64.b64encode(comparison_bytes).decode("ascii")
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
            "focal_point_present", "style_match", "composition_ok", "gutter_clear",
        ):
            if key in payload:
                payload[key] = self._as_bool(payload[key])

        defects = payload.get("defects") or []
        if isinstance(defects, str):
            defects = [defects]
        else:
            defects = [str(item) for item in defects]
        payload["defects"] = defects
        passed = payload.get("passed") is True
        if not passed:
            defects.append("model did not affirm that the page passed")

        required_checks = [
            "identity_match", "anatomy_ok", "clothing_ok", "scene_match",
            "text_area_clear", "focal_point_present", "style_match", "composition_ok",
        ]
        severity = str(payload.get("severity") or "").strip().lower()
        if severity not in {"none", "minor", "major", "critical"}:
            defects.append("visual severity missing or invalid")
            passed = False
        elif severity in {"major", "critical"}:
            defects.append(f"critical visual severity: {severity}")
            passed = False
        elif severity == "none" and defects:
            defects.append("severity none conflicts with reported visual defects")
            passed = False
        shot = page.get("shot_spec") or {}
        shot_type = str(shot.get("shot_type", "") or "").strip().lower().replace("-", "_")
        if shot_type != "close_up":
            required_checks.append("environment_visible")
        if str(page.get("gutter_side") or "").lower() in {"left", "right", "center"}:
            required_checks.append("gutter_clear")
        for key in required_checks:
            if payload.get(key) is not True:
                reason = "missing" if key not in payload else "failed"
                defects.append(f"required visual check {key} {reason}")
                passed = False

        expected_count = len(expected_characters)
        raw_count = payload.get("character_count")
        if isinstance(raw_count, bool):
            observed_count = None
        elif isinstance(raw_count, int):
            observed_count = raw_count
        elif isinstance(raw_count, str) and raw_count.strip().isdigit():
            observed_count = int(raw_count.strip())
        else:
            observed_count = None
        if not expected_characters:
            defects.append("expected character list missing from scene manifest")
            passed = False
        elif observed_count is None:
            defects.append("character_count missing or invalid")
            passed = False
        elif observed_count != expected_count:
            defects.append(
                f"character_count mismatch: expected {expected_count}, observed {observed_count}"
            )
            passed = False

        observed = str(payload.get("observed_shot_type", "") or "").strip().lower().replace("-", "_")
        allowed_shots = {"wide", "extreme_wide", "medium_full", "medium", "close_up"}
        if observed not in allowed_shots:
            defects.append("observed_shot_type missing or invalid")
            passed = False
        payload["expected_characters"] = expected_characters
        payload["expected_character_count"] = expected_count
        payload["observed_character_count"] = observed_count
        payload["page"] = int(page.get("page", 0) or 0)
        payload["image"] = str(resolved_image)
        payload["image_sha256"] = hashlib.sha256(image_bytes).hexdigest()
        payload["reference_image"] = str(reference_path) if reference_path else None
        payload["reference_image_sha256"] = (
            hashlib.sha256(reference_bytes).hexdigest() if reference_bytes else None
        )
        payload["review_comparison_sha256"] = hashlib.sha256(comparison_bytes).hexdigest()
        payload["model"] = result.model
        payload["latency_ms"] = result.latency_ms
        payload["token_budget"] = self.max_visual_tokens
        shot = page.get("shot_spec") or {}
        shot_type = str(shot.get("shot_type", "") or "").strip().lower().replace("-", "_")
        observed = str(payload.get("observed_shot_type", "") or "").strip().lower().replace("-", "_")
        compatible = {
            "wide": {"wide", "extreme_wide"},
            "extreme_wide": {"wide", "extreme_wide"},
            "medium": {"medium", "medium_full"},
            "medium_full": {"medium", "medium_full"},
            "close_up": {"close_up", "medium"},
        }
        if shot_type and observed and observed not in compatible.get(shot_type, {shot_type}):
            passed = False
            payload["passed"] = False
            payload.setdefault("defects", []).append(
                f"shot mismatch: planned {shot_type}, observed {observed}"
            )
        if shot_type and shot_type != "close_up":
            face_ratio = self._ratio(payload.get("face_area_ratio"))
            subject_ratio = self._ratio(payload.get("subject_area_ratio"))
            target = float(shot.get("subject_scale_target", 0.16) or 0.16)
            max_face_ratio = max(0.30, target + 0.14)
            if face_ratio is None:
                defects.append("face_area_ratio missing or invalid")
                passed = False
            elif face_ratio > max_face_ratio:
                defects.append(
                    f"portrait guard: face fills {face_ratio:.0%} of a {shot_type} frame"
                )
                passed = False
            if subject_ratio is None:
                defects.append("subject_area_ratio missing or invalid")
                passed = False
            elif subject_ratio > max(0.45, target + 0.25):
                defects.append(
                    f"subject too dominant: subject_area_ratio {subject_ratio:.3f}"
                )
                passed = False
        if payload.get("style_match") is not True:
            passed = False
        if payload.get("composition_ok") is not True:
            passed = False
        payload["defects"] = list(dict.fromkeys(defects))
        payload["passed"] = bool(passed)
        return payload

    @staticmethod
    def _safe_art_file(art_root: Path, value: Any) -> Optional[Path]:
        """Resolve one scene or candidate image without leaving the project art root."""
        raw = str(value or "").strip()
        if not raw:
            return None
        try:
            root = art_root.resolve(strict=True)
            candidate = Path(raw)
            if not candidate.is_absolute():
                candidate = root / candidate
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(root)
            if not resolved.is_file():
                return None
            return resolved
        except (OSError, RuntimeError, ValueError):
            return None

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
            by_physical: Dict[int, str] = {}
            for item in items:
                filename = item.get("filename")
                if not filename:
                    continue
                safe_path = VisualReviewService._safe_art_file(art_root, filename)
                if safe_path is not None:
                    by_physical[int(item.get("physical_page") or 0)] = (
                        safe_path.relative_to(art_root.resolve()).as_posix()
                    )

            mapping: Dict[int, str] = {}
            for item in items:
                page_number = int(item.get("page") or 0)
                filename = item.get("filename")
                if not filename:
                    filename = by_physical.get(int(item.get("reuse_page") or 0))
                if page_number and filename:
                    safe_path = VisualReviewService._safe_art_file(art_root, filename)
                    if safe_path is not None:
                        mapping[page_number] = safe_path.relative_to(
                            art_root.resolve()
                        ).as_posix()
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
        manifest_path = Path(scene_manifest) if scene_manifest else None
        manifest_payload: Dict[str, Any] = {}
        if manifest_path and manifest_path.is_file():
            try:
                manifest_payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                manifest_payload = {}
        pages = list(book.get("pages", []))
        groups: Dict[str, List[Dict[str, Any]]] = {}
        reviews_by_page: Dict[int, Dict[str, Any]] = {}
        story_page_order: List[int] = []

        for index, page in enumerate(pages):
            page_number = int(page.get("page", index + 1))
            if not page.get("scene"):
                continue
            story_page_order.append(page_number)
            image = art_root / manifest_images.get(
                page_number, f"page_{page_number:03d}.png"
            )
            if not image.is_file():
                reviews_by_page[page_number] = {
                    "page": page_number,
                    "image": str(image),
                    "passed": False,
                    "skipped": False,
                    "defects": ["missing illustration"],
                    "expected_characters": self._character_names(
                        (manifest_items.get(page_number) or {}).get("characters")
                        or page.get("expected_characters")
                        or page.get("characters")
                    ),
                }
                continue
            key = str(image.resolve())
            groups.setdefault(key, []).append(
                {
                    "page_number": page_number,
                    "page": page,
                    "image": image,
                    "item": manifest_items.get(page_number) or {},
                }
            )

        for entries in groups.values():
            page_numbers = [entry["page_number"] for entry in entries]
            cast: List[str] = []
            for entry in entries:
                item = entry["item"]
                page = entry["page"]
                names = self._character_names(
                    item.get("characters")
                    or page.get("expected_characters")
                    or page.get("characters")
                )
                for name in names:
                    if name.casefold() not in {value.casefold() for value in cast}:
                        cast.append(name)

            primary = next(
                (
                    entry for entry in entries
                    if not entry["item"].get("reuse_page")
                    and entry["item"].get("shot_spec")
                ),
                entries[0],
            )
            primary_item = primary["item"]
            primary_page = primary["page"]
            shot_spec = primary_item.get("shot_spec") or primary_page.get("shot_spec") or {}
            scenes = list(dict.fromkeys(
                str(entry["page"].get("scene") or entry["item"].get("summary") or "").strip()
                for entry in entries
                if str(entry["page"].get("scene") or entry["item"].get("summary") or "").strip()
            ))
            texts = list(dict.fromkeys(
                str(entry["page"].get("text") or "").strip()
                for entry in entries if str(entry["page"].get("text") or "").strip()
            ))
            review_context = {
                **(primary_page or {}),
                "page": page_numbers[0],
                "pages": page_numbers,
                "scene": " | ".join(scenes),
                "text": " | ".join(texts),
                "shot_spec": shot_spec,
                "expected_characters": cast,
                "outer_side": primary_item.get("outer_side"),
                "gutter_side": primary_item.get("gutter_side"),
            }
            prompt = primary_item.get("spec") or primary_page.get("art_direction")
            reference_value = (
                primary_item.get("reference_image_path")
                or (prompt or {}).get("reference_image_path")
                or primary_page.get("reference_image_path")
            )
            approved_reference_root = art_root.parent / "references"
            reference_path = self._reference_path(
                reference_value,
                art_root,
                allowed_root=approved_reference_root,
            )
            if reference_path is not None:
                review_context["reference_image_path"] = str(reference_path)
            image = primary["image"]
            raw_attempts = list(primary_item.get("attempts") or [])
            candidate_entries = []
            for attempt_index, attempt_record in enumerate(raw_attempts):
                if attempt_record.get("passed") is not True:
                    continue
                candidate_value = attempt_record.get("path")
                if not candidate_value:
                    continue
                candidate_path = self._safe_art_file(art_root, candidate_value)
                if candidate_path is None:
                    continue
                try:
                    score = float(attempt_record.get("score") or 0)
                except (TypeError, ValueError, OverflowError):
                    score = 0.0
                candidate_entries.append({
                    "attempt": int(attempt_record.get("attempt") or attempt_index + 1),
                    "score": score,
                    "path": candidate_path,
                    "record": attempt_record,
                })
            if not candidate_entries and not raw_attempts:
                candidate_entries = [{"attempt": 0, "score": 0.0, "path": image}]
            candidate_entries.sort(key=lambda entry: (-entry["score"], entry["attempt"]))

            candidate_reviews = []
            group_review = None
            selected_candidate = None
            if reference_path is None:
                group_review = {
                    "page": page_numbers[0],
                    "image": str(image),
                    "passed": False,
                    "skipped": False,
                    "defects": [
                        "approved character reference image is missing; "
                        "identity cannot be visually compared"
                    ],
                    "expected_characters": cast,
                    "expected_character_count": len(cast),
                    "candidate_reviews": [],
                    "candidate_count_available": len(candidate_entries),
                    "candidate_count_reviewed": 0,
                    "reference_image": None,
                }
            review_candidates = candidate_entries if reference_path is not None else []
            for candidate in review_candidates:
                candidate_path = candidate["path"]
                try:
                    candidate_review = self.review_page(candidate_path, review_context, prompt)
                except Exception as exc:  # noqa: BLE001 - one bad candidate must not hide the rest
                    candidate_review = {
                        "page": page_numbers[0],
                        "image": str(candidate_path),
                        "passed": False,
                        "skipped": False,
                        "defects": [f"review failed: {type(exc).__name__}: {exc}"],
                        "expected_characters": cast,
                        "expected_character_count": len(cast),
                    }
                candidate_reviews.append({
                    "attempt": candidate["attempt"],
                    "score": candidate["score"],
                    "path": str(candidate_path),
                    "passed": candidate_review.get("passed") is True,
                    "defects": list(candidate_review.get("defects") or []),
                    "image_sha256": candidate_review.get("image_sha256"),
                })
                group_review = candidate_review
                if candidate_review.get("passed") is True:
                    selected_candidate = candidate_path
                    break

            selected_attempt_record = next(
                (
                    entry.get("record")
                    for entry in candidate_entries
                    if selected_candidate is not None
                    and entry["path"].resolve() == selected_candidate.resolve()
                ),
                None,
            )
            if selected_candidate is not None and selected_candidate.resolve() != image.resolve():
                image.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(selected_candidate, image)
            if group_review is None:
                group_review = {
                    "page": page_numbers[0],
                    "image": str(image),
                    "passed": False,
                    "skipped": False,
                    "defects": ["no numeric quality-passing image candidate is available"],
                    "expected_characters": cast,
                    "expected_character_count": len(cast),
                }
            group_review["image"] = str(image)
            group_review["reference_image"] = str(reference_path) if reference_path else None
            group_review["reviewed_candidate"] = (
                str(candidate_reviews[-1]["path"]) if candidate_reviews else ""
            )
            group_review["selected_candidate"] = (
                str(selected_candidate) if selected_candidate is not None else None
            )
            group_review["candidate_reviews"] = candidate_reviews
            group_review["candidate_count_available"] = len(candidate_entries)
            group_review["candidate_count_reviewed"] = len(candidate_reviews)
            if selected_candidate is None and candidate_reviews:
                combined_defects = [
                    defect
                    for candidate_review in candidate_reviews
                    for defect in candidate_review.get("defects") or []
                ]
                group_review["defects"] = list(dict.fromkeys(
                    list(group_review.get("defects") or []) + combined_defects
                ))

            for page_number in page_numbers:
                page_review = dict(group_review)
                page_review["page"] = page_number
                page_review["spread_pages"] = page_numbers
                reviews_by_page[page_number] = page_review

            if manifest_payload.get("items"):
                for manifest_item in manifest_payload["items"]:
                    try:
                        manifest_page = int(manifest_item.get("page") or 0)
                    except (TypeError, ValueError):
                        continue
                    if manifest_page in page_numbers:
                        manifest_item["visual_review_passed"] = group_review.get("passed") is True
                        manifest_item["candidate_reviews"] = candidate_reviews
                        manifest_item["selected_candidate"] = (
                            str(selected_candidate) if selected_candidate is not None else None
                        )
                        manifest_item["selected_candidate_sha256"] = group_review.get("image_sha256")
                        manifest_item["image"] = str(image)
                        for attempt_record in manifest_item.get("attempts") or []:
                            attempt_path = str(attempt_record.get("path") or "")
                            attempt_review = next(
                                (
                                    entry for entry in candidate_reviews
                                    if entry.get("path") == attempt_path
                                ),
                                None,
                            )
                            attempt_record["visual_review_passed"] = bool(
                                attempt_review and attempt_review.get("passed") is True
                            )
                            attempt_record["visual_review_defects"] = (
                                attempt_review.get("defects", []) if attempt_review else []
                            )
                            attempt_record["visual_selected"] = (
                                selected_candidate is not None
                                and attempt_path == str(selected_candidate)
                            )
                        if manifest_page == primary["page_number"] and selected_attempt_record:
                            selected_quality = dict(selected_attempt_record.get("quality") or {})
                            if selected_quality:
                                selected_quality["file"] = str(image)
                                selected_quality.setdefault("metrics", {})[
                                    "selected_candidate_path"
                                ] = str(selected_candidate)
                                manifest_item["quality"] = selected_quality
                            selected_result = dict(selected_attempt_record.get("result") or {})
                            if selected_result:
                                selected_result["path"] = str(image)
                                selected_meta = dict(selected_result.get("meta") or {})
                                selected_meta["candidate_path"] = str(selected_candidate)
                                selected_meta["selected_candidate"] = str(selected_candidate)
                                selected_result["meta"] = selected_meta
                                manifest_item["result"] = selected_result

        if manifest_path and manifest_payload.get("items"):
            manifest_path.write_text(
                json.dumps(manifest_payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        reviews = [
            reviews_by_page[page_number]
            for page_number in story_page_order
            if page_number in reviews_by_page
        ]
        failures = [review for review in reviews if review.get("passed") is False]
        expected_story_pages = len(story_page_order)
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
            target.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        return payload
