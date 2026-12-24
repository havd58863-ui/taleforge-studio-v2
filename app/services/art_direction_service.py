"""Art direction: a color script and a lighting direction for every scene.

The color script is produced *before* image generation so the palette follows
the emotional curve instead of drifting page by page. It also reserves a text
quadrant on every page; the image prompt compiler turns that into negative
space and the visual gate checks it.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_PALETTE = ["#7AAE72", "#D9E7AD", "#F5D58C", "#2E4A3A", "#FFFDF9", "#C97B63", "#6C8EBF"]
TEXT_QUADRANTS = ("bottom_left", "bottom_right", "top_left", "top_right")
BEAT_LIGHTING = {
    "hollow": "soft dappled morning light, one clear light direction, gentle shadows",
    "inciting": "bright directional light from the discovered object, warm rim light",
    "refusal": "cosy low-contrast interior light, soft amber pools, quiet shadow",
    "first_attempt": "cool side light, long shadows, wet highlights, unstable framing",
    "dark_moment": "low-key cool light, desaturated shadow, single small light source",
    "turn": "warm light returns from the companion side, soft golden bounce",
    "climax": "heroic warm key light, clear rim light, bright reflected light on the ground",
    "resolution": "full warm daylight, open shadows, saturated but gentle palette",
    "image_of_hope": "dusk backlight with one warm spark, calm deep shadows, open sky",
}
BEAT_TEMPERATURE = {
    "hollow": 2, "inciting": 3, "refusal": 2, "first_attempt": 3, "dark_moment": 2,
    "turn": 3, "climax": 4, "resolution": 4, "image_of_hope": 3,
}


class ArtDirectionService:
    def build(self, book: Dict[str, Any], output_path: Optional[str] = None) -> Dict[str, Any]:
        pages = list(book.get("pages", []))
        brief = book.get("brief", {})
        style_palette = (
            (brief.get("style_bible") or {}).get("palette")
            or book.get("style_bible", {}).get("palette")
            or DEFAULT_PALETTE
        )
        palette = list(dict.fromkeys(str(color) for color in style_palette))[:7]
        while len(palette) < 5:
            palette.append(DEFAULT_PALETTE[len(palette) % len(DEFAULT_PALETTE)])
        contract = brief.get("publisher_contract") or {}
        positions = list(contract.get("text_positions") or [])
        script_pages: List[Dict[str, Any]] = []
        curve: List[Dict[str, Any]] = []
        for index, page in enumerate(pages):
            beat = str(page.get("beat", "") or "")
            temperature = BEAT_TEMPERATURE.get(beat, 3)
            colors = self._colors_for(palette, temperature, index)
            quadrant = (
                positions[index % len(positions)]
                if positions
                else TEXT_QUADRANTS[index % len(TEXT_QUADRANTS)]
            )
            script_pages.append(
                {
                    "page": int(page.get("page", index + 1)),
                    "beat": beat,
                    "temperature": temperature,
                    "colors": colors,
                    "lighting_direction": BEAT_LIGHTING.get(
                        beat, "soft daylight, one clear light direction"
                    ),
                    "text_quadrant": quadrant,
                    "negative_space_quadrant": quadrant,
                    "silent": bool(page.get("silent")),
                }
            )
            curve.append({"page": int(page.get("page", index + 1)), "temperature": temperature})
        payload = {
            "schema": "taleforge.color_script.v1",
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "palette": palette,
            "dramatic_curve": curve,
            "pages": script_pages,
            "source": "ArtDirectionService",
        }
        if output_path:
            target = Path(output_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return payload

    @staticmethod
    def _colors_for(palette: List[str], temperature: int, index: int) -> List[str]:
        count = min(len(palette), 3 + (1 if temperature >= 4 else 0))
        start = index % max(1, len(palette))
        return [palette[(start + offset) % len(palette)] for offset in range(count)]

    @staticmethod
    def page(payload: Dict[str, Any], page: int) -> Dict[str, Any]:
        for item in payload.get("pages", []):
            if int(item.get("page", 0)) == int(page):
                return item
        return {}
