"""Check that a page's prose and its illustration cue describe the same moment.

The check is deliberately conservative: it only blocks clear contradictions
(indoor vs outdoor, night vs day, contradictory weather, a missing character).
Everything softer is recorded as a warning so a good page is never discarded
for a single word choice.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List

INDOOR_CUES = {
    "attic", "bedroom", "cellar", "classroom", "cottage", "hall", "house",
    "kitchen", "library", "room", "shop", "tent", "window", "indoors",
}
OUTDOOR_CUES = {
    "beach", "bridge", "field", "forest", "garden", "hill", "meadow",
    "mountain", "ocean", "park", "path", "river", "sea", "sky", "street",
    "valley", "village", "woods", "outdoors", "yard",
}
NIGHT_CUES = {"night", "midnight", "moon", "moonlight", "stars", "starlight", "dark"}
DAY_CUES = {"dawn", "daylight", "morning", "noon", "sun", "sunlight", "sunrise", "day"}
WEATHER_CUES = {
    "rain": {"rain", "rainy", "storm", "stormy", "drizzle"},
    "snow": {"snow", "snowy", "blizzard"},
    "fog": {"fog", "foggy", "mist", "misty"},
    "sun": {"sunny", "sunshine", "clear", "dry"},
}
ACTION_CUES = {
    "walks", "runs", "steps", "lifts", "opens", "closes", "holds", "reaches",
    "looks", "turns", "listens", "climbs", "crosses", "finds", "carries",
    "sits", "stands", "waits", "follows", "points", "waves", "hides", "peeks",
    "pushes", "pulls", "counts", "paints", "sings", "hums", "breathes",
}


@dataclass
class AlignmentFinding:
    code: str
    severity: str
    message: str
    page: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "page": self.page,
        }


class SceneAlignmentService:
    """Deterministic prose/scene consistency check used before SDXL."""

    @staticmethod
    def _words(text: str) -> set:
        return set(re.findall(r"[a-zà-ÿ0-9']+", (text or "").lower()))

    def check_page(
        self,
        page: Dict[str, Any],
        characters: Iterable[Dict[str, Any]] = (),
        central_object: str = "",
    ) -> List[AlignmentFinding]:
        number = int(page.get("page", 0) or 0)
        text = str(page.get("text", "") or "")
        scene = str(page.get("scene", "") or "")
        findings: List[AlignmentFinding] = []
        if not scene or len(scene.split()) < 5:
            findings.append(AlignmentFinding(
                "scene_too_thin", "error",
                "scene cue is missing or too thin to illustrate", number,
            ))
            return findings

        text_words = self._words(text)
        scene_words = self._words(scene)
        text_indoor = text_words & INDOOR_CUES
        text_outdoor = text_words & OUTDOOR_CUES
        scene_indoor = scene_words & INDOOR_CUES
        scene_outdoor = scene_words & OUTDOOR_CUES
        if (text_indoor and scene_outdoor and not scene_indoor) or (
            text_outdoor and scene_indoor and not scene_outdoor
        ):
            findings.append(AlignmentFinding(
                "setting_conflict", "error",
                "the paragraph and scene disagree about indoor/outdoor setting", number,
            ))

        text_night = text_words & NIGHT_CUES
        text_day = text_words & DAY_CUES
        scene_night = scene_words & NIGHT_CUES
        scene_day = scene_words & DAY_CUES
        if text_night and scene_day and not scene_night:
            findings.append(AlignmentFinding(
                "time_conflict", "error",
                "the paragraph says night/dark while the scene says daylight", number,
            ))
        elif text_day and scene_night and not scene_day:
            findings.append(AlignmentFinding(
                "time_conflict", "error",
                "the paragraph says daylight while the scene says night", number,
            ))

        for weather, cues in WEATHER_CUES.items():
            if text_words & cues:
                opposite = {
                    "rain": WEATHER_CUES["sun"],
                    "snow": WEATHER_CUES["sun"],
                    "fog": WEATHER_CUES["sun"],
                    "sun": WEATHER_CUES["rain"] | WEATHER_CUES["snow"] | WEATHER_CUES["fog"],
                }[weather]
                if scene_words & opposite:
                    findings.append(AlignmentFinding(
                        "weather_conflict", "error",
                        f"the paragraph says {weather} while the scene shows the opposite weather",
                        number,
                    ))

        names = [
            str(character.get("name", "") or "").strip()
            for character in characters
            if str(character.get("name", "") or "").strip()
        ]
        if names and text:
            text_names = [name for name in names if name.lower() in text.lower()]
            scene_names = [name for name in names if name.lower() in scene.lower()]
            if text_names and not scene_names:
                findings.append(AlignmentFinding(
                    "scene_missing_character", "warning",
                    f"scene cue does not name the character(s) in the paragraph: {', '.join(text_names)}",
                    number,
                ))
            unregistered = [
                token for token in re.findall(r"\b[A-Z][a-z]{2,}\b", scene)
                if token not in names and token not in {"The", "Then", "When", "She", "He", "It", "A"}
            ]
            if unregistered and not any(name.lower() in scene.lower() for name in names):
                findings.append(AlignmentFinding(
                    "scene_unregistered_character", "warning",
                    f"scene cue names an unregistered character: {', '.join(sorted(set(unregistered))[:4])}",
                    number,
                ))

        object_words = self._words(central_object)
        if object_words and any(word in text_words for word in object_words):
            if not any(word in scene_words for word in object_words):
                findings.append(AlignmentFinding(
                    "scene_missing_central_object", "warning",
                    f"scene cue omits the central object '{central_object}'",
                    number,
                ))

        if not (scene_words & ACTION_CUES) and not re.search(r"\b(?:in|on|at|near|beside|under|above|through)\b", scene.lower()):
            findings.append(AlignmentFinding(
                "scene_missing_action", "warning",
                "scene cue has no readable action or spatial relation", number,
            ))
        return findings

    def check_book(
        self,
        pages: Iterable[Dict[str, Any]],
        characters: Iterable[Dict[str, Any]] = (),
        central_object: str = "",
    ) -> Dict[str, Any]:
        findings: List[Dict[str, Any]] = []
        for page in pages:
            findings.extend(
                finding.to_dict()
                for finding in self.check_page(page, characters, central_object)
            )
        blocking = [finding for finding in findings if finding["severity"] == "error"]
        return {
            "passed": not blocking,
            "blocking": blocking,
            "warnings": [finding for finding in findings if finding["severity"] == "warning"],
            "findings": findings,
        }
