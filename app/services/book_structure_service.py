"""32-page picture-book structure, the way a publisher builds it.

A 24-page story does **not** fill a 32-page book. The remaining eight pages are the
front and back matter every trade picture book carries:

    p1  half-title        p2  title page      p3  copyright      p4  dedication
    p5–p28  the story (24 pages, some of them double-page spreads)
    p29 the end           p30 about the author  p31 colophon/activity  p32 final blank

The service also decides **which story pages become double-page spreads**: spreads are
expensive real estate, so they are reserved for the two emotional peaks (climax and the
final image) and never used for dialogue pages.

A spread is one narrative unit. Its two story-page texts and scene descriptions are
combined on the left page, while the right page stays pure art. This keeps every
manuscript sentence in the rendered PDF and avoids a silent content loss.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from app.services.story_director_service import StoryDirectorService

TRADE_TOTAL_PAGES = 32
TRADE_STORY_PAGES = 24
FRONT_MATTER_PAGES = 4
BACK_MATTER_PAGES = 4

FRONT_KINDS = ("half_title", "title_page", "copyright", "dedication")
BACK_KINDS = ("the_end", "about_author", "colophon", "final_blank")

COPYRIGHT_TEMPLATES = {
    "en": "Text and illustrations © {year} {author}. All rights reserved.\n"
          "First edition {year}. Printed by the publisher.\nISBN {isbn}\n"
          "No part of this book may be reproduced without written permission.",
    "de": "Text und Illustrationen © {year} {author}. Alle Rechte vorbehalten.\n"
          "Erste Auflage {year}. Gedruckt im Verlag.\nISBN {isbn}\n"
          "Kein Teil dieses Buches darf ohne schriftliche Genehmigung vervielfältigt werden.",
    "es": "Texto e ilustraciones © {year} {author}. Todos los derechos reservados.\n"
          "Primera edición {year}. Impreso por la editorial.\nISBN {isbn}\n"
          "Ninguna parte de este libro puede reproducirse sin permiso escrito.",
}
BACK_TEMPLATES = {
    "en": {"the_end": "The End", "about_author": "{author} writes picture books about small children making brave, kind choices.",
           "colophon": "Set in Andika, designed for emerging readers.\nPrinted on 118 gsm matte paper, 6 × 9 in, 300 dpi.\nIllustrations created for this edition."},
    "de": {"the_end": "Ende", "about_author": "{author} schreibt Bilderbücher über kleine Kinder, die mutige und freundliche Entscheidungen treffen.",
           "colophon": "Gesetzt in Andika, gestaltet für Leseanfänger.\nGedruckt auf 118 g/m² mattem Papier, 6 × 9 Zoll, 300 dpi.\nIllustrationen für diese Ausgabe geschaffen."},
    "es": {"the_end": "Fin", "about_author": "{author} escribe álbumes ilustrados sobre niños pequeños que toman decisiones valientes y amables.",
           "colophon": "Compuesto en Andika, diseñado para lectores principiantes.\nImpreso en papel mate de 118 g/m², 6 × 9 pulgadas, 300 dpi.\nIlustraciones creadas para esta edición."},
}


@dataclass
class BookPage:
    page: int
    kind: str                    # half_title | story | the_end | …
    page_type: str               # full_bleed | front_matter
    text: str = ""
    text_secondary: str = ""
    scene: str = ""
    spread: str = ""             # "" | "left" | "right" (physical page side)
    spread_text: bool = True     # false on the pure-art half of a spread
    beat: str = ""
    language: str = "en"
    language_secondary: str = ""
    reading_direction: str = "ltr"
    text_position: str = ""
    font_body: str = ""
    font_title: str = ""
    silent: bool = False
    source_pages: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "page": self.page, "kind": self.kind, "page_type": self.page_type,
            "text": self.text, "text_secondary": self.text_secondary, "scene": self.scene,
            "spread": self.spread, "spread_text": self.spread_text, "beat": self.beat,
            "language": self.language, "language_secondary": self.language_secondary,
            "reading_direction": self.reading_direction, "text_position": self.text_position,
            "font_body": self.font_body, "font_title": self.font_title,
            "silent": self.silent, "source_pages": self.source_pages,
        }


@dataclass
class BookStructure:
    title: str
    pages: List[BookPage] = field(default_factory=list)
    story_pages: int = 24
    spread_pairs: List[tuple] = field(default_factory=list)
    pacing: List[Dict[str, Any]] = field(default_factory=list)
    reading_direction: str = "ltr"
    silent_spread: int = 0
    warnings: List[str] = field(default_factory=list)

    @property
    def page_count(self) -> int:
        return len(self.pages)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "page_count": self.page_count,
            "story_pages": self.story_pages,
            "spread_pairs": self.spread_pairs,
            "pacing": self.pacing,
            "reading_direction": self.reading_direction,
            "silent_spread": self.silent_spread,
            "warnings": self.warnings,
            "pages": [page.to_dict() for page in self.pages],
        }


class BookStructureService:
    SPREAD_ANCHORS = (0.58, 0.92)   # relative positions inside the story arc: climax, finale

    def build(
        self,
        title: str,
        story: List[str],
        language: str = "en",
        subtitle: str = "",
        author: str = "TaleForge Studio",
        dedication: str = "",
        isbn_placeholder: str = "978-0-00-000000-0",
        year: str = "2026",
        allow_spreads: bool = True,
        story_secondary: Optional[List[str]] = None,
        language_secondary: str = "",
        beats: Optional[List[str]] = None,
        scenes: Optional[List[str]] = None,
        reading_direction: str = "ltr",
        max_spreads: int = 2,
        silent_spread: int = 0,
        text_positions: Optional[List[str]] = None,
        title_secondary: str = "",
        subtitle_secondary: str = "",
    ) -> BookStructure:
        if len(story) != TRADE_STORY_PAGES:
            raise ValueError(
                f"a trade picture book needs exactly {TRADE_STORY_PAGES} story pages, got {len(story)}"
            )
        if story_secondary is not None and len(story_secondary) != len(story):
            raise ValueError(
                f"secondary manuscript must match the primary story length "
                f"({len(story)}), got {len(story_secondary)}"
            )

        warnings: List[str] = []
        reading_direction = "rtl" if str(reading_direction).lower() == "rtl" else "ltr"
        scene_list = list(scenes or story)
        if len(scene_list) != len(story):
            raise ValueError(
                f"scene list must match the manuscript length ({len(story)}), got {len(scene_list)}"
            )
        pacing = StoryDirectorService.plan_pacing(
            beats,
            scene_list,
            story_len=len(story),
            reading_direction=reading_direction,
            story_start_page=FRONT_MATTER_PAGES + 1,
            max_spreads=max_spreads if allow_spreads else 0,
        )
        spread_starts = [row["story_index"] for row in pacing if row["spread_role"] == "start"]
        text_on_left = reading_direction == "ltr"

        pages: List[BookPage] = []
        page_no = 1

        copyright_template = COPYRIGHT_TEMPLATES.get(language, COPYRIGHT_TEMPLATES["en"])
        front_text = {
            "half_title": title,
            "title_page": f"{title}\n{subtitle}" if subtitle else title,
            "copyright": copyright_template.format(year=year, author=author, isbn=isbn_placeholder),
            "dedication": dedication or "For every small reader who leaves the gate open.",
        }
        secondary_title = title_secondary or title
        secondary_subtitle = subtitle_secondary or subtitle
        front_secondary = {}
        if language_secondary:
            secondary_copyright = COPYRIGHT_TEMPLATES.get(language_secondary, COPYRIGHT_TEMPLATES["en"])
            front_secondary = {
                "half_title": secondary_title,
                "title_page": f"{secondary_title}\n{secondary_subtitle}" if secondary_subtitle else secondary_title,
                "copyright": secondary_copyright.format(year=year, author=author, isbn=isbn_placeholder),
                "dedication": {
                    "en": "For every small reader who leaves the gate open.",
                    "de": "Für jedes kleine Kind, das das Tor ein Stück offen lässt.",
                    "es": "Para cada pequeño lector que deja la puerta un poco abierta.",
                }.get(language_secondary, "For every small reader who leaves the gate open."),
            }
        for kind in FRONT_KINDS:
            pages.append(BookPage(page=page_no, kind=kind, page_type="front_matter",
                                  text=front_text[kind],
                                  text_secondary=front_secondary.get(kind, ""),
                                  language=language, language_secondary=language_secondary,
                                  reading_direction=reading_direction))
            page_no += 1

        story_start_page = page_no
        spread_start_set = set(spread_starts)
        for index, text in enumerate(story):
            is_start = index in spread_start_set
            is_partner = index - 1 in spread_start_set
            if is_start:
                side = "left"
                carries_text = text_on_left
            elif is_partner:
                side = "right"
                carries_text = not text_on_left
            else:
                side = ""
                carries_text = True

            source_pages: List[Dict[str, Any]] = []
            if side:
                base = index if is_start else index - 1
                source_pages = [
                    {
                        "page": base + 1,
                        "text": story[base],
                        "scene": scene_list[base],
                    },
                    {
                        "page": base + 2,
                        "text": story[base + 1],
                        "scene": scene_list[base + 1],
                    },
                ]
            else:
                source_pages = [
                    {"page": index + 1, "text": story[index], "scene": scene_list[index]}
                ]
            if side and not carries_text:
                page_text = ""
                page_scene = ""
                page_secondary = ""
            elif side:
                base = index if is_start else index - 1
                page_text = f"{story[base]} {story[base + 1]}".strip()
                page_scene = f"{scene_list[base]} {scene_list[base + 1]}".strip()
                page_secondary = ""
                if story_secondary:
                    page_secondary = f"{story_secondary[base]} {story_secondary[base + 1]}".strip()
            else:
                page_text = text
                page_scene = scene_list[index]
                page_secondary = story_secondary[index] if story_secondary else ""

            beat_index = index if is_start or not side else index - 1
            pages.append(
                BookPage(
                    page=page_no, kind="story", page_type="full_bleed", text=page_text,
                    text_secondary=page_secondary,
                    scene=page_scene, spread=side, spread_text=carries_text,
                    beat=(beats[beat_index] if beats and beat_index < len(beats) else ""),
                    language=language, language_secondary=language_secondary,
                    reading_direction=reading_direction,
                    text_position=(
                        text_positions[index % len(text_positions)]
                        if text_positions else ""
                    ),
                    source_pages=source_pages,
                )
            )
            page_no += 1

        back_template = BACK_TEMPLATES.get(language, BACK_TEMPLATES["en"])
        back_text = {
            "the_end": back_template["the_end"],
            "about_author": back_template["about_author"].format(author=author),
            "colophon": back_template["colophon"],
            "final_blank": "",
        }
        back_secondary = {}
        if language_secondary:
            secondary_back = BACK_TEMPLATES.get(language_secondary, BACK_TEMPLATES["en"])
            back_secondary = {
                "the_end": secondary_back["the_end"],
                "about_author": secondary_back["about_author"].format(author=author),
                "colophon": secondary_back["colophon"],
                "final_blank": "",
            }
        for kind in BACK_KINDS:
            pages.append(BookPage(page=page_no, kind=kind, page_type="front_matter",
                                  text=back_text[kind],
                                  text_secondary=back_secondary.get(kind, ""),
                                  language=language, language_secondary=language_secondary,
                                  reading_direction=reading_direction))
            page_no += 1

        if page_no - 1 != 32:
            warnings.append(f"page count is {page_no - 1}, expected 32")

        spread_pairs = [
            (story_start_page + start, story_start_page + start + 1)
            for start in spread_starts
        ]
        silent_index = int(silent_spread or 0)
        if silent_index > 0 and spread_pairs:
            selected = spread_pairs[min(silent_index, len(spread_pairs)) - 1]
            for page in pages:
                if page.page in selected:
                    page.text = ""
                    page.text_secondary = ""
                    page.spread_text = False
                    page.silent = True

        return BookStructure(
            title=title, pages=pages, story_pages=len(story),
            spread_pairs=spread_pairs,
            pacing=pacing,
            reading_direction=reading_direction,
            silent_spread=silent_index if spread_pairs else 0,
            warnings=warnings,
        )

    @classmethod
    def _select_spread_starts(
        cls,
        beats: Optional[List[str]],
        story_len: int,
        scenes: Optional[List[str]] = None,
        reading_direction: str = "ltr",
        max_spreads: int = 2,
    ) -> List[int]:
        """Backward-compatible wrapper around the dramatic-weight selector."""
        return StoryDirectorService.select_spread_starts(
            beats,
            scenes,
            story_len=story_len,
            reading_direction=reading_direction,
            story_start_page=FRONT_MATTER_PAGES + 1,
            max_spreads=max_spreads,
        )

    @staticmethod
    def story_only(structure: BookStructure) -> List[BookPage]:
        return [page for page in structure.pages if page.kind == "story"]
