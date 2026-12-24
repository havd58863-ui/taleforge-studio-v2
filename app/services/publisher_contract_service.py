"""Publisher-grade picture-book contract.

This is the contract the writer and the editor share. It is intentionally
separate from the legacy 24-story-page helper so existing books keep their
historic gate while new production runs can opt into the 32-page trade
specification (12-13 real spreads, age-banded word budgets, spread hooks,
silent spread and varied text placement).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List

TRADE_TOTAL_PAGES = 32
TRADE_STORY_PAGES = 24
FRONT_MATTER_PAGES = 4
BACK_MATTER_PAGES = 4
TARGET_SPREADS = 13
MIN_SPREADS = 12

WORD_BUDGETS = {
    "0-3": (0, 100),
    "3-5": (400, 600),
    "5-8": (600, 700),
}
TEXT_POSITIONS = ("bottom_left", "bottom_right", "top_left", "top_right")


@dataclass
class PublisherContract:
    age_band: str
    total_words: tuple
    words_per_page: tuple
    target_spreads: int = TARGET_SPREADS
    min_spreads: int = MIN_SPREADS
    silent_spread: int = 1
    dialogue_max_ratio: float = 0.40
    text_positions: List[str] = field(default_factory=list)
    spread_end_pages: List[int] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "age_band": self.age_band,
            "total_words": list(self.total_words),
            "words_per_page": list(self.words_per_page),
            "target_spreads": self.target_spreads,
            "min_spreads": self.min_spreads,
            "silent_spread": self.silent_spread,
            "dialogue_max_ratio": self.dialogue_max_ratio,
            "text_positions": list(self.text_positions),
            "spread_end_pages": list(self.spread_end_pages),
            "notes": list(self.notes),
        }

    @property
    def total_min(self) -> int:
        return int(self.total_words[0])

    @property
    def total_max(self) -> int:
        return int(self.total_words[1])


class PublisherContractService:
    """Build and validate the publisher contract for a new book."""

    @staticmethod
    def age_band_for(age_min: int, age_max: int) -> str:
        if int(age_max) <= 3:
            return "0-3"
        if int(age_min) >= 5:
            return "5-8"
        if int(age_min) >= 3 and int(age_max) <= 5:
            return "3-5"
        return "5-8"

    def build(
        self,
        age_min: int = 3,
        age_max: int = 5,
        *,
        story_pages: int = TRADE_STORY_PAGES,
        target_spreads: int = TARGET_SPREADS,
        silent_spread: int = 1,
    ) -> PublisherContract:
        band = self.age_band_for(age_min, age_max)
        total = WORD_BUDGETS[band]
        low = max(1, math.ceil(total[0] / max(1, story_pages)))
        high = max(low, math.floor(total[1] / max(1, story_pages)))
        positions = [TEXT_POSITIONS[index % len(TEXT_POSITIONS)] for index in range(story_pages)]
        spread_ends = [
            min(story_pages, start + 1)
            for start in range(2, story_pages + 1, 2)
        ]
        return PublisherContract(
            age_band=band,
            total_words=total,
            words_per_page=(low, high),
            target_spreads=target_spreads,
            silent_spread=max(0, min(story_pages, int(silent_spread))),
            text_positions=positions,
            spread_end_pages=spread_ends,
            notes=[
                f"{TRADE_TOTAL_PAGES} pages = {FRONT_MATTER_PAGES} front + {story_pages} story + {BACK_MATTER_PAGES} back",
                f"{MIN_SPREADS}-{TARGET_SPREADS} real facing-page spreads",
                f"total word budget {total[0]}-{total[1]} for ages {band}",
                "one fully wordless spread is required",
                "text placement rotates across the four safe quadrants",
            ],
        )

    @staticmethod
    def _content_words(text: str) -> set:
        return {
            word
            for word in __import__("re").findall(r"[a-zA-Z']+", (text or "").lower())
            if len(word) > 3
        }

    def validate(
        self,
        pages: List[Dict[str, Any]],
        contract: PublisherContract,
        require_silent: bool = True,
    ) -> List[Dict[str, Any]]:
        """Return publisher findings; empty means the contract is satisfied."""
        findings: List[Dict[str, Any]] = []
        total_words = sum(len(str(page.get("text", "")).split()) for page in pages)
        if not (contract.total_min <= total_words <= contract.total_max):
            findings.append(
                {
                    "code": "publisher_word_budget",
                    "severity": "critical",
                    "message": (
                        f"total {total_words} words; publisher budget is "
                        f"{contract.total_min}-{contract.total_max} for ages {contract.age_band}"
                    ),
                }
            )

        silent_pages = [
            int(page.get("page", index + 1))
            for index, page in enumerate(pages)
            if not str(page.get("text", "")).strip()
        ]
        if require_silent and len(silent_pages) < 1:
            findings.append(
                {
                    "code": "silent_spread_missing",
                    "severity": "critical",
                    "message": "at least one fully wordless spread is required",
                }
            )

        dialogue_pages = sum(
            1 for page in pages if '"' in str(page.get("text", "")) or "\u201c" in str(page.get("text", ""))
        )
        if pages and dialogue_pages / len(pages) > contract.dialogue_max_ratio:
            findings.append(
                {
                    "code": "dialogue_economy",
                    "severity": "critical",
                    "message": (
                        f"dialogue on {dialogue_pages}/{len(pages)} pages; "
                        f"keep it under {contract.dialogue_max_ratio:.0%}"
                    ),
                }
            )

        for end_page in contract.spread_end_pages:
            if end_page > len(pages):
                continue
            text = str(pages[end_page - 1].get("text", "")).strip()
            if not text:
                continue
            if not text.endswith(("?", "!")) and not any(
                cue in text.lower() for cue in ("but", "then", "until", "when", "suddenly", "yet")
            ):
                findings.append(
                    {
                        "code": "spread_end_hook",
                        "severity": "warning",
                        "page": end_page,
                        "message": "spread ends flat; add a concrete page-turn hook",
                    }
                )

        for page in pages:
            text = str(page.get("text", "")).strip()
            scene = str(page.get("scene", "")).strip()
            overlap = self._content_words(text) & self._content_words(scene)
            if len(overlap) >= 4:
                findings.append(
                    {
                        "code": "text_describes_art",
                        "severity": "warning",
                        "page": int(page.get("page", 0)),
                        "message": "text repeats what the illustration already shows",
                    }
                )
        return findings
