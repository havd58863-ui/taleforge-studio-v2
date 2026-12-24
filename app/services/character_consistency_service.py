"""Character identity lock for scene generation.

A full-body character reference is right for a wide scene, a close-up reference
is right for an emotional close, and a multi-panel approval sheet is wrong as an
IP-Adapter anchor: it teaches the model to draw panels. This service chooses the
right anchor per shot, builds a clean cast composite when two characters share a
page, and emits a compact identity clause that survives the CLIP token budget.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from PIL import Image, ImageOps

from app.services.character_card_service import CharacterCardService

VIEWS = ("close", "medium", "full")
SHOT_VIEW = {
    "close_up": ("close", "medium", "full"),
    "medium": ("medium", "full", "close"),
    "medium_full": ("medium", "full", "close"),
    "wide": ("full", "medium", "close"),
    "extreme_wide": ("full", "medium", "close"),
}


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").lower()).strip("_") or "character"


def _trim(text: str, limit: int = 120) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(",", 1)[0].strip()
    return (cut or text[:limit]).rstrip(" ,;") + "…"


class CharacterConsistencyService:
    """Resolve identity anchors and compact prompts for one page at a time."""

    def build(
        self,
        book: Dict[str, Any],
        reference_manifest: Optional[Dict[str, Any]] = None,
        reference_sheet_path: Optional[str] = None,
        output_dir: Optional[str | Path] = None,
    ) -> Dict[str, Any]:
        characters = [
            CharacterCardService.normalise(item)
            for item in (book.get("characters") or book.get("idea", {}).get("characters") or [])
        ]
        manifest_characters = {
            str(item.get("slug") or _slug(item.get("name", ""))).lower(): item
            for item in (reference_manifest or {}).get("characters") or []
        }
        cards: List[Dict[str, Any]] = []
        for character in characters:
            name = str(character.get("name") or "").strip()
            slug = _slug(name)
            manifest = manifest_characters.get(slug) or manifest_characters.get(
                _slug(character.get("id", ""))
            ) or {}
            anchors = self._anchors(manifest)
            cards.append({
                "name": name,
                "slug": slug,
                "role": str(character.get("role") or ""),
                "consistency_token": str(character.get("consistency_token") or ""),
                "visual_summary": str(character.get("visual_summary") or ""),
                "hair": character.get("hair"),
                "outfit": character.get("outfit"),
                "clothing": character.get("clothing"),
                "species": character.get("species"),
                "eyes": character.get("eyes"),
                "identity_clause": self.identity_clause(character, "medium"),
                "close_clause": self.identity_clause(character, "close_up"),
                "wide_clause": self.identity_clause(character, "wide"),
                "anchors": anchors,
                "approved": bool(manifest.get("passed")),
            })
        payload = {
            "schema": "taleforge.character_consistency.v1",
            "sheet": str(reference_sheet_path or ""),
            "characters": cards,
            "rules": [
                "use the view-specific character anchor, never the multi-panel sheet, as the scene anchor",
                "one clean full-body anchor for wide shots; close anchor for emotional close-ups",
                "a cast composite is used only when two or more approved characters share the page",
                "same face, hair, outfit, palette and body proportions on every page",
            ],
        }
        if output_dir:
            payload["cast_composites"] = self._write_cast_composites(
                cards, Path(output_dir) / "cast_references"
            )
            (Path(output_dir) / "character_consistency.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        return payload

    @staticmethod
    def _anchors(manifest: Dict[str, Any]) -> Dict[str, List[str]]:
        images = manifest.get("images") or {}
        anchors: Dict[str, List[str]] = {view: [] for view in VIEWS}
        for view in VIEWS:
            for entry in images.get(view) or []:
                path = str(entry.get("path") or "")
                if entry.get("passed") and path and Path(path).exists():
                    anchors[view].append(path)
        return anchors

    @staticmethod
    def choose_reference(
        character: Dict[str, Any],
        shot_type: str,
        consistency: Dict[str, Any],
    ) -> Optional[str]:
        card = next(
            (item for item in consistency.get("characters") or []
             if item.get("name") == character.get("name")
             or item.get("slug") == _slug(character.get("name", ""))),
            None,
        )
        if not card:
            return consistency.get("sheet") or None
        anchors = card.get("anchors") or {}
        for view in SHOT_VIEW.get(shot_type, ("full", "medium", "close")):
            for path in anchors.get(view) or []:
                if Path(path).exists():
                    return path
        return consistency.get("sheet") or None

    @staticmethod
    def identity_clause(character: Dict[str, Any], shot_type: str = "medium") -> str:
        name = str(character.get("name") or "").strip()
        token = str(character.get("consistency_token") or "").strip()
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
    def resolve_page(
        self,
        book: Dict[str, Any],
        cast: Sequence[str],
        shot_type: str,
        consistency: Dict[str, Any],
        output_dir: Optional[str | Path] = None,
    ) -> Dict[str, Any]:
        by_name = {
            str(card.get("name")): card for card in consistency.get("characters") or []
        }
        selected = [by_name[name] for name in cast if name in by_name]
        if not selected:
            selected = list(consistency.get("characters") or [])[:1]
        if not selected:
            return {"path": consistency.get("sheet") or None, "kind": "sheet", "clauses": []}
        clauses = [
            self.identity_clause(self._card_character(card, book), shot_type)
            for card in selected
        ]
        if len(selected) == 1:
            card = selected[0]
            for view in SHOT_VIEW.get(shot_type, ("full", "medium", "close")):
                paths = (card.get("anchors") or {}).get(view) or []
                for path in paths:
                    if Path(path).exists():
                        return {"path": path, "kind": f"character_{view}", "clauses": clauses}
            return {"path": consistency.get("sheet") or None, "kind": "sheet", "clauses": clauses}
        composite = self._cast_composite_for(selected, shot_type, consistency, output_dir)
        if composite:
            return {"path": composite, "kind": "cast_composite", "clauses": clauses}
        return {"path": consistency.get("sheet") or None, "kind": "sheet", "clauses": clauses}

    @staticmethod
    def _card_character(card: Dict[str, Any], book: Dict[str, Any]) -> Dict[str, Any]:
        for character in book.get("characters") or []:
            if character.get("name") == card.get("name") and character.get("consistency_token"):
                return character
        return card

    def _cast_composite_for(
        self,
        cards: List[Dict[str, Any]],
        shot_type: str,
        consistency: Dict[str, Any],
        output_dir: Optional[str | Path],
    ) -> Optional[str]:
        view = "close" if shot_type == "close_up" else (
            "medium" if shot_type in ("medium", "medium_full") else "full"
        )
        paths: List[str] = []
        for card in cards:
            anchors = card.get("anchors") or {}
            choices = [*(anchors.get(view) or []), *(anchors.get("full") or []), *(anchors.get("medium") or [])]
            path = next((item for item in choices if Path(item).exists()), "")
            if path:
                paths.append(path)
        if len(paths) < 2:
            return None
        key = "__".join(_slug(card.get("name", "")) for card in cards[:3])
        if output_dir:
            target = Path(output_dir) / "cast_references" / f"{key}_{view}.png"
            if target.exists():
                return str(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            return self._compose(paths, target)
        # Compile-only runs can still describe the cast, but cannot invent a file.
        return None

    @staticmethod
    def _compose(paths: List[str], target: Path) -> str:
        cell_w, cell_h = 720, 960
        canvas = Image.new("RGB", (cell_w * len(paths), cell_h), (242, 240, 234))
        for index, path in enumerate(paths):
            with Image.open(path) as handle:
                fitted = ImageOps.contain(
                    handle.convert("RGB"), (cell_w - 48, cell_h - 48), Image.Resampling.LANCZOS
                )
            x = index * cell_w + (cell_w - fitted.width) // 2
            y = (cell_h - fitted.height) // 2
            canvas.paste(fitted, (x, y))
        canvas.save(target, format="PNG", dpi=(300, 300))
        return str(target)

    def _write_cast_composites(self, cards: List[Dict[str, Any]], folder: Path) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        for index, first in enumerate(cards):
            for second in cards[index + 1:]:
                for view in ("close", "medium", "full"):
                    path = self._cast_composite_for([first, second], {
                        "close_up" if view == "close" else view
                    }, {"characters": cards}, folder)
                    if path:
                        records.append({
                            "characters": [first["name"], second["name"]],
                            "view": view,
                            "path": path,
                        })
        return records

    @staticmethod
    def cast_composite_paths(consistency: Dict[str, Any]) -> List[str]:
        return [str(item.get("path")) for item in consistency.get("cast_composites") or [] if item.get("path")]
