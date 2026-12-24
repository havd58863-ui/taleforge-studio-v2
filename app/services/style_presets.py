"""Curated publication styles for picture-book art direction.

A book gets one preset, never a page-by-page mix. The preset supplies the
painterly language, the palette discipline and the typographic pairing; the
story mood only chooses which preset is appropriate.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable

STYLE_PRESETS: Dict[str, Dict[str, Any]] = {
    "warm_watercolor_gouache": {
        "label": "Warm Watercolor & Gouache on Cold-Press Paper",
        "line": "soft graphite and warm ink linework, gently tapered, never black or digital",
        "texture": "cold-press watercolor paper grain, translucent gouache washes, visible brush edges",
        "lighting": "soft golden or moonlit light with one clear direction and gentle paper bloom",
        "faces": "hand-painted round faces, warm cheeks, expressive eyes, tiny asymmetries",
        "palette": ["#D9A441", "#F2D7A0", "#8FAF8B", "#3F5D54", "#B86B4B", "#F7EEDC", "#6E8FB0"],
        "references": "mid-century European picture books; painted, not rendered",
        "font_body": "lora",
        "font_title": "fraunces",
        "moods": ("bedtime", "warm", "gentle", "cosy", "night", "dream", "love"),
    },
    "storybook_ink_watercolor": {
        "label": "Storybook Ink & Textured Watercolor with Atmospheric Depth",
        "line": "confident sepia ink line, loose hatching, no vector-clean outlines",
        "texture": "layered watercolor washes, granulation, dry-brush edges and paper tooth",
        "lighting": "rich atmospheric depth, cool shadows and a warm directional key",
        "faces": "lively hand-drawn faces with readable silhouettes and honest expressions",
        "palette": ["#2F4858", "#7AAE72", "#D9E7AD", "#F5D58C", "#C97B63", "#FFFDF9", "#6C8EBF"],
        "references": "classic adventure picture books and travel sketchbooks",
        "font_body": "nunito",
        "font_title": "baloo2",
        "moods": ("adventure", "explore", "journey", "quest", "brave", "forest", "magic"),
    },
    "colored_pencil_pastel": {
        "label": "Expressive Colored-Pencil & Soft Pastel Editorial Illustration",
        "line": "visible colored-pencil strokes, soft pastel smudges, lively editorial gesture",
        "texture": "toothy drawing paper, layered pencil grain, soft chalk highlights",
        "lighting": "bright everyday light, soft bounce, playful cast shadows",
        "faces": "comic, expressive faces with eyebrows and small gestures doing the acting",
        "palette": ["#E76F51", "#F4A261", "#E9C46A", "#2A9D8F", "#264653", "#F6F1E7", "#8AB17D"],
        "references": "contemporary children's magazine and everyday-family picture books",
        "font_body": "andika",
        "font_title": "fredoka",
        "moods": ("funny", "humour", "humor", "playful", "silly", "family", "friends", "school"),
    },
    "oil_pastel_papercut": {
        "label": "Hand-Painted Matte Oil-Pastel & Layered Paper-Cut Texture",
        "line": "soft oil-pastel contours and clean paper-cut silhouettes, no glossy rendering",
        "texture": "matte oil pastel, layered handmade paper, subtle fibre and deckled edges",
        "lighting": "moonlit or forest light with luminous layered depth",
        "faces": "simple painted faces, rounded forms, expressive posture over facial detail",
        "palette": ["#355C4A", "#7FA37A", "#D8C99B", "#E3A857", "#8C5A3C", "#F2E8D5", "#4C6B8A"],
        "references": "nature picture books, paper-cut animation, matte painterly surfaces",
        "font_body": "literata",
        "font_title": "playpen",
        "moods": ("nature", "magic", "wonder", "seasons", "animals", "forest", "myth"),
    },
}

STYLE_ALIASES = {
    "storybook_whimsical": "storybook_ink_watercolor",
    "soft_nature_storybook": "oil_pastel_papercut",
    "fairytale_royal": "warm_watercolor_gouache",
}


def choose_style_preset(
    age_band: str = "4-8",
    mood_text: str = "",
    idea: Dict[str, Any] | None = None,
) -> str:
    """Choose one preset from the story's emotional register, never per page."""
    text = " ".join(
        [
            str(mood_text or ""),
            " ".join(str((idea or {}).get(key, "")) for key in ("setting", "world", "premise", "title")),
        ]
    ).lower()
    scores = {key: 0 for key in STYLE_PRESETS}
    for key, preset in STYLE_PRESETS.items():
        scores[key] = sum(1 for mood in preset["moods"] if mood in text)
    if age_band in ("0-3", "2-5", "3-5"):
        scores["warm_watercolor_gouache"] += 2
        scores["colored_pencil_pastel"] += 1
    best = max(scores, key=scores.get)
    if scores[best] == 0:
        return "storybook_ink_watercolor" if age_band >= "4-8" else "warm_watercolor_gouache"
    return best


def style_bible_for(preset: str, base: Dict[str, Any] | None = None) -> Dict[str, Any]:
    data = dict(STYLE_PRESETS.get(preset) or STYLE_PRESETS["storybook_ink_watercolor"])
    if base:
        data.update({key: value for key, value in base.items() if value})
    data["style_preset"] = preset
    return data


def forbidden_style_terms() -> Iterable[str]:
    return (
        "glossy 3d render", "airbrushed 3d doll", "plastic skin", "waxy skin",
        "hyperreal portrait", "photoreal child", "smooth digital painting",
        "generic ai portrait", "beauty-filter face", "doll-like eyes",
    )
