"""Approved character cards: the single source for prose and illustration.

The writer owns the card, not the renderer.  A card fixes the drawable facts
(name, pronouns, colours, clothing, accessories) and is approved before any
reference image or scene prompt is compiled.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List

PRONOUNS = ("he/him", "she/her", "they/them")


def _slug(text: str) -> str:
    value = re.sub(r"[^a-zA-Z0-9]+", "_", str(text or "")).strip("_").lower()
    return value or "character"


def _pronouns(character: Dict[str, Any]) -> str:
    raw = str(character.get("pronouns", "") or "").strip().lower().replace(" ", "")
    if raw in {"he/him", "he", "him", "his"}:
        return "he/him"
    if raw in {"she/her", "she", "her", "hers"}:
        return "she/her"
    if raw in {"they/them", "they", "them", "their"}:
        return "they/them"
    visual = str(character.get("visual_summary", "") or "").lower()
    if re.search(r"\b(girl|woman|sister|mother|daughter)\b", visual):
        return "she/her"
    if re.search(r"\b(boy|man|brother|father|son)\b", visual):
        return "he/him"
    return "they/them"


def _accessories(character: Dict[str, Any]) -> List[str]:
    raw = character.get("accessories") or []
    if isinstance(raw, str):
        raw = [item.strip() for item in re.split(r"[,;]", raw) if item.strip()]
    return [str(item).strip() for item in raw if str(item).strip()]


class CharacterCardService:
    """Normalise and approve the card that the writer and artist share."""

    @classmethod
    def normalise(cls, character: Dict[str, Any]) -> Dict[str, Any]:
        name = str(character.get("name", "") or "").strip()
        visual = str(character.get("visual_summary", "") or "").strip()
        token = str(character.get("consistency_token", "") or "").strip()
        visual = visual or token or str(character.get("role", "") or "").strip() or name
        if not token and name and visual:
            token = f"[{_slug(name)}_ref: {visual}]"
        card = {
            **character,
            "name": name,
            "slug": str(character.get("slug") or _slug(name)),
            "role": str(character.get("role", "") or "character").strip(),
            "visual_summary": visual,
            "consistency_token": token,
            "pronouns": _pronouns(character),
            "accessories": _accessories(character),
        }
        card["approved"] = bool(card["name"] and card["visual_summary"] and card["pronouns"])
        return card

    @classmethod
    def approve(cls, characters: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [cls.normalise(character) for character in characters]

    @classmethod
    def from_book(cls, book: Dict[str, Any]) -> List[Dict[str, Any]]:
        characters = book.get("characters") or book.get("idea", {}).get("characters") or []
        return cls.approve(characters)

    @staticmethod
    def prompt_block(cards: Iterable[Dict[str, Any]]) -> str:
        lines = []
        for card in cards:
            accessories = ", ".join(card.get("accessories") or []) or "none"
            lines.append(
                f"- {card['name']} ({card['pronouns']}); role: {card.get('role', 'character')}; "
                f"appearance: {card['visual_summary']}; accessories: {accessories}; "
                f"consistency token: {card['consistency_token']}"
            )
        return "\n".join(lines)

    @staticmethod
    def write(path: str | Path, cards: Iterable[Dict[str, Any]]) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(list(cards), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return target

    @staticmethod
    def read(path: str | Path) -> List[Dict[str, Any]]:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(payload, list):
            raise ValueError("character_cards.json must contain a list")
        return [dict(item) for item in payload]
