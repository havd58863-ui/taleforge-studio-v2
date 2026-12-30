"""Runtime bridge between TaleForge's author skill and the production writer.

The skill guides model behavior; it never supplies fixed story prose or patches.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional


REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL_ROOT = (
    REPO_ROOT
    / ".agents"
    / "skills"
    / "taleforge-literary-author"
)

FORM_GUIDANCE: Dict[str, str] = {
    "mystery_reveal": (
        "Build a fair question, meaningful stakes, visible clues, plausible interpretations, "
        "a reveal that reinterprets earlier evidence, and a clear answer to the central question."
    ),
    "memory_nostalgia": (
        "Let a present object, place, sound, phrase, or ritual open a meaningful relation to the past. "
        "Use specific lived details and changing meanings; the emotional movement may be recognition, "
        "continuity, reconciliation, or acceptance rather than danger or battle."
    ),
    "wonder_discovery": (
        "Let observation lead to discovery of a coherent unusual rule, then to experimentation, surprise, "
        "and a meaningful choice. Magic must have understandable consequences and must not solve everything for free."
    ),
    "quest_adventure": (
        "Give the protagonist a concrete destination or task. Each encounter must alter the plan, knowledge, "
        "cost, or relationship; the protagonist's decisions must affect the outcome."
    ),
    "relationship_bond": (
        "Make the central movement a change in trust, care, belonging, misunderstanding, sharing, or relationship. "
        "A small, earned gesture may be the climax; do not add an unrelated villain to manufacture action."
    ),
    "quiet_accumulation": (
        "Progress through changing observations, rituals, seasons, or repeated small actions. Each return must add "
        "a new detail, changed perspective, relationship shift, or consequence. Recognition can be the climax."
    ),
    "comic_misdirection": (
        "Use a clear expectation, mistake, escalation, timing, or affectionate reversal. Keep the character human "
        "and let the ending reframe the misunderstanding without cruelty."
    ),
    "folktale_cycle": (
        "Use a meaningful ritual, rule, repeated pattern, communal practice, or cycle. Repetition must evolve "
        "in significance. Research a named cultural tradition instead of inventing stereotyped details."
    ),
    "nature_observation": (
        "Let attention to an animal, habitat, weather, season, or natural process drive the story. Use noticing, "
        "testing, and change; verify real-world claims and distinguish them from invented magic."
    ),
    "homecoming_belonging": (
        "Make departure, searching, return, or redefining home the central movement. Show how the person or place "
        "has changed; home may be a person, language, ritual, or community rather than a building."
    ),
}

FORM_SIGNALS: Dict[str, tuple[str, ...]] = {
    "mystery_reveal": (
        "mystery", "secret", "clue", "hidden", "vanish", "vanished", "disappear",
        "missing", "why did", "who was", "mysterious", "locked", "forgotten", "impossible",
    ),
    "memory_nostalgia": (
        "memory", "remember", "remembered", "decade", "century", "old letter", "keepsake",
        "photograph", "grandmother", "grandfather", "years ago", "once lived", "nostalgia",
        "childhood", "worn book", "heirloom", "past",
    ),
    "wonder_discovery": (
        "wonder", "enchanted", "magical", "magic", "impossible garden", "glowing", "discovers",
        "discovery", "secret world", "talking", "moonlit", "wondrous", "extraordinary",
    ),
    "quest_adventure": (
        "journey", "quest", "voyage", "travels", "travel", "crosses", "find", "rescue",
        "save", "deliver", "search for", "must reach", "adventure", "explore",
    ),
    "relationship_bond": (
        "friendship", "friend", "sister", "brother", "parent", "grandparent", "family",
        "trust", "apology", "lonely", "belonging", "reconcile", "share", "care for",
    ),
    "quiet_accumulation": (
        "ordinary", "daily", "every morning", "each day", "waiting", "small changes",
        "seasons", "routine", "notices", "noticing", "slowly", "quiet", "little by little",
    ),
    "comic_misdirection": (
        "funny", "comedy", "comic", "mistaken", "misunderstanding", "mischief", "prank",
        "silly", "trickster", "wrong idea", "mix-up", "mix up",
    ),
    "folktale_cycle": (
        "folktale", "folk tale", "legend", "once upon", "village tradition", "three times",
        "three attempts", "ritual", "repeated", "cycle", "ancient tale", "fable",
    ),
    "nature_observation": (
        "nature", "forest", "river", "ocean", "bird", "animal", "fox", "whale", "seed",
        "tree", "garden", "season", "rain", "migration", "habitat", "wildlife",
    ),
    "homecoming_belonging": (
        "homecoming", "return home", "comes home", "finds home", "belong", "new home",
        "return", "long way home", "lost home", "feels at home",
    ),
}

GENRE_DEFAULTS = {
    "fantasy": "wonder_discovery",
    "adventure": "quest_adventure",
    "friendship": "relationship_bond",
    "family": "relationship_bond",
    "nature": "nature_observation",
    "mystery": "mystery_reveal",
    "comedy": "comic_misdirection",
    "folklore": "folktale_cycle",
}

GENRE_ALTERNATIVES = {
    "fantasy": ("quest_adventure", "mystery_reveal", "folktale_cycle", "quiet_accumulation"),
    "adventure": ("mystery_reveal", "wonder_discovery", "homecoming_belonging", "nature_observation"),
    "friendship": ("quiet_accumulation", "homecoming_belonging", "comic_misdirection", "memory_nostalgia"),
    "family": ("memory_nostalgia", "quiet_accumulation", "homecoming_belonging", "mystery_reveal"),
    "nature": ("quiet_accumulation", "wonder_discovery", "quest_adventure", "folktale_cycle"),
    "mystery": ("memory_nostalgia", "wonder_discovery", "folktale_cycle", "quiet_accumulation"),
    "comedy": ("quest_adventure", "relationship_bond", "folktale_cycle", "wonder_discovery"),
    "folklore": ("wonder_discovery", "mystery_reveal", "nature_observation", "homecoming_belonging"),
}

FORM_BEATS: Dict[str, Dict[str, str]] = {
    "mystery_reveal": {
        "hollow": "Establish the ordinary situation and plant a specific unexplained detail.",
        "inciting": "The detail creates a question that matters to the protagonist.",
        "refusal": "Show the protagonist's first interpretation or hesitation; do not conceal ordinary knowledge.",
        "first_attempt": "Test an explanation or follow a clue; make the evidence concrete.",
        "dark_moment": "A clue complicates the first explanation or raises the cost of knowing; no artificial danger.",
        "turn": "A fair clue changes how earlier details are understood.",
        "climax": "The protagonist connects evidence or makes the decisive discovery.",
        "resolution": "Answer the central question and show its emotional consequence.",
        "image_of_hope": "End with an image that gives the opening detail a new meaning.",
    },
    "memory_nostalgia": {
        "hollow": "Show a present-day ritual, place, or relationship with a small absence or unfinished feeling.",
        "inciting": "A specific object, sound, phrase, or place opens a connection to the past.",
        "refusal": "Show the first response to memory: avoidance, uncertainty, curiosity, or acceptance; no mandatory refusal.",
        "first_attempt": "The protagonist follows a remembered detail, compares traces, or asks someone who was there.",
        "dark_moment": "A gap, changed place, or imperfect memory becomes visible; use absence, not forced peril.",
        "turn": "A new detail changes the meaning of the memory or relationship.",
        "climax": "The protagonist makes an earned gesture, choice, or recognition in the present.",
        "resolution": "Integrate what was remembered into a changed ritual, promise, or relationship.",
        "image_of_hope": "Close on a tangible image that carries continuity without explaining the emotion twice.",
    },
    "wonder_discovery": {
        "hollow": "Establish the protagonist's curiosity, want, or familiar world.",
        "inciting": "An unusual but concrete phenomenon invites attention.",
        "refusal": "Show the protagonist's first response or uncertainty; do not force fear or denial.",
        "first_attempt": "Observe, test, or explore the world's unusual rule.",
        "dark_moment": "The rule proves more complex or consequential than first assumed; no compulsory crisis.",
        "turn": "A discovery changes the protagonist's understanding of the world.",
        "climax": "Use the discovered rule in a meaningful choice or act of care.",
        "resolution": "Show the consequence and what the protagonist now understands.",
        "image_of_hope": "End on a visual echo that makes the world feel newly wondrous.",
    },
    "quest_adventure": {
        "hollow": "Show the protagonist, concrete want, and why the task matters now.",
        "inciting": "A promise, need, or event commits the protagonist to a destination or task.",
        "refusal": "Show a plausible hesitation, limitation, or alternative before the journey continues.",
        "first_attempt": "Take the first meaningful step; an encounter changes the plan or knowledge.",
        "dark_moment": "Reveal a real cost, setback, or choice that matters; keep stakes age-appropriate.",
        "turn": "A new insight or ally changes the protagonist's approach.",
        "climax": "The protagonist acts decisively using what the journey has taught.",
        "resolution": "Show the result and the cost, gift, or relationship changed by the task.",
        "image_of_hope": "End with a resonant image of arrival, continuation, or a changed horizon.",
    },
    "relationship_bond": {
        "hollow": "Show the relationship's current rhythm and the need or misunderstanding within it.",
        "inciting": "A small event changes how the characters relate to one another.",
        "refusal": "Show hesitation, misreading, or a difference in what each character wants.",
        "first_attempt": "Let them try to connect, repair, share, or protect in a concrete way.",
        "dark_moment": "Show what remains unsaid or where the first attempt misses; do not add a villain.",
        "turn": "A new act, admission, or observation changes what one character understands.",
        "climax": "A specific reciprocal choice makes the relationship shift visible.",
        "resolution": "Show the changed pattern of trust, care, or belonging.",
        "image_of_hope": "Close on a shared gesture or object that embodies the new bond.",
    },
    "quiet_accumulation": {
        "hollow": "Establish an ordinary rhythm, attention, or small pattern worth noticing.",
        "inciting": "A subtle change or repeated detail invites closer attention.",
        "refusal": "Show what is overlooked, misunderstood, or simply not noticed yet; no forced opposition.",
        "first_attempt": "Return to the pattern and add a distinct observation or small action.",
        "dark_moment": "Let the expected pattern pause, fail, or remain uncertain; no artificial danger.",
        "turn": "Earlier observations combine into a changed perception.",
        "climax": "A recognition or small act makes the accumulated meaning visible.",
        "resolution": "Show the ordinary world continuing with a meaningful difference.",
        "image_of_hope": "End on a quiet visual variation of the opening pattern.",
    },
    "comic_misdirection": {
        "hollow": "Establish a clear expectation, character habit, or comic premise.",
        "inciting": "A harmless mistake or unexpected event starts the comic chain.",
        "refusal": "Show the character's confident but mistaken interpretation.",
        "first_attempt": "Let the character act on that interpretation and alter the situation.",
        "dark_moment": "Escalate the mix-up to its most revealing or awkward point without cruelty.",
        "turn": "A clue, perspective, or timing shift makes the truth legible.",
        "climax": "Resolve the misunderstanding through a clever or affectionate action.",
        "resolution": "Show the characters' reaction and the consequence of the joke.",
        "image_of_hope": "End with a visual callback that now means something funnier or kinder.",
    },
    "folktale_cycle": {
        "hollow": "Introduce the community, ritual, rule, or recurring pattern and its significance.",
        "inciting": "A variation or broken expectation challenges the familiar pattern.",
        "refusal": "Show the community's or protagonist's first response to the variation.",
        "first_attempt": "Use a repeated attempt, rule, or encounter whose meaning begins to change.",
        "dark_moment": "Let the old pattern fail or reveal a cost; avoid a generic villain.",
        "turn": "A deeper meaning of the ritual or rule becomes clear.",
        "climax": "The protagonist changes, completes, or reinterprets the cycle through action.",
        "resolution": "Show how the community or pattern carries the change forward.",
        "image_of_hope": "End with a resonant return, refrain, or image that has evolved.",
    },
    "nature_observation": {
        "hollow": "Establish a habitat, season, or natural rhythm through the protagonist's attention.",
        "inciting": "A small observation raises a question about a living thing or process.",
        "refusal": "Show an initial assumption or what the observer does not yet understand.",
        "first_attempt": "Observe, compare, or investigate responsibly; distinguish fact from invention.",
        "dark_moment": "The pattern is uncertain or more fragile than expected; no manufactured disaster.",
        "turn": "A new observation changes the understanding of the natural relationship.",
        "climax": "The protagonist responds with a meaningful act of care, patience, or respect.",
        "resolution": "Show the natural process continuing and the observer's changed attention.",
        "image_of_hope": "Close on a precise image of life, season, or relationship in motion.",
    },
    "homecoming_belonging": {
        "hollow": "Show the protagonist's current place and what makes it feel incomplete.",
        "inciting": "A departure, invitation, loss, or encounter creates a search for belonging.",
        "refusal": "Show ambivalence about leaving, returning, or being welcomed; do not force it.",
        "first_attempt": "Explore a place, memory, relationship, or possible home.",
        "dark_moment": "Reveal what has changed or cannot be restored exactly.",
        "turn": "The protagonist recognizes that home or belonging means something different.",
        "climax": "Make a choice that expresses where or with whom they belong.",
        "resolution": "Show the new relationship with place, person, language, or community.",
        "image_of_hope": "End with an image of welcome or chosen belonging, not necessarily a physical return.",
    },
}


IDENTITY_FIELDS = (
    "name",
    "promise",
    "mission",
    "audience",
    "values",
    "voice",
    "tone",
    "boundaries",
    "must_preserve",
    "signature_elements",
    "avoid",
)
IDENTITY_ALIASES = {
    "brand_name": "name",
    "brand_promise": "promise",
    "brand_values": "values",
    "editorial_voice": "voice",
    "style": "voice",
}
MAX_IDENTITY_VALUE_CHARS = 600


class StoryCraftSkillService:
    """Resolve story-specific craft guidance and provide it to the LLM writer."""

    def __init__(self, skill_root: Optional[str | Path] = None) -> None:
        self.skill_root = Path(skill_root) if skill_root else SKILL_ROOT

    @classmethod
    def _configured_account_identity(cls) -> Optional[Dict[str, Any]]:
        """Load a studio-wide identity when a request/project did not supply one."""
        raw_json = os.getenv("TALEFORGE_ACCOUNT_IDENTITY_JSON", "").strip()
        if raw_json:
            try:
                payload = json.loads(raw_json)
                if isinstance(payload, dict):
                    return payload
            except (TypeError, ValueError):
                pass
        configured_path = os.getenv("TALEFORGE_ACCOUNT_IDENTITY_FILE", "").strip()
        identity_path = (
            Path(configured_path).expanduser()
            if configured_path
            else REPO_ROOT / "assets" / "creative_identity.json"
        )
        try:
            payload = json.loads(identity_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    @classmethod
    def extract_creative_identity(
        cls,
        idea: Optional[Dict[str, Any]] = None,
        publisher_contract: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        idea = idea or {}
        contract = publisher_contract or idea.get("publisher_contract") or {}
        sources = (
            idea.get("account_identity"),
            idea.get("creative_identity"),
            idea.get("publisher_identity"),
            contract.get("account_identity") if isinstance(contract, dict) else None,
            contract.get("creative_identity") if isinstance(contract, dict) else None,
            cls._configured_account_identity(),
        )
        raw = next((value for value in sources if value), None)
        if isinstance(raw, str):
            value = raw.strip()[:MAX_IDENTITY_VALUE_CHARS]
            return {"promise": value} if value else {}
        if not isinstance(raw, dict):
            return {}
        normalised: Dict[str, Any] = {}
        for key, value in raw.items():
            target = IDENTITY_ALIASES.get(str(key), str(key))
            if target not in IDENTITY_FIELDS or value is None:
                continue
            if isinstance(value, (list, tuple, set)):
                cleaned = [
                    str(item).strip()[:MAX_IDENTITY_VALUE_CHARS]
                    for item in value
                    if str(item).strip()
                ][:8]
                if cleaned:
                    normalised[target] = cleaned
            elif isinstance(value, (str, int, float)):
                cleaned_value = str(value).strip()[:MAX_IDENTITY_VALUE_CHARS]
                if cleaned_value:
                    normalised[target] = cleaned_value
        return normalised

    @staticmethod
    def _recent_form_ids(recent_forms: Optional[Iterable[Any]]) -> List[str]:
        output: List[str] = []
        for item in recent_forms or []:
            value = item.get("form") or item.get("narrative_form") if isinstance(item, dict) else item
            value = str(value or "").strip().lower().replace("-", "_")
            if value in FORM_GUIDANCE and value not in output:
                output.append(value)
        return output

    @classmethod
    def select_narrative_form(
        cls,
        idea: Optional[Dict[str, Any]] = None,
        recent_forms: Optional[Iterable[Any]] = None,
    ) -> Dict[str, str]:
        idea = idea or {}
        raw = str(idea.get("narrative_form") or idea.get("story_form") or "").strip().lower()
        raw = raw.replace("-", "_").replace(" ", "_")
        aliases = {
            "mystery": "mystery_reveal",
            "revelation": "mystery_reveal",
            "nostalgia": "memory_nostalgia",
            "memory": "memory_nostalgia",
            "wonder": "wonder_discovery",
            "discovery": "wonder_discovery",
            "adventure": "quest_adventure",
            "quest": "quest_adventure",
            "relationship": "relationship_bond",
            "friendship": "relationship_bond",
            "quiet": "quiet_accumulation",
            "episodic": "quiet_accumulation",
            "comedy": "comic_misdirection",
            "folktale": "folktale_cycle",
            "nature": "nature_observation",
            "homecoming": "homecoming_belonging",
        }
        requested = aliases.get(raw, raw)
        recent = cls._recent_form_ids(recent_forms)[:3]
        requested_source = str(idea.get("narrative_form_source", "") or "").strip().lower()
        explicitly_selected = (
            idea.get("narrative_form_explicit") is True
            or requested_source in {"user", "explicit", "manual"}
            or (requested in FORM_GUIDANCE and not requested_source)
        )
        if requested in FORM_GUIDANCE and explicitly_selected:
            return {
                "form": requested,
                "source": "user",
                "rationale": "Explicit story-form choice preserved.",
            }
        if requested in FORM_GUIDANCE and requested not in recent:
            return {
                "form": requested,
                "source": "adaptive",
                "rationale": "The generated concept's suggested form fits and does not repeat recent catalogue forms.",
            }

        parts = [
            idea.get(key, "")
            for key in (
                "title", "premise", "central_conflict", "emotional_core",
                "lesson_value", "setting", "world", "genre", "tone", "narrative_intent",
            )
        ]
        text = " ".join(str(part) for part in parts if part).lower()
        scores = {
            form: sum(2 if len(signal.split()) > 1 else 1 for signal in signals if signal in text)
            for form, signals in FORM_SIGNALS.items()
        }
        ranked = sorted(scores, key=lambda form: (-scores[form], form))
        best = ranked[0]
        if scores[best] == 0:
            genre = str(idea.get("genre", "") or "").strip().lower()
            best = GENRE_DEFAULTS.get(genre, "wonder_discovery")

        if best in recent:
            alternatives = [
                form for form in ranked
                if form not in recent and scores[form] > 0
            ]
            if alternatives:
                best = alternatives[0]
            else:
                genre = str(idea.get("genre", "") or "").strip().lower()
                fallbacks = GENRE_ALTERNATIVES.get(
                    genre,
                    (
                        "mystery_reveal",
                        "memory_nostalgia",
                        "relationship_bond",
                        "quiet_accumulation",
                        "quest_adventure",
                        "wonder_discovery",
                    ),
                )
                best = next((form for form in fallbacks if form not in recent), best)

        return {
            "form": best,
            "source": "adaptive",
            "rationale": (
                "Inferred from the story's premise, emotional core, and reader experience; "
                "recent forms were considered without overriding the idea."
            ),
        }

    @staticmethod
    def apply_beat_directives(beats: List[Any], narrative_form: str) -> None:
        """Keep TaleForge's stable beat IDs while changing each slot's literary function."""
        directives = FORM_BEATS.get(narrative_form, {})
        for beat in beats:
            if beat.name in directives:
                beat.brief = directives[beat.name]

    @staticmethod
    def format_identity(identity: Dict[str, Any]) -> str:
        if not identity:
            return "(No account or creative identity supplied; do not invent one.)"
        rows = []
        for key in IDENTITY_FIELDS:
            value = identity.get(key)
            if value:
                rows.append(f"- {key}: {json.dumps(value, ensure_ascii=False)}")
        return "\n".join(rows) if rows else "(No usable identity fields supplied.)"

    def _read_reference(self, relative_path: str, max_chars: int = 5200) -> str:
        path = self.skill_root / relative_path
        try:
            return path.read_text(encoding="utf-8").strip()[:max_chars]
        except (OSError, UnicodeError):
            return ""

    def build_writer_context(
        self,
        brief: Any,
        idea: Optional[Dict[str, Any]] = None,
        lessons: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, str]:
        idea = idea or {}
        lessons = lessons or {}
        recent_forms = self._recent_form_ids(lessons.get("recent_narrative_forms") or [])
        if getattr(brief, "narrative_form_source", "auto") == "user":
            selection = {
                "form": getattr(brief, "narrative_form", "wonder_discovery"),
                "source": "user",
                "rationale": "Explicit StoryBrief choice is authoritative.",
            }
        else:
            selection = self.select_narrative_form(idea, recent_forms=recent_forms)
            brief.narrative_form = selection["form"]
            brief.narrative_form_source = selection["source"]
        self.apply_beat_directives(brief.beats, selection["form"])

        identity = getattr(brief, "creative_identity", None) or self.extract_creative_identity(
            idea, getattr(brief, "publisher_contract", None)
        )
        if hasattr(brief, "creative_identity") and not brief.creative_identity:
            brief.creative_identity = identity
        identity_text = self.format_identity(identity)

        core = self._read_reference("SKILL.md", max_chars=4800)
        identity_reference = self._read_reference("references/identity-and-variety.md")
        picture_reference = self._read_reference("references/picture-book-craft.md")
        revision_reference = self._read_reference("references/revision-and-quality.md")
        topical_reference = ""
        if selection["form"] in {"mystery_reveal", "memory_nostalgia", "wonder_discovery"}:
            topical_reference = self._read_reference("references/mystery-memory-emotion.md")

        recent_text = ", ".join(recent_forms) if recent_forms else "(no approved form history yet)"
        form_guidance = FORM_GUIDANCE[selection["form"]]
        system = (
            "Apply the TaleForge Literary Author skill as an editorial intelligence layer. "
            "Identity is a compass, not a plot template. Preserve the supplied publisher/account identity "
            "and all StoryBrief constraints, while inventing a genuinely story-specific narrative. "
            "Do not force a universal beat sheet, moral, antagonist, refusal, crisis, twist, nostalgia, "
            "or happy ending. The nine TaleForge beat labels are production slots whose functions must "
            "serve the selected narrative form. Never generate canned prose or stock hooks.\n\n"
            f"SKILL CORE\n{core}"
        )
        user = (
            f"NARRATIVE FORM: {selection['form']} ({selection['source']})\n"
            f"FORM ENGINE: {form_guidance}\n"
            f"WHY THIS FORM: {selection['rationale']}\n"
            f"RECENT APPROVED FORMS: {recent_text}\n"
            "Use catalogue history only to avoid accidental repetition. The user's explicit form, "
            "series continuity, and the story's natural needs always take priority.\n\n"
            "CREATIVE / ACCOUNT IDENTITY — PRESERVE, DO NOT REWRITE:\n"
            f"{identity_text}\n"
            "Treat identity as a promise about voice, values, audience, and boundaries. Do not convert "
            "it into a mandatory plot, lesson, recurring prop, character type, genre, opening, or ending "
            "unless the supplied identity explicitly requires that invariant. Keep narrative identity "
            "separate from the visual style bible.\n\n"
            "IDENTITY AND VARIETY GUIDANCE\n"
            f"{identity_reference}\n\n"
            "PICTURE-BOOK CRAFT GUIDANCE\n"
            f"{picture_reference}\n\n"
            "REVISION AND QUALITY GUIDANCE\n"
            f"{revision_reference}\n"
            + (
                "\n\nMYSTERY, MEMORY, AND EMOTIONAL RESONANCE\n" + topical_reference
                if topical_reference else ""
            )
            + "\n\nFORM-SPECIFIC BEAT FUNCTION\n"
            + json.dumps(FORM_BEATS.get(selection["form"], {}), ensure_ascii=False)
            + "\n\nDo not force a refusal or dark crisis simply because those slot labels exist. "
            "For a quiet or memory-led story, those slots may represent an overlooked detail, an absence, "
            "a mistaken recollection, or an uncertainty. The story must remain true to its own engine."
        )
        return {
            "system": system,
            "user": user,
            "narrative_form": selection["form"],
            "narrative_form_source": selection["source"],
            "identity": identity_text,
            "references": "\n\n".join(
                value for value in (identity_reference, picture_reference, revision_reference, topical_reference) if value
            ),
        }
