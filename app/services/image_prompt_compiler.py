"""Image prompt compiler — one scene in, engine-ready prompts out.

A single sentence per scene is never enough for professional illustration. This compiler
combines four sources into a deterministic prompt set:

1. the **scene** (action, camera, lighting, mood) from `prompt_service`
2. the **character consistency tokens** from the story bible (same face every page)
3. the **style bible** from the Story Director (palette, line, texture, faces)
4. the **engine dialect** — SDXL/Flux tag syntax or DALL·E natural language, with the
   CLIP 77-token ceiling respected for SDXL-family models

Engines: ``sdxl``, ``flux``, ``midjourney``, ``dalle3``, ``generic``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

ENGINES = ("sdxl", "flux", "midjourney", "dalle3", "generic")

# حماية المنطقة الآمنة: الرسم يغطي الصفحة كاملة، لكن لا شيء مهم قرب حدّ القص.
SAFE_AREA_DIRECTIVE = (
    "centred composition, subject fully inside the central safe area with generous margins, "
    "quiet empty space along the bottom for a text panel, no important detail near the edges"
)

QUADRANT_LABELS = {
    "bottom_left": "lower-left", "bottom_right": "lower-right",
    "top_left": "upper-left", "top_right": "upper-right",
    "top": "upper", "bottom": "lower", "left": "left", "right": "right",
}


def safe_area_directive(quadrant: Optional[str] = None, spread: bool = False) -> str:
    label = QUADRANT_LABELS.get(str(quadrant or ""), "bottom")
    gutter = (
        " keep the centre gutter clear: no faces, hands, key objects or lettering at the fold,"
        if spread else ""
    )
    return (
        "centred composition, subject fully inside the central safe area with generous margins, "
        f"quiet empty space in the {label} quadrant for a text panel,{gutter} "
        "no important detail near the edges"
    )


NEGATIVE_BASE = (
    "cropped subject, subject touching the edges, important detail near the trim, "
    "text, letters, watermark, signature, logo, frame, border, cropped head, cut hands, "
    "extra fingers, extra limbs, deformed anatomy, blurry face, dead eyes, plastic skin, "
    "glossy 3d render, airbrushed 3d doll, waxy skin, hyperreal portrait, photoreal child, "
    "smooth digital painting, beauty-filter face, doll-like eyes, blank studio background, "
    "full-frame face portrait, headshot filling the page, harsh flash, oversaturated, "
    "cluttered background, scary imagery, weapons, blood"
)

SAFETY_SUFFIX = {
    "sdxl": "children's book illustration, safe for children, gentle, warm, print quality",
    "flux": "premium children's picture book illustration, soft light, print quality",
    "midjourney": "children's picture book illustration, warm, gentle, print quality",
    "dalle3": "A gentle, age-appropriate children's picture-book illustration.",
    "generic": "children's book illustration, print quality",
}


@dataclass
class CompiledPrompt:
    engine: str
    positive: str
    negative: str
    aspect_ratio: str
    width_px: int
    height_px: int
    tokens_estimate: int
    truncated: bool = False
    notes: List[str] = field(default_factory=list)
    reference_image_path: Optional[str] = None
    seed: Optional[int] = None
    identity_method: str = "prompt_only"
    reference_strength: float = 0.75
    ip_adapter_scale: Optional[float] = None
    trigger_words: List[str] = field(default_factory=list)
    negative_space_quadrant: str = ""
    spread: bool = False
    gutter_safe: bool = False
    shot_type: str = ""
    camera_angle: str = ""
    subject_scale_target: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "engine": self.engine,
            "positive": self.positive,
            "negative": self.negative,
            "aspect_ratio": self.aspect_ratio,
            "width_px": self.width_px,
            "height_px": self.height_px,
            "tokens_estimate": self.tokens_estimate,
            "truncated": self.truncated,
            "notes": self.notes,
            "reference_image_path": self.reference_image_path,
            "seed": self.seed,
            "identity_method": self.identity_method,
            "reference_strength": self.reference_strength,
            "ip_adapter_scale": self.ip_adapter_scale,
            "trigger_words": self.trigger_words,
            "negative_space_quadrant": self.negative_space_quadrant,
            "spread": self.spread,
            "gutter_safe": self.gutter_safe,
            "shot_type": self.shot_type,
            "camera_angle": self.camera_angle,
            "subject_scale_target": self.subject_scale_target,
        }


class ImagePromptCompiler:
    CLIP_TOKEN_BUDGET = 75  # 77 minus BOS/EOS

    def __init__(self, lessons: Optional[Dict[str, Any]] = None) -> None:
        self.lessons = lessons or {}

    def _lesson_guidance(self) -> str:
        rules = self.lessons.get("visual_failure_rules") or []
        if not rules:
            return ""
        labels = ", ".join(
            f"{item.get('code')} x{item.get('count', 0)}"
            for item in rules[:5]
            if isinstance(item, dict) and item.get("code")
        )
        return f"avoid recurring visual defects: {labels}" if labels else ""

    def compile(
        self,
        scene: Dict[str, Any],
        style_bible: Optional[Dict[str, Any]] = None,
        characters: Optional[List[Dict[str, Any]]] = None,
        engine: str = "sdxl",
        width_px: int = 2588,
        height_px: int = 2625,
        aspect_ratio: Optional[str] = None,
        reference_image_path: Optional[str] = None,
        seed: Optional[int] = None,
        identity_method: str = "auto",
        reference_strength: float = 0.75,
        ip_adapter_scale: Optional[float] = None,
        trigger_words: Optional[List[str]] = None,
        spread: bool = False,
        identity_clauses: Optional[List[str]] = None,
        style_clause: Optional[str] = None,
    ) -> CompiledPrompt:
        engine = (engine or "sdxl").lower()
        if engine not in ENGINES:
            engine = "generic"
        style_bible = style_bible or {}
        characters = characters or []
        notes: List[str] = []

        shot = scene.get("shot_spec") or {}
        shot_type = str(scene.get("shot_type") or shot.get("shot_type") or "")
        camera_angle = str(scene.get("camera_angle") or shot.get("camera_angle") or "")
        expression = str(scene.get("expression_and_pose") or shot.get("expression_and_pose") or "")
        subject_limit = shot.get("subject_area_ratio") or shot.get("subject_scale_target")
        summary = self._compact_summary(str(scene.get("summary", "")).strip(), 10)
        shot_directive = self._shot_directive(scene, shot, shot_type, camera_angle)
        focal = str(scene.get("focal_point") or shot.get("focal_point") or "").strip()
        staging = ", ".join(
            part for part in [
                f"foreground: {scene.get('foreground') or shot.get('foreground')}" if (scene.get("foreground") or shot.get("foreground")) else "",
                f"midground: {scene.get('midground') or shot.get('midground')}" if (scene.get("midground") or shot.get("midground")) else "",
                f"background: {scene.get('background') or shot.get('background')}" if (scene.get("background") or shot.get("background")) else "",
            ] if part
        )
        gutter_side = str(scene.get("gutter_side") or "").strip().lower()
        gutter_directive = {
            "left": "keep faces, hands and essential action clear of the left binding gutter",
            "right": "keep faces, hands and essential action clear of the right binding gutter",
        }.get(gutter_side, "")
        subject = ", ".join(
            part for part in [
                summary,
                shot_directive,
                "centre gutter clear" if spread else "",
                gutter_directive,
            ] if part
        )
        staging_text = ", ".join(
            part for part in [
                f"focal point {focal}" if focal else "",
                staging,
                expression,
                str(shot.get("prompt_extra") or ""),
            ] if part
        )
        composition_text = str(scene.get("composition") or shot.get("composition") or "")
        camera = str(scene.get("camera", scene.get("camera_angle", "three_quarter")))
        lighting = str(scene.get("lighting", "soft_daylight"))
        mood = str(scene.get("mood", "warm_and_curious"))
        palette = scene.get("palette") or style_bible.get("palette") or []
        if isinstance(palette, str):
            palette = [p.strip() for p in palette.split(",") if p.strip()]

        clauses = list(identity_clauses or [])
        if not clauses:
            clauses = [self.character_identity(character) for character in characters]
        clauses = [item for item in clauses if item]
        identity_text = "identity: " + " | ".join(clauses) if clauses else ""
        triggers = [str(word).strip() for word in (trigger_words or []) if str(word).strip()]
        trigger_text = "lora triggers: " + ", ".join(dict.fromkeys(triggers)) if triggers else ""
        lesson_text = self._lesson_guidance()
        style_text = str(
            style_clause
            or scene.get("style_clause")
            or style_bible.get("prompt_clause")
            or ""
        ).strip()
        if not style_text:
            style_text = ", ".join(
                str(style_bible.get(key, ""))
                for key in ("line", "texture", "lighting", "faces")
                if style_bible.get(key)
            )

        ratio = aspect_ratio or self._ratio(width_px, height_px)
        directive = safe_area_directive(scene.get("negative_space_quadrant"), spread=spread)
        negative = NEGATIVE_BASE
        if scene.get("negative_space_quadrant"):
            negative += ", clutter in the reserved text area, busy pattern behind the text panel"
        if spread:
            negative += ", important detail on the centre fold, face or hands at the gutter"
        elif gutter_side in {"left", "right"}:
            negative += f", faces, hands, text, or focal action inside the {gutter_side} binding gutter"
        if shot_type and shot_type != "close_up":
            negative += ", full-frame face, headshot, portrait filling the page, empty studio background, camera-facing pose"
        elif shot_type == "close_up":
            negative += ", wide landscape, full body, tiny face, empty studio background"
        avoid = shot.get("avoid") or scene.get("avoid") or []
        if avoid:
            negative += ", " + ", ".join(str(item) for item in avoid)
        negative += ", white barcode box, white rectangle, white text panel, border, frame"
        if shot.get("negative_extra"):
            negative += ", " + str(shot["negative_extra"])
        if engine == "dalle3":
            negative = ""  # DALL-E has no negative prompt; folded into the instruction

        if engine in ("sdxl", "flux", "generic"):
            segments = [
                subject,
                identity_text,
                trigger_text,
                style_text,
                composition_text,
                staging_text,
                lesson_text,
                f"palette {', '.join(palette)}" if palette else "",
                f"{camera_angle.replace('_', ' ') or camera}, {lighting.replace('_', ' ')}, {mood.replace('_', ' ')}",
                SAFETY_SUFFIX[engine],
                directive,
            ]
            positive = ", ".join(s for s in segments if s)
            if engine == "sdxl":
                positive, truncated = self._fit_clip_segments(
                    [s for s in segments if s],
                    priority=[subject, identity_text, trigger_text, style_text, lesson_text],
                )
            else:
                truncated = False
            if truncated:
                notes.append("prompt trimmed to the 77-token CLIP window (SDXL); scene and cast kept first")
            if directive.split(",")[0] not in positive:
                notes.append("safe-area directive trimmed for SDXL — crop to the safe area in post")
        elif engine == "midjourney":
            positive = (
                f"{subject}, {identity_text}, {trigger_text}, {style_text}, {directive} "
                f"--ar {ratio} --style raw --stylize 250 --no {NEGATIVE_BASE}"
            )
            truncated = False
            if clauses:
                notes.append("Midjourney has no character reference in text; use --cref with a reference sheet")
        else:  # dalle3 natural language
            positive = (
                f"{SAFETY_SUFFIX['dalle3']} {subject}. "
                f"Characters: {identity_text or 'none'}. "
                f"Style: {style_text or 'soft watercolour, gentle linework'}. "
                f"Palette: {', '.join(palette) or 'warm, gentle'}. "
                f"Camera: {camera_angle.replace('_', ' ') or camera}; lighting: {lighting.replace('_', ' ')}; mood: {mood.replace('_', ' ')}. "
                "Place the subject inside the planned frame with generous margins, keep all important "
                "elements well inside the page, and leave quiet space for the text panel. "
                "No text, no lettering, no logos, no watermark anywhere in the image. "
                "Keep the scene gentle and appropriate for very young children."
            )
            truncated = False

        return CompiledPrompt(
            engine=engine,
            positive=positive,
            negative=negative,
            aspect_ratio=ratio,
            width_px=width_px,
            height_px=height_px,
            tokens_estimate=self._tokens(positive),
            truncated=truncated,
            notes=notes,
            reference_image_path=reference_image_path,
            seed=seed,
            identity_method=identity_method or "auto",
            reference_strength=reference_strength,
            ip_adapter_scale=ip_adapter_scale,
            trigger_words=list(dict.fromkeys(triggers)),
            negative_space_quadrant=str(scene.get("negative_space_quadrant", "") or ""),
            spread=bool(spread),
            gutter_safe=bool(spread),
            shot_type=shot_type,
            camera_angle=camera_angle,
            subject_scale_target=(
                float(subject_limit) if isinstance(subject_limit, (int, float)) else None
            ),
        )

    @staticmethod
    def _compact_summary(text: str, max_words: int = 14) -> str:
        words = str(text or "").split()
        if len(words) <= max_words:
            return str(text or "").strip()
        return " ".join(words[:max_words]).rstrip(" ,;.") + "..."

    @staticmethod
    def _shot_directive(
        scene: Dict[str, Any],
        shot: Dict[str, Any],
        shot_type: str,
        camera_angle: str,
    ) -> str:
        if not shot_type:
            camera = str(scene.get("camera", "")).lower()
            shot_type = "close_up" if "close" in camera else (
                "wide" if "wide" in camera else "medium_full" if "dynamic" in camera else "medium"
            )
        base = {
            "extreme_wide": "extreme wide shot, environment dominant",
            "wide": "wide shot, environment readable, figures small",
            "medium_full": "medium-full shot, full bodies and action",
            "medium": "medium shot, waist-up interaction",
            "close_up": "close-up, face fills frame, shallow depth",
        }.get(shot_type, "wide shot, environment readable")
        parts = [base]
        lens = str(shot.get("lens") or "")
        if lens:
            parts.append(lens)
        if camera_angle:
            parts.append(camera_angle.replace("_", " "))
        return ", ".join(parts)

    @staticmethod
    def character_identity(character: Dict[str, Any]) -> str:
        """Short identity string that survives CLIP without erasing the scene.

        The image reference carries the detailed face; the text only needs the
        trigger token and the two or three attributes that prevent drift.
        """
        import re

        name = str(character.get("name", "") or "").strip()
        token = str(character.get("consistency_token", "") or "").strip()
        token_id = ""
        match = re.search(r"\[([^\]:]+)(?::|\])", token)
        if match:
            token_id = match.group(1).strip()
        bits: List[str] = []
        for key in ("hair", "outfit", "clothing", "species", "eyes"):
            value = character.get(key)
            if isinstance(value, list):
                value = ", ".join(str(item) for item in value if str(item).strip())
            if value:
                bits.append(str(value).strip())
        if not bits:
            visual = str(
                character.get("visual_summary")
                or character.get("appearance")
                or character.get("visual_attributes")
                or ""
            ).strip()
            bits = [part.strip() for part in visual.split(",") if part.strip()]
        flat: List[str] = []
        for bit in bits:
            flat.extend(part.strip() for part in str(bit).split(",") if part.strip())
        bits = list(dict.fromkeys(flat))[:3]
        identifier = f"[{token_id}]" if token_id else name
        return f"{identifier} {', '.join(bits)}".strip()

    def compile_reference_sheet(
        self,
        characters: List[Dict[str, Any]],
        style_bible: Optional[Dict[str, Any]] = None,
        engine: str = "sdxl",
        width_px: int = 2048,
        height_px: int = 2048,
        seed: Optional[int] = None,
        trigger_words: Optional[List[str]] = None,
    ) -> CompiledPrompt:
        """Build the mandatory character/style sheet used as the identity anchor."""
        engine = (engine or "sdxl").lower()
        style_bible = style_bible or {}
        cast = [self.character_reference(character) for character in characters]
        cast = [item for item in cast if item]
        if not cast:
            raise ValueError("a reference sheet requires at least one character")
        triggers = [str(word).strip() for word in (trigger_words or []) if str(word).strip()]
        trigger_text = "lora triggers: " + ", ".join(dict.fromkeys(triggers)) if triggers else ""
        style_text = ", ".join(
            str(style_bible.get(key, ""))
            for key in ("line", "texture", "lighting", "faces")
            if style_bible.get(key)
        )
        palette = style_bible.get("palette") or []
        if isinstance(palette, str):
            palette = [p.strip() for p in palette.split(",") if p.strip()]
        subject = (
            "Character and style reference sheet, full-body front view, three-quarter view, "
            "side view, neutral pose, plain light background, colour palette swatches. "
            + " | ".join(cast)
        )
        segments = [
            trigger_text,
            subject,
            style_text,
            f"palette {', '.join(palette)}" if palette else "",
            "same face, same outfit, same proportions on every view, model-sheet layout, "
            "clean linework, print-ready children's book illustration",
        ]
        positive = ", ".join(segment for segment in segments if segment)
        if engine == "sdxl":
            positive, _ = self._fit_clip_segments(
                [segment for segment in segments if segment], priority=[trigger_text, subject]
            )
        negative = (
            NEGATIVE_BASE + ", different face, different outfit, inconsistent proportions, "
            "merged characters, labels, captions, grid lines"
        )
        if engine == "dalle3":
            negative = ""
        return CompiledPrompt(
            engine=engine,
            positive=positive,
            negative=negative,
            aspect_ratio=self._ratio(width_px, height_px),
            width_px=width_px,
            height_px=height_px,
            tokens_estimate=self._tokens(positive),
            notes=["reference sheet must be generated before any scene"],
            seed=seed,
            identity_method="reference_sheet",
            trigger_words=list(dict.fromkeys(triggers)),
        )

    def compile_character_view(
        self,
        character: Dict[str, Any],
        style_bible: Optional[Dict[str, Any]] = None,
        view: str = "close",
        variant: str = "neutral",
        engine: str = "sdxl",
        width_px: int = 2048,
        height_px: int = 2048,
        seed: Optional[int] = None,
        trigger_words: Optional[List[str]] = None,
        reference_image_path: Optional[str] = None,
    ) -> CompiledPrompt:
        """Build one professional character-reference view (close, medium, full)."""
        engine = (engine or "sdxl").lower()
        style_bible = style_bible or {}
        identity = self.character_reference(character)
        if not identity:
            raise ValueError("a character reference requires a name or visual summary")
        directives = {
            "close": (
                "extreme close-up, head and shoulders, soft diffused studio light, "
                "plain seamless light grey background, no props"
            ),
            "medium": (
                "waist-up portrait, head and torso only, soft even diffused studio lighting, "
                "plain seamless light grey background, no props"
            ),
            "full": (
                "full body character reference, entire body visible, soft even diffused studio lighting, "
                "plain seamless light grey background, no props"
            ),
        }
        view_text = directives.get(view, directives["close"])
        variant_text = "" if variant in ("", "neutral") else variant
        style_text = ", ".join(
            str(style_bible.get(key, ""))
            for key in ("line", "texture", "lighting", "faces")
            if style_bible.get(key)
        )
        palette = style_bible.get("palette") or []
        if isinstance(palette, str):
            palette = [part.strip() for part in palette.split(",") if part.strip()]
        triggers = [str(word).strip() for word in (trigger_words or []) if str(word).strip()]
        trigger_text = "lora triggers: " + ", ".join(dict.fromkeys(triggers)) if triggers else ""
        segments = [
            trigger_text,
            identity,
            view_text,
            variant_text,
            style_text,
            f"palette {', '.join(palette)}" if palette else "",
            "same face, same outfit, same proportions, soft even diffused studio lighting, "
            "plain seamless light grey background, warm off-white fabric highlights, "
            "soft midtone fur and fabric, not pure black, no harsh black shadows, "
            "no blown highlights, print-ready children's book illustration",
        ]
        positive = ", ".join(segment for segment in segments if segment)
        if engine == "sdxl":
            positive, _ = self._fit_clip_segments(
                [segment for segment in segments if segment],
                priority=[trigger_text, identity, view_text],
            )
        negative = (
            NEGATIVE_BASE + ", different face, different outfit, inconsistent proportions, "
            "multiple characters, cropped head, cropped feet, labels, captions, grid lines, "
            "patterned background, wallpaper, room, furniture, props, pure white background, "
            "pure white clothing, pure white polka dots, clipped white highlights, "
            "harsh black shadows, crushed shadows, blown highlights, dark background, "
            "black background, silhouette, pure black fur"
        )
        if engine == "dalle3":
            negative = ""
        return CompiledPrompt(
            engine=engine,
            positive=positive,
            negative=negative,
            aspect_ratio=self._ratio(width_px, height_px),
            width_px=width_px,
            height_px=height_px,
            tokens_estimate=self._tokens(positive),
            notes=[f"character reference view: {view}"],
            reference_image_path=reference_image_path,
            seed=seed,
            identity_method="character_reference",
            trigger_words=list(dict.fromkeys(triggers)),
        )


    @staticmethod
    def character_reference(character: Dict[str, Any]) -> str:
        """Return the stable identity string for one character.

        The token is kept verbatim; visual attributes are appended so a model still
        sees the face/outfit even when it ignores the bracket token.
        """
        name = str(character.get("name", "")).strip()
        role = str(character.get("role", "")).strip()
        token = str(character.get("consistency_token", "")).strip()
        visual = str(
            character.get("visual_summary")
            or character.get("appearance")
            or character.get("visual_attributes")
            or ""
        ).strip()
        extras = []
        token_text = f"{token} {visual}".lower()
        for key in ("hair", "eyes", "outfit", "clothing", "age", "species", "markings", "accessories"):
            value = character.get(key)
            if isinstance(value, list):
                value = ", ".join(str(item).strip() for item in value if str(item).strip())
            if value and str(value).strip().lower() not in token_text:
                extras.append(f"{key}: {value}")
        parts = [part for part in (name, role, token, visual, *extras) if part]
        # Keep order stable and remove duplicate text (e.g. token already contains visual).
        deduped: List[str] = []
        seen = set()
        for part in parts:
            normalized = part.strip("[] ").lower()
            if normalized and normalized not in seen:
                deduped.append(part)
                seen.add(normalized)
        return "; ".join(deduped)

    # ------------------------------------------------------------------ utils
    @staticmethod
    def _tokens(text: str) -> int:
        # CLIP splits punctuation and bracket tokens too; a words-only estimate
        # undercounts long identity prompts and lets SDXL silently truncate them.
        pieces = re.findall(r"\w+|[^\s\w]", text, flags=re.UNICODE)
        return int(len(pieces) * 1.4)

    def _fit_clip(self, text: str) -> tuple:
        if self._tokens(text) <= self.CLIP_TOKEN_BUDGET:
            return text, False
        parts = [p.strip() for p in text.split(",") if p.strip()]
        kept: List[str] = []
        for part in parts:
            candidate = ", ".join(kept + [part])
            if self._tokens(candidate) > self.CLIP_TOKEN_BUDGET:
                break
            kept.append(part)
        return ", ".join(kept), True

    def _fit_clip_segments(self, segments: List[str], priority: Optional[List[str]] = None) -> tuple:
        """Trim to the CLIP budget while keeping identity and subject first."""
        full = ", ".join(segment for segment in segments if segment)
        if self._tokens(full) <= self.CLIP_TOKEN_BUDGET:
            return full, False
        priority = [segment for segment in (priority or []) if segment]
        ordered = priority + [segment for segment in segments if segment not in priority]
        kept: List[str] = []
        for segment in ordered:
            candidate = ", ".join(kept + [segment])
            if self._tokens(candidate) <= self.CLIP_TOKEN_BUDGET:
                kept.append(segment)
                continue
            if segment not in priority:
                break
            partial = self._trim_segment(segment, kept)
            if partial:
                kept.append(partial)
        return ", ".join(kept), True

    def _trim_segment(self, segment: str, kept: List[str]) -> str:
        """Keep the start of a priority segment instead of dropping it whole."""
        chunks = [chunk.strip() for chunk in segment.replace(";", ",").split(",") if chunk.strip()]
        chosen: List[str] = []
        for chunk in chunks:
            candidate = ", ".join(kept + [", ".join(chosen + [chunk])])
            if self._tokens(candidate) > self.CLIP_TOKEN_BUDGET:
                break
            chosen.append(chunk)
        if chosen:
            return ", ".join(chosen)
        words = segment.split()
        for word in words:
            candidate = ", ".join(kept + [" ".join(chosen + [word])])
            if self._tokens(candidate) > self.CLIP_TOKEN_BUDGET:
                break
            chosen.append(word)
        return " ".join(chosen)

    @staticmethod
    def _ratio(width: int, height: int) -> str:
        from math import gcd

        divisor = gcd(width, height) or 1
        return f"{width // divisor}:{height // divisor}"
