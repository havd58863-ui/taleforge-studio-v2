"""Professional craft direction for the picture-book writer.

The tool does not contain story templates. It turns the brief into a compact
craft contract, then critiques a draft page by page so the writer can revise
without inventing a new structure.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from app.services.writer_feedback_service import WriterFeedbackService
from app.services.storycraft_skill_service import StoryCraftSkillService
from app.services.story_director_service import (
    TRADE_BACK_MATTER_PAGES,
    TRADE_FRONT_MATTER_PAGES,
    TRADE_STORY_PAGES,
    TRADE_TOTAL_PAGES,
    StoryBrief,
    StoryDirectorService,
)

HARD_WORD_LIMIT = 50
TARGET_WORD_LIMIT = 30
MIN_WORD_LIMIT = 10
WORD_TOLERANCE = 4
REFRAIN_MIN = 2
REFRAIN_MAX = 4

SENSORY_WORDS = {
    "warm", "cold", "soft", "rough", "hum", "hummed", "smell", "smelled", "scent",
    "taste", "salty", "sweet", "bright", "dark", "whisper", "whispered", "ring",
    "rang", "glow", "glowed", "flicker", "flickered", "breeze", "damp", "sticky",
    "rain", "drums", "taps", "rustle", "creak", "paper", "tape", "dust",
    "prickly", "fuzzy", "plush", "velvet", "purr", "purred", "melody", "chime",
    "chimed", "glint", "glinted", "spark", "sparkle", "sparkled", "creaked",
    "groan", "groaned", "thump", "thumped", "echo", "echoed", "murmur",
    "murmured", "splash", "splashed", "sizzle", "sizzled", "crunch", "crunchy",
    "music", "song", "sang", "sing", "tune", "note", "notes",
    "sound", "muffled", "noise", "quiet", "silence", "loud",
}
SENSORY_BY_LANGUAGE = {
    "de": {
        "warm", "kalt", "weich", "rau", "summt", "summen", "geruch", "riecht", "riechen",
        "süß", "salzig", "hell", "dunkel", "flüstern", "flüstert", "klingelt", "glüht",
        "leuchtet", "licht", "moos", "harz", "brot", "regen", "feucht", "brise", "atem",
    },
    "es": {
        "cálido", "tibio", "frío", "suave", "áspero", "zumba", "zumbido", "olor", "huele",
        "oler", "sabor", "dulce", "salado", "brillante", "oscuro", "susurra", "suena",
        "brilla", "brillo", "luz", "musgo", "resina", "pan", "lluvia", "húmedo", "brisa",
    },
}

PAGE_TURN_CUES = ("but", "then", "until", "when", "suddenly", "yet", "and then", "?")


@dataclass
class CraftNote:
    page: int
    code: str
    severity: str
    message: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "page": self.page,
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
        }


@dataclass
class CraftCritique:
    score: float
    critical: bool
    notes: List[CraftNote]
    summary: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "score": round(self.score, 2),
            "critical": self.critical,
            "summary": self.summary,
            "notes": [note.to_dict() for note in self.notes],
            "critical_notes": [n.to_dict() for n in self.notes if n.severity == "critical"],
            "warnings": [n.to_dict() for n in self.notes if n.severity == "warning"],
        }


class PictureBookCraftTool:
    """Turns a brief into craft direction and page-specific revision notes."""

    def word_window(self, brief: StoryBrief) -> tuple:
        contract = brief.publisher_contract or {}
        if contract.get("words_per_page"):
            low, high = (max(1, int(value)) for value in contract["words_per_page"])
            return low, max(low, min(high, HARD_WORD_LIMIT))
        low = MIN_WORD_LIMIT
        high = min(TARGET_WORD_LIMIT, int(brief.words_per_page[1]))
        if high < low:
            high = low
        return low, min(high, HARD_WORD_LIMIT)

    @staticmethod
    def refrain_pages(brief: StoryBrief) -> List[int]:
        wanted = {"inciting", "dark_moment", "climax"}
        pages = [beat.pages[0] for beat in brief.beats if beat.name in wanted]
        while len(pages) < 3 and len(pages) < brief.page_count:
            pages.append(pages[-1] + 1 if pages else 1)
        return pages[:3]

    @staticmethod
    def page_turn_pages(brief: StoryBrief) -> List[int]:
        pages = {page for page in range(1, brief.page_count + 1) if page % 2 == 1}
        for page in (brief.publisher_contract or {}).get("spread_end_pages", []):
            number = int(page)
            if 1 <= number <= brief.page_count:
                pages.add(number)
        pages.discard(brief.page_count)
        return sorted(pages)

    def build_craft_blueprint(
        self,
        brief: StoryBrief,
        idea: Optional[Dict[str, Any]] = None,
        characters: Optional[List[Dict[str, Any]]] = None,
        scenes: Optional[List[str]] = None,
        lessons: Optional[Dict[str, Any]] = None,
        feedback_examples: Optional[List[Dict[str, str]]] = None,
    ) -> Dict[str, Any]:
        idea = idea or {}
        characters = characters or []
        skill_context = StoryCraftSkillService().build_writer_context(brief, idea, lessons)
        market = idea.get("market_brief") or {}
        opportunity = idea.get("market_opportunity") or {}
        selected_gap = opportunity.get("selected_gap") or {}
        gap_line = (
            f"{selected_gap.get('trope')} (opportunity {selected_gap.get('opportunity')}, "
            f"saturation {selected_gap.get('saturation')})"
            if isinstance(selected_gap, dict) and selected_gap
            else "(no gap selected)"
        )
        low, high = self.word_window(brief)
        offset = TRADE_FRONT_MATTER_PAGES
        beat_names = [beat.name for beat in brief.beats for _ in beat.pages]
        pacing = StoryDirectorService.plan_pacing(
            beat_names,
            scenes,
            story_len=brief.page_count,
            reading_direction=brief.reading_direction,
            story_start_page=offset + 1,
            max_spreads=brief.max_spreads,
        )

        page_map: List[Dict[str, Any]] = []
        for beat in brief.beats:
            page_map.append(
                {
                    "beat": beat.name,
                    "story_pages": list(beat.pages),
                    "physical_pages": [page + offset for page in beat.pages],
                    "temperature": beat.temperature,
                    "directive": beat.brief,
                }
            )

        page_turn_pages = self.page_turn_pages(brief)
        refrain_pages = self.refrain_pages(brief)
        spread_pages = [row["story_page"] for row in pacing if row["spread_role"] == "start"]
        character_line = "; ".join(
            f"{c.get('name')} [{c.get('pronouns', 'they/them')}] "
            f"({c.get('role', 'character')}) — {c.get('visual_summary', '')}"
            for c in characters
        ) or "(none supplied)"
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

        constraints = [
            f"Write exactly {brief.page_count} story pages. Do not write front matter or back matter.",
            f"Physical book arc: {TRADE_TOTAL_PAGES} pages = {TRADE_FRONT_MATTER_PAGES} front matter "
            f"+ {TRADE_STORY_PAGES} story + {TRADE_BACK_MATTER_PAGES} back matter.",
            f"Craft standard is 10-30 words per page; this brief's working window is "
            f"{low}-{high}. Never exceed {HARD_WORD_LIMIT} words.",
            "Every page needs one concrete sensory detail and one illustration cue.",
            f"Use the refrain 2-4 times in total, only on story pages "
            f"{', '.join(str(page) for page in refrain_pages)}; never on any other page, "
            "never twice on one page, and let its meaning evolve.",
            "Show, do not tell: let action, image and silence carry the meaning.",
            f"End story pages {', '.join(str(page) for page in page_turn_pages)} on a concrete "
            "page-turn hook (question, surprise, sound or unfinished action); never end on a flat period.",
            "Keep dialogue under 40% of the text and make every line move the action.",
            "Never use semicolons, ellipses, lower-case proper names or a direct moral sentence.",
            "Never reuse a descriptive phrase; vary sensory details from page to page. "
            "Do not repeat the same adjective, sensory clause or three-word phrase anywhere in the book.",
            "If a page mentions a secret, hidden object or mystery, reveal, find or open it on a later "
            "page before the final page. Never leave an opened mystery unresolved.",
            "Use exactly the central object, animal/species and clothing named in the character cards. "
            "Do not substitute a different toy, animal or garment.",
            "Every named character who appears must have a character card. Do not invent unregistered "
            "parents, teachers or friends.",
            "Do not open a mystery you do not resolve by the final page.",
            "Spread policy: only the selected facing-page starts become double spreads; "
            "all other story pages stay single. Never invent extra spreads.",
        ]
        publisher = brief.publisher_contract or {}
        if publisher:
            constraints.extend(
                [
                    f"Publisher word budget: {publisher.get('total_words')} total words for "
                    f"ages {publisher.get('age_band')}; this is a hard book-level budget.",
                    f"Publisher spread policy: {publisher.get('target_spreads')} spreads; "
                    "end every spread on a concrete page-turn hook.",
                    "Do not describe what the illustration already shows. Let the art carry "
                    "visible facts and keep the text for sound, feeling, thought and action.",
                    "Vary text placement across the four safe quadrants; never park every "
                    "line in the same corner.",
                ]
            )

        system = (
            "You are a senior children's picture-book author and editor. "
            "You write read-aloud text that leaves room for the illustrator. "
            "You follow the craft contract exactly, but you invent every sentence yourself."
        ) + "\\n\\n" + skill_context["system"]
        user = (
            f"TITLE: {brief.title}\n"
            f"LOGLINE: {brief.logline}\n"
            f"NARRATIVE FORM: {skill_context['narrative_form']} ({skill_context['narrative_form_source']})\n"
            f"CREATIVE IDENTITY AND SELECTED CRAFT METHOD:\n{skill_context['user']}\n"
            f"AUDIENCE: {brief.audience} ({brief.age_band})\n"
            f"LANGUAGE: {brief.language}\n"
            f"POV/TENSE: {brief.pov} / {brief.tense}\n"
            f"REFRAIN: \"{brief.refrain}\"\n"
            f"REFRAIN PAGES (exactly these, one use each, nowhere else): "
            f"{', '.join(str(page) for page in refrain_pages)}\n"
            f"PAGE-TURN HOOK PAGES: {', '.join(str(page) for page in page_turn_pages)}\n"
            f"CHARACTERS: {character_line}\n"
            f"SETTING: {idea.get('setting') or '(from the brief)'}\n"
            f"MARKET TONE: {market.get('tone') or '(not supplied)'}\n"
            f"MARKET GAP TO OCCUPY: {gap_line}\n"
            f"VOCABULARY: {market.get('vocabulary') or '(not supplied)'}\n"
            f"COMMERCIAL HOOK: {market.get('commercial_hook') or '(not supplied)'}\n"
            f"MARKET KEYWORDS: {', '.join(market.get('keywords_combined', [])[:12]) or '(none)'}\n"
            f"PRODUCTION LESSONS: {json.dumps(lesson_lines, ensure_ascii=False) if lesson_lines else '(none yet)'}\n\n"
            + (
                "APPROVED FEW-SHOT REPAIRS (learn the editor's reasoning, do not copy wording):\n"
                + WriterFeedbackService.format_examples((feedback_examples or [])[:3])
                + "\n\n"
                if feedback_examples
                else ""
            )
            + "32-PAGE PHYSICAL ARC\n"
            + "\n".join(
                f"- {item['beat']}: physical p{item['physical_pages'][0]}-{item['physical_pages'][-1]} "
                f"(story p{item['story_pages'][0]}-{item['story_pages'][-1]}), "
                f"temp {item['temperature']}/5 - {item['directive']}"
                for item in page_map
            )
            + "\n\n"
            f"SELECTED DOUBLE SPREADS: story pages {', '.join(str(p) for p in spread_pages) or '(none)'} "
            "open as facing-page spreads; the text lives on the reading-side page and the other half is pure art.\n\n"
            "CRAFT CONTRACT\n"
            + "\n".join(f"- {item}" for item in constraints)
            + "\n\n"
            f"PAGE-TURN HOOKS: end story pages {', '.join(str(p) for p in page_turn_pages)} "
            "with a concrete turn, question, surprise or unfinished action.\n"
            "DRAFT FORMAT: write page markers exactly as 'PAGE 1:', 'PAGE 2:', ... "
            f"'PAGE {brief.page_count}:'. Put the story text after each marker. "
            "Do not return JSON in this step. Do not add a title page, copyright page, "
            "author note, back cover or any page outside the story."
        )
        return {
            "system": system,
            "user": user,
            "page_map": page_map,
            "page_pacing": pacing,
            "selected_spreads": spread_pages,
            "reading_direction": brief.reading_direction,
            "constraints": constraints,
            "word_window": [low, high],
            "hard_word_limit": HARD_WORD_LIMIT,
            "refrain_range": [REFRAIN_MIN, REFRAIN_MAX],
            "publisher_contract": publisher,
            "narrative_form": skill_context["narrative_form"],
            "narrative_form_source": skill_context["narrative_form_source"],
        }

    def critique_and_guide(self, pages: List[Dict[str, Any]], brief: StoryBrief) -> CraftCritique:
        low, high = self.word_window(brief)
        notes: List[CraftNote] = []
        sensory = SENSORY_BY_LANGUAGE.get(brief.language, SENSORY_WORDS)
        max_sentences = int(brief.style_bible.get("max_sentences_per_page", 4))
        seen_text: Dict[str, int] = {}
        openers: Dict[str, int] = {}
        refrain_total = 0
        refrain_page_counts: Dict[int, int] = {}

        for item in pages:
            page = int(item.get("page", 0))
            text = str(item.get("text", "")).strip()
            scene = str(item.get("scene", "")).strip()
            words = text.split()
            count = len(words)

            if not text:
                notes.append(CraftNote(page, "empty_page", "critical", "page has no text"))
                continue

            if count < max(1, low - WORD_TOLERANCE):
                notes.append(
                    CraftNote(page, "too_short", "critical",
                              f"{count} words; craft floor is {low} (tolerance {WORD_TOLERANCE})")
                )
            elif count > HARD_WORD_LIMIT:
                notes.append(
                    CraftNote(page, "hard_word_limit", "critical",
                              f"{count} words; hard ceiling is {HARD_WORD_LIMIT}")
                )
            elif count > high + WORD_TOLERANCE:
                notes.append(
                    CraftNote(page, "above_target", "warning",
                              f"{count} words; target ceiling is {high} (tolerance {WORD_TOLERANCE})")
                )

            sentences = [s for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
            if len(sentences) > max_sentences:
                notes.append(
                    CraftNote(page, "too_many_sentences", "warning",
                              f"{len(sentences)} sentences; read-aloud ceiling is {max_sentences}")
                )

            lowered = text.lower()
            if not any(word in lowered for word in sensory):
                notes.append(
                    CraftNote(page, "no_sensory_detail", "warning",
                              "add one concrete sound, smell, texture, temperature or light detail")
                )

            if not scene or len(scene.split()) < 5:
                notes.append(
                    CraftNote(page, "missing_illustration_cue", "critical",
                              "illustration cue is missing or too thin")
                )

            if brief.refrain.lower() in lowered:
                occurrences = len(re.findall(re.escape(brief.refrain), text, flags=re.IGNORECASE))
                refrain_total += occurrences
                refrain_page_counts[page] = occurrences
                if occurrences > 1:
                    notes.append(
                        CraftNote(
                            page,
                            "refrain_repeated_page",
                            "critical",
                            "refrain appears more than once on this page",
                        )
                    )

            normalized = re.sub(r"\s+", " ", lowered).strip()
            if normalized in seen_text:
                notes.append(
                    CraftNote(page, "repeated_page", "critical",
                              f"page repeats page {seen_text[normalized]} word for word")
                )
            else:
                seen_text[normalized] = page

            first_word = (words[0].lower().strip(",.") if words else "")
            if first_word:
                openers[first_word] = openers.get(first_word, 0) + 1

            if page % 2 == 1:
                hook_ok = any(cue in lowered for cue in PAGE_TURN_CUES)
                if not hook_ok and text.endswith("."):
                    notes.append(
                        CraftNote(page, "weak_page_turn", "warning",
                                  "odd story page ends flat; add a concrete page-turn hook")
                    )

        if not (REFRAIN_MIN <= refrain_total <= REFRAIN_MAX):
            notes.append(
                CraftNote(0, "refrain_count", "warning",
                          f"refrain appears {refrain_total} times in the text; craft guidance is "
                          f"{REFRAIN_MIN}-{REFRAIN_MAX}")
            )

        if openers:
            top_word, top_count = max(openers.items(), key=lambda kv: kv[1])
            if top_count > max(2, len(pages) * 0.35):
                notes.append(
                    CraftNote(0, "repetitive_openers", "warning",
                              f"{top_count} pages start with '{top_word}'; vary sentence openings")
                )

        publisher = brief.publisher_contract or {}
        if publisher:
            from app.services.publisher_contract_service import (
                PublisherContract,
                PublisherContractService,
            )

            contract = PublisherContract(
                age_band=str(publisher.get("age_band", brief.age_band)),
                total_words=tuple(publisher.get("total_words", (0, 10**9))),
                words_per_page=tuple(publisher.get("words_per_page", (1, HARD_WORD_LIMIT))),
                target_spreads=int(publisher.get("target_spreads", 13)),
                min_spreads=int(publisher.get("min_spreads", 12)),
                silent_spread=int(publisher.get("silent_spread", 1)),
                dialogue_max_ratio=float(publisher.get("dialogue_max_ratio", 0.4)),
                text_positions=list(publisher.get("text_positions", [])),
                spread_end_pages=list(publisher.get("spread_end_pages", [])),
                notes=list(publisher.get("notes", [])),
            )
            for finding in PublisherContractService().validate(
                pages, contract, require_silent=False
            ):
                notes.append(
                    CraftNote(
                        int(finding.get("page", 0) or 0),
                        str(finding["code"]),
                        "critical" if finding.get("severity") == "critical" else "warning",
                        str(finding["message"]),
                    )
                )

        critical_count = sum(1 for note in notes if note.severity == "critical")
        warning_count = sum(1 for note in notes if note.severity == "warning")
        score = max(0.0, 100.0 - critical_count * 12.0 - warning_count * 3.0)
        critical = critical_count > 0
        summary = (
            f"{critical_count} critical and {warning_count} warning notes; "
            f"craft score {score:.0f}/100"
        )
        return CraftCritique(score=score, critical=critical, notes=notes, summary=summary)

    def polish_prompt(
        self, draft: str, critique: CraftCritique, brief: StoryBrief
    ) -> Dict[str, str]:
        blueprint = self.build_craft_blueprint(brief)
        notes = "\n".join(
            f"- p{note.page} [{note.severity}] {note.code}: {note.message}"
            for note in critique.notes
        )
        user = (
            f"{blueprint['user']}\n\n"
            "REVISION TASK\n"
            "Revise the draft below. Keep the same page count and page markers. "
            "Fix only the noted pages unless a nearby page must change for continuity. "
            "Do not add front/back matter, commentary or JSON. Return the complete revised draft.\n\n"
            f"EDITOR NOTES\n{notes}\n\n"
            f"DRAFT\n{draft}"
        )
        return {"system": blueprint["system"], "user": user}

    @staticmethod
    def parse_draft_pages(text: str) -> List[Dict[str, Any]]:
        """Parse a free draft's PAGE N: markers without imposing JSON."""
        pattern = re.compile(
            r"(?im)^\s*(?:page|p)\s*(\d+)\s*[:\-—]\s*(.*?)(?=^\s*(?:page|p)\s*\d+\s*[:\-—]|\Z)",
            re.DOTALL,
        )
        pages: List[Dict[str, Any]] = []
        for match in pattern.finditer(text or ""):
            body = re.sub(r"\s+", " ", match.group(2)).strip()
            if body:
                pages.append({"page": int(match.group(1)), "text": body})
        return pages
