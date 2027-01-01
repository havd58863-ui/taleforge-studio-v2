"""Original story-idea generation and viability scoring."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, asdict
from typing import Any, Dict, List, Optional

from app.services.llm_client import LLMClient, LLMError, extract_json


@dataclass
class StoryIdea:
    title: str
    premise: str
    genre: str
    target_age_min: int
    target_age_max: int
    setting: str
    world: str
    central_conflict: str
    emotional_core: str
    lesson_value: str
    originality_score: float = 0.0
    market_score: float = 0.0
    visual_score: float = 0.0
    novelty_score: float = 0.0
    refrain: str = ""
    central_object: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# Weights must sum to 1.0 — otherwise the weighted average can exceed 100 and
# every idea clamps to a perfect score (which makes ranking meaningless).
WEIGHTS = {
    "originality_score": 0.40,
    "market_score": 0.30,
    "visual_score": 0.15,
    "novelty_score": 0.15,
}
WEIGHT_TOTAL = sum(WEIGHTS.values())

# Theme/setting signals act as bounded bonuses, never as the bulk of the score.
MAX_THEME_BONUS = 15.0
MAX_SETTING_BONUS = 5.0
QUALITY_SHARE = 0.80

# Commercial signals used by a premium children's-book catalogue.
THEME_SIGNALS = {
    "kindness": 18,
    "friendship": 18,
    "courage": 16,
    "bravery": 16,
    "curiosity": 12,
    "belonging": 12,
    "empathy": 14,
    "patience": 10,
    "listening": 10,
    "family": 12,
}
SETTING_SIGNALS = {"forest": 8, "magic": 10, "ocean": 8, "river": 7, "castle": 7, "mountain": 6}


TEMPLATE_CHARACTER_NAMES = {"cardboard", "barnaby", "clementine", "leo", "luna", "pip"}


class IdeaService:
    """Scores concepts on originality, market fit, visual potential and novelty."""

    def score_idea(self, idea: StoryIdea) -> Dict[str, Any]:
        haystack = " ".join(
            [idea.setting, idea.world, idea.lesson_value, idea.emotional_core, idea.premise]
        ).lower()

        theme_points = sum(points for key, points in THEME_SIGNALS.items() if key in haystack)
        setting_points = sum(points for key, points in SETTING_SIGNALS.items() if key in haystack)

        weighted = sum(getattr(idea, field) * weight for field, weight in WEIGHTS.items())
        quality = weighted / WEIGHT_TOTAL  # 0-100, never above 100

        theme_bonus = min(MAX_THEME_BONUS, theme_points * 0.5)
        setting_bonus = min(MAX_SETTING_BONUS, setting_points * 0.4)

        score = round(min(100.0, quality * QUALITY_SHARE + theme_bonus + setting_bonus), 2)

        if score >= 85:
            recommendation = "Strong concept — green-light for production"
        elif score >= 75:
            recommendation = "Viable with refinement"
        else:
            recommendation = "Needs rework before production"

        return {
            "total_score": score,
            "is_viable": score >= 75.0,
            "recommendation": recommendation,
            "breakdown": {
                "quality": round(quality, 2),
                "theme_points": theme_points,
                "theme_bonus": round(theme_bonus, 2),
                "setting_points": setting_points,
                "setting_bonus": round(setting_bonus, 2),
            },
        }

    def generate_candidates(self) -> List[StoryIdea]:
        return [
            StoryIdea(
                title="Luna and the Lantern Forest",
                premise="A curious child learns that courage is choosing kindness even when she is afraid.",
                genre="fantasy",
                target_age_min=4,
                target_age_max=8,
                setting="Whispering forest at dawn",
                world="A magical forest where lanterns bloom like tiny stars",
                central_conflict="Luna must find her friend before dawn fades and the forest closes its secret paths",
                emotional_core="Bravery, empathy, belonging",
                lesson_value="True courage is choosing kindness even when fear is strong",
                originality_score=86,
                market_score=88,
                visual_score=90,
                novelty_score=82,
            ),
            StoryIdea(
                title="Mila and the River of Lost Wishes",
                premise="A shy girl discovers the power of listening before speaking.",
                genre="fantasy",
                target_age_min=5,
                target_age_max=9,
                setting="River valley under moonlight",
                world="The river carries forgotten wishes and reveals hidden truths",
                central_conflict="Mila must return a wish before dawn destroys it forever",
                emotional_core="Listening, patience, trust",
                lesson_value="Sometimes the gentlest answer heals the most",
                originality_score=84,
                market_score=81,
                visual_score=89,
                novelty_score=80,
            ),
        ]

    def ranked_candidates(self) -> List[Dict[str, Any]]:
        out = []
        for idea in self.generate_candidates():
            out.append({"idea": idea.to_dict(), "score": self.score_idea(idea)})
        return sorted(out, key=lambda item: item["score"]["total_score"], reverse=True)

    @staticmethod
    def _slug(text: str) -> str:
        keep = [char.lower() if char.isalnum() else "_" for char in str(text)]
        return "".join(keep).strip("_")[:50] or "character"

    @staticmethod
    def _title_tokens(text: str) -> set:
        generic = {
            "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with",
            "new", "little", "big", "my", "his", "her", "book", "story",
        }
        return {
            token for token in re.findall(r"[a-z0-9]+", str(text).lower())
            if token not in generic and len(token) > 2
        }

    @classmethod
    def _title_too_similar(cls, title: str, existing_titles: List[str]) -> Optional[str]:
        wanted = cls._title_tokens(title)
        if not wanted:
            return None
        for existing in existing_titles:
            other = cls._title_tokens(existing)
            if not other:
                continue
            shared = wanted & other
            if len(shared) >= 2:
                return existing
            if shared and (len(wanted) <= 3 or len(other) <= 3):
                return existing
            jaccard = len(shared) / len(wanted | other)
            if jaccard >= 0.45:
                return existing
        return None

    def _normalise_idea(
        self,
        payload: Dict[str, Any],
        opportunity: Dict[str, Any],
        age_min: int,
        age_max: int,
        language: str,
    ) -> Dict[str, Any]:
        title = str(payload.get("title", "") or "").strip()
        premise = str(payload.get("premise", "") or "").strip()
        setting = str(payload.get("setting", "") or "").strip()
        world = str(payload.get("world", "") or "").strip()
        conflict = str(payload.get("central_conflict", "") or "").strip()
        if not all((title, premise, setting, world, conflict)):
            raise ValueError("idea is missing title, premise, setting, world or central_conflict")
        characters = payload.get("characters") or []
        if not isinstance(characters, list) or len(characters) < 2:
            raise ValueError("idea needs at least two characters")
        normalised_characters: List[Dict[str, Any]] = []
        for character in characters[:4]:
            if not isinstance(character, dict):
                continue
            name = str(character.get("name", "") or "").strip()
            role = str(character.get("role", "") or "companion").strip()
            visual = str(
                character.get("visual_summary")
                or character.get("appearance")
                or character.get("description")
                or ""
            ).strip()
            if not name or not visual:
                continue
            token = str(character.get("consistency_token") or "").strip()
            if not token:
                token = f"[{self._slug(name)}_ref: {visual}]"
            normalised_characters.append(
                {
                    "name": name,
                    "role": role,
                    "visual_summary": visual,
                    "consistency_token": token,
                    "pronouns": str(character.get("pronouns") or "they/them").strip(),
                    "accessories": character.get("accessories") or [],
                }
            )
        if len(normalised_characters) < 2:
            raise ValueError("idea needs two characters with names and visual descriptions")
        return {
            "title": title,
            "premise": premise,
            "setting": setting,
            "world": world,
            "central_conflict": conflict,
            "emotional_core": str(payload.get("emotional_core", "") or ""),
            "lesson_value": str(payload.get("lesson_value", "") or ""),
            "genre": str(payload.get("genre", "fantasy") or "fantasy"),
            "narrative_form": str(payload.get("narrative_form", "") or "").strip(),
            "narrative_form_source": "generated" if str(payload.get("narrative_form", "") or "").strip() else "auto",
            "narrative_intent": str(payload.get("narrative_intent", "") or "").strip(),
            "refrain": str(payload.get("refrain", "") or "").strip(),
            "central_object": str(payload.get("central_object", "") or "").strip(),
            "age_min": int(payload.get("age_min", age_min) or age_min),
            "age_max": int(payload.get("age_max", age_max) or age_max),
            "language": str(payload.get("language", language) or language),
            "characters": normalised_characters,
            "market_opportunity": opportunity,
        }

    def generate_with_llm(
        self,
        llm: LLMClient,
        opportunity: Dict[str, Any],
        existing_titles: Optional[List[str]] = None,
        existing_characters: Optional[List[str]] = None,
        *,
        age_min: int = 3,
        age_max: int = 5,
        language: str = "en",
        attempts: int = 3,
        forbidden_niches: Optional[List[str]] = None,
        forbidden_refrains: Optional[List[str]] = None,
        candidate_count: int = 3,
        lessons: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Ask the locked writer model for several ideas and keep the most distinct."""
        if not getattr(llm, "available", False):
            raise LLMError("idea generation requires a live Ollama writer")
        existing_titles = existing_titles or []
        existing_characters = existing_characters or []
        forbidden_niches = forbidden_niches or []
        forbidden_refrains = forbidden_refrains or []
        gaps = opportunity.get("gaps") or []
        selected_gap = opportunity.get("selected_gap") or (gaps[0] if gaps else {})
        system = (
            "You are a senior children's picture-book concept editor. "
            "You invent original, commercially specific ideas that do not repeat the catalogue. "
            "Return only valid JSON."
        )
        schema = {
            "title": "unique title, no shared distinctive word with any forbidden title",
            "premise": "one sentence with a child protagonist and a concrete want",
            "setting": "specific place and time",
            "world": "one visual rule that can generate a series",
            "central_conflict": "the story's specific tension, unanswered question, desire, relationship strain, or pattern; it need not involve danger or a moral choice",
            "emotional_core": "the emotional truth or feeling that makes this particular story matter",
            "lesson_value": "optional; only if the story naturally embodies a value, and never as a forced moral",
            "genre": "fantasy | adventure | family | nature | friendship",
            "narrative_form": "mystery_reveal | memory_nostalgia | wonder_discovery | quest_adventure | relationship_bond | quiet_accumulation | comic_misdirection | folktale_cycle | nature_observation | homecoming_belonging",
            "narrative_intent": "optional story-specific way of unfolding; do not force a conventional plot",
            "refrain": "a fresh read-aloud line, not used in any previous book",
            "central_object": "one concrete object the child carries, uses or loses",
            "age_min": age_min,
            "age_max": age_max,
            "language": language,
            "characters": [
                {
                    "name": "child protagonist name",
                    "role": "child protagonist",
                    "visual_summary": "concrete, drawable appearance with colours and clothing",
                    "consistency_token": "[name_ref: appearance]",
                    "pronouns": "he/him | she/her | they/them",
                    "accessories": ["fixed accessories, colours and props"],
                },
                {
                    "name": "companion name",
                    "role": "companion",
                    "visual_summary": "concrete, drawable appearance with colours and species or form",
                    "consistency_token": "[name_ref: appearance]",
                    "pronouns": "he/him | she/her | they/them",
                    "accessories": ["fixed accessories, colours and props"],
                },
            ],
        }
        lesson_lines: List[str] = []
        for item in (lessons or {}).get("recurring_warnings") or []:
            if isinstance(item, dict) and item.get("code"):
                lesson_lines.append(f"{item['code']} (seen {item.get('count', 0)}x)")
        for gap in (lessons or {}).get("recent_gaps") or []:
            lesson_lines.append(f"avoid repeating market gap: {gap}")
        for item in (lessons or {}).get("recurring_errors") or []:
            if isinstance(item, dict) and item.get("code"):
                lesson_lines.append(f"never repeat error: {item['code']} (seen {item.get('count', 0)}x)")
        for key, label in (
            ("average_craft", "craft"),
            ("average_editorial", "editorial"),
            ("average_visual", "visual"),
        ):
            value = (lessons or {}).get(key)
            if isinstance(value, (int, float)):
                lesson_lines.append(f"previous average {label} score: {value}/100; beat it")
        for item in (lessons or {}).get("successful_openings") or []:
            if isinstance(item, dict) and item.get("pattern"):
                lesson_lines.append(f"successful opening pattern: {item['pattern']}")
        for item in (lessons or {}).get("successful_endings") or []:
            if isinstance(item, dict) and item.get("pattern"):
                lesson_lines.append(f"successful ending pattern: {item['pattern']}")
        for item in (lessons or {}).get("page_turn_patterns") or []:
            if isinstance(item, dict) and item.get("pattern"):
                lesson_lines.append(f"page-turn pattern that worked: {item['pattern']}")
        recent_forms = [str(value) for value in (lessons or {}).get("recent_narrative_forms") or [] if value]
        if recent_forms:
            lesson_lines.append(
                "recent narrative forms to vary away from when the premise allows: "
                + ", ".join(recent_forms)
            )
        last_error = ""
        for attempt in range(1, attempts + 1):
            user = (
                f"Create {candidate_count} genuinely different picture-book ideas from this market opportunity. "
                "They must not share a premise, central object, companion, title word, or narrative engine with each other. "
                "Vary the narrative form and information pattern across candidates when each form fits its idea. "
                "Do not reuse any forbidden title, character, niche, refrain, or recent narrative form unless the premise requires it. Do not make a sequel. "
                "Occupy the SELECTED GAP and establish a specific reader-facing question, desire, relationship, "
                "or pattern early; not every story needs a danger or a difficult moral choice. "
                "Every candidate must include at least two named characters, each with a concrete "
                "visual_summary, consistency_token and pronouns; the protagonist is a child and the second is a companion. "
                "Pronouns must match the character and stay fixed across every page.\n\n"
                f"SELECTED MARKET GAP\n{json.dumps(selected_gap, ensure_ascii=False)}\n\n"
                f"MARKET OPPORTUNITY\n{json.dumps(opportunity, ensure_ascii=False)}\n\n"
                f"FORBIDDEN TITLES\n{json.dumps(existing_titles[:80], ensure_ascii=False)}\n\n"
                f"FORBIDDEN CHARACTERS\n{json.dumps(existing_characters[:120], ensure_ascii=False)}\n\n"
                f"FORBIDDEN NICHES (do not choose these again)\n"
                f"{json.dumps(forbidden_niches, ensure_ascii=False)}\n\n"
                f"FORBIDDEN REFRAINS\n{json.dumps(forbidden_refrains, ensure_ascii=False)}\n\n"
                f"REQUIRED JSON SCHEMA FOR EACH CANDIDATE\n{json.dumps(schema, ensure_ascii=False)}\n"
                f"PRODUCTION LESSONS FROM PREVIOUS BOOKS\n"
                f"{json.dumps(lesson_lines, ensure_ascii=False) if lesson_lines else '(none yet)'}\n"
                f'Return {{"candidates":[idea1, idea2, idea3]}}. Attempt {attempt}/{attempts}.'
            )
            result = llm.complete(
                system,
                user,
                temperature=1.15,
                top_p=0.98,
                top_k=80,
                max_tokens=4200,
                json_mode=False,
            )
            payload = extract_json(result.text)
            if isinstance(payload, dict):
                payload = payload.get("candidates") or payload.get("ideas") or [payload]
            if not isinstance(payload, list):
                last_error = "model did not return a candidate array"
                continue
            candidates: List[Dict[str, Any]] = []
            for item in payload:
                if not isinstance(item, dict):
                    continue
                try:
                    idea = self._normalise_idea(item, opportunity, age_min, age_max, language)
                except ValueError as exc:
                    last_error = str(exc)
                    continue
                similar_title = self._title_too_similar(idea["title"], existing_titles)
                if similar_title:
                    last_error = f"title too similar to '{similar_title}': {idea['title']}"
                    continue
                forbidden_characters = {
                    re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
                    for name in existing_characters
                } | TEMPLATE_CHARACTER_NAMES
                duplicate_character = next(
                    (
                        character["name"]
                        for character in idea["characters"]
                        if re.sub(r"[^a-z0-9]+", " ", character["name"].lower()).strip()
                        in forbidden_characters
                    ),
                    None,
                )
                if duplicate_character:
                    last_error = f"character already exists: {duplicate_character}"
                    continue
                if idea.get("refrain") and any(
                    self._title_tokens(idea["refrain"]) == self._title_tokens(refrain)
                    for refrain in forbidden_refrains
                ):
                    last_error = f"refrain already exists: {idea['refrain']}"
                    continue
                idea["diversity_score"] = self._diversity_score(
                    idea, selected_gap, forbidden_niches, existing_characters
                )
                idea["selected_gap"] = dict(selected_gap)
                candidates.append(idea)
            if candidates:
                best = max(candidates, key=lambda candidate: candidate.get("diversity_score", 0))
                best["recent_narrative_forms"] = recent_forms
                best["idea_generation"] = {
                    "model": getattr(llm, "model", None),
                    "attempt": attempt,
                    "market_basis": opportunity.get("basis"),
                    "candidate_count": len(candidates),
                    "diversity_score": best.get("diversity_score"),
                }
                return best
            last_error = last_error or "no candidate passed the diversity checks"
        raise LLMError(f"idea generation failed after {attempts} attempts: {last_error}")

    def _diversity_score(
        self,
        idea: Dict[str, Any],
        selected_gap: Dict[str, Any],
        forbidden_niches: List[str],
        existing_characters: List[str],
    ) -> float:
        score = 0.0
        if selected_gap:
            score += 0.20
        if not any(str(niche).replace("_", " ") in str(idea).lower() for niche in forbidden_niches):
            score += 0.20
        if not any(
            re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
            in {
                re.sub(r"[^a-z0-9]+", " ", character["name"].lower()).strip()
                for character in idea.get("characters", [])
            }
            for name in existing_characters
        ):
            score += 0.25
        if idea.get("refrain"):
            score += 0.15
        if idea.get("central_object"):
            score += 0.10
        if len(self._title_tokens(idea.get("title", ""))) >= 3:
            score += 0.10
        return round(score, 3)
