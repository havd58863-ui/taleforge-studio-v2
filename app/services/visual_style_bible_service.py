"""One visual style bible per book, shared by every page.

A production book must not drift between pages. This service chooses one
curated preset, turns the brief into an explicit style contract, and exposes a
short prompt clause plus validation rules. The same object is persisted as
``visual_style_bible.json`` and referenced by the art gate.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.services.style_presets import (
    STYLE_PRESETS,
    choose_style_preset,
    forbidden_style_terms,
    style_bible_for,
)

DEFAULT_MEDIUM = (
    "hand-painted children's picture-book illustration, watercolour and gouache "
    "on cold-press paper, visible paper grain, soft graphite line, flat colour "
    "with gentle gradients"
)
DEFAULT_COMPOSITION = (
    "cinematic picture-book framing, clear foreground/midground/background, "
    "one focal point per page, generous negative space for text, no text in art"
)
DEFAULT_PERSPECTIVE = (
    "child-height eye level by default; use a low angle for wonder, a high angle "
    "for vulnerability, and a wide lens only when the place is the subject"
)
DEFAULT_CONSISTENCY = (
    "same character faces, hair, outfits, proportions and palette on every page; "
    "same drawing medium and line weight; do not redesign a character between pages"
)
REQUIRED_KEYS = (
    "schema", "style_preset", "label", "medium", "line", "texture", "lighting",
    "faces", "palette", "composition_rules", "perspective_rules",
    "consistency_rules", "forbidden_terms", "prompt_clause", "fingerprint",
)


class VisualStyleBibleService:
    """Build and validate the book-level visual contract."""

    def build(self, book: Dict[str, Any]) -> Dict[str, Any]:
        brief = book.get("brief") or {}
        base = dict(brief.get("style_bible") or book.get("style_bible") or {})
        preset_name = str(base.get("style_preset") or "").strip()
        if preset_name not in STYLE_PRESETS:
            preset_name = choose_style_preset(
                str(brief.get("age_band") or "4-8"),
                str(book.get("mood") or brief.get("logline") or ""),
                book.get("idea") or book,
            )
        preset = STYLE_PRESETS[preset_name]
        merged = style_bible_for(preset_name, base)
        palette = list(dict.fromkeys(str(item) for item in (merged.get("palette") or preset["palette"])))
        while len(palette) < 5:
            palette.append(preset["palette"][len(palette) % len(preset["palette"])])
        palette = palette[:7]
        medium = str(merged.get("medium") or base.get("medium") or DEFAULT_MEDIUM)
        line = str(merged.get("line") or preset.get("line") or "")
        texture = str(merged.get("texture") or preset.get("texture") or "")
        lighting = str(merged.get("lighting") or preset.get("lighting") or "")
        faces = str(merged.get("faces") or preset.get("faces") or "")
        composition = str(merged.get("composition") or DEFAULT_COMPOSITION)
        perspective = str(merged.get("perspective") or DEFAULT_PERSPECTIVE)
        consistency = str(merged.get("consistency") or DEFAULT_CONSISTENCY)
        prompt_clause = self._prompt_clause(medium, line, texture, faces, palette)
        payload: Dict[str, Any] = {
            "schema": "taleforge.visual_style_bible.v1",
            "style_preset": preset_name,
            "label": preset["label"],
            "medium": medium,
            "line": line,
            "texture": texture,
            "lighting": lighting,
            "faces": faces,
            "palette": palette,
            "palette_roles": self._palette_roles(palette),
            "character_proportions": str(
                merged.get("character_proportions")
                or "child proportions, rounded head, simple hands, sturdy body, no adult model proportions"
            ),
            "clothing": str(
                merged.get("clothing")
                or "one fixed outfit per character, same colours and silhouette on every page"
            ),
            "environment": str(
                merged.get("environment")
                or "painted story world with layered depth; place and props stay consistent"
            ),
            "detail_level": str(
                merged.get("detail_level")
                or "selective detail: rich focal area, quiet secondary areas, no busy texture behind text"
            ),
            "composition_rules": self._composition_rules(composition),
            "perspective_rules": self._perspective_rules(perspective),
            "color_script_rules": [
                "palette follows the emotional beat, not page-by-page novelty",
                "one warm key and one cool support colour per page",
                "keep the reserved text quadrant quiet and low-contrast",
            ],
            "consistency_rules": [item.strip() for item in consistency.split(";") if item.strip()],
            "forbidden_terms": list(dict.fromkeys([*forbidden_style_terms(), *[
                "photoreal", "glossy 3d", "plastic skin", "beauty filter",
                "stock photo", "airbrushed", "video game render", "vector clean",
            ]])),
            "reference_prompt": (
                f"{preset['label']}; {medium}; {line}; {texture}; {faces}; "
                f"palette {', '.join(palette)}"
            ),
            "prompt_clause": prompt_clause,
            "font_body": merged.get("font_body") or preset.get("font_body"),
            "font_title": merged.get("font_title") or preset.get("font_title"),
            "max_sentences_per_page": int(merged.get("max_sentences_per_page") or 4),
            "age_band": str(brief.get("age_band") or "4-8"),
            "mood": str(book.get("mood") or brief.get("logline") or ""),
        }
        payload["fingerprint"] = self.fingerprint(payload)
        return payload

    def attach(self, book: Dict[str, Any]) -> Dict[str, Any]:
        """Write the style bible into the brief so every later stage sees one contract."""
        bible = self.build(book)
        brief = book.setdefault("brief", {})
        current = dict(brief.get("style_bible") or {})
        current.update({
            key: bible[key]
            for key in ("style_preset", "label", "medium", "line", "texture", "lighting",
                        "faces", "palette", "prompt_clause", "fingerprint")
        })
        brief["style_bible"] = current
        book["visual_style_bible"] = bible
        return bible

    def write(self, book: Dict[str, Any], output_path: str | Path) -> Dict[str, Any]:
        bible = self.attach(book)
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(bible, ensure_ascii=False, indent=2), encoding="utf-8")
        return bible

    @staticmethod
    def validate(bible: Optional[Dict[str, Any]]) -> List[str]:
        if not isinstance(bible, dict):
            return ["visual style bible is missing"]
        problems = [f"missing {key}" for key in REQUIRED_KEYS if not bible.get(key)]
        if len(bible.get("palette") or []) < 5:
            problems.append("palette needs at least five colours")
        if len(str(bible.get("prompt_clause") or "")) > 220:
            problems.append("prompt_clause is too long for an SDXL prompt")
        return problems

    @staticmethod
    def fingerprint(bible: Dict[str, Any]) -> str:
        keys = ("style_preset", "medium", "line", "texture", "lighting", "faces", "palette",
                "character_proportions", "clothing", "environment", "detail_level")
        raw = "|".join(str(bible.get(key)) for key in keys).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:16]

    @staticmethod
    def _prompt_clause(medium: str, line: str, texture: str, faces: str, palette: List[str]) -> str:
        # Keep this around 12 CLIP tokens; the full bible is for humans and gates.
        medium_short = "soft watercolour and gouache, paper grain"
        if "oil" in medium.lower() or "pastel" in medium.lower():
            medium_short = "matte oil-pastel, handmade paper"
        elif "pencil" in medium.lower():
            medium_short = "colored-pencil, soft pastel"
        elif "ink" in medium.lower():
            medium_short = "sepia ink, watercolour wash"
        line_short = "graphite line" if "graphite" in line.lower() else "hand-drawn line"
        face_short = "round faces" if "round" in faces.lower() else "expressive faces"
        return f"{medium_short}, {line_short}, {face_short}"

    @staticmethod
    def _palette_roles(palette: List[str]) -> Dict[str, str]:
        roles = ("key", "support", "light", "shadow", "paper", "accent", "detail")
        return {role: palette[index] for index, role in enumerate(roles) if index < len(palette)}

    @staticmethod
    def _composition_rules(composition: str) -> List[str]:
        return [
            composition,
            "one clear focal point; no competing faces or props",
            "faces and key objects stay off the gutter and trim",
            "reserved text quadrant stays quiet and uncluttered",
            "environment remains readable in every non-close shot",
        ]

    @staticmethod
    def _perspective_rules(perspective: str) -> List[str]:
        return [
            perspective,
            "use a bird's-eye only for maps, scale or vulnerability",
            "use a wide lens only for landscape/establishing pages",
            "close-ups use a longer lens and shallow depth of field",
            "never force a portrait when the page is an event in a place",
        ]
