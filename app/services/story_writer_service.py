"""Story Writer — executes a StoryBrief, page by page.

Two modes, same output contract:

* **LLM mode** (production): Ollama serves the locked Gemma 4 writer model. The
  writer first drafts freely, then extracts a flat Pydantic page list, and polishes
  against page-specific craft notes. See ``app/services/llm_client.py`` and
  ``app/services/picture_book_craft_tool.py``.
* **Offline mode** (development only): a deterministic scaffold writer that obeys
  the same brief. ``STRICT_PRODUCTION`` refuses it unless ``--demo`` is explicit.

Output contract (consumed by prompts → layout → PDF):

    {"title": str, "pages": [{"page": int, "text": str, "scene": str,
                              "beat": str, "refrain": bool, "word_count": int}]}
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from app.config import strict_production_enabled
from app.services.language_policy import SCAFFOLD_LANGUAGES, language_name
from app.services.literary_editor_service import edit_story, literary_editor_enabled
from app.services.llm_client import (
    LLMClient,
    LLMError,
    extract_json,
    get_llm,
    strip_thinking_tags,
)
from app.services.character_card_service import CharacterCardService
from app.services.editorial_review_service import BANNED, BANNED_BY_LANGUAGE
from app.services.manuscript_quality_service import (
    ManuscriptQualityReport,
    ManuscriptQualityService,
)
from app.services.picture_book_craft_tool import CraftCritique, PictureBookCraftTool
from app.services.production_lessons_service import ProductionLessonsService
from app.services.writer_feedback_service import WriterFeedbackService
from app.services.story_director_service import Beat, StoryBrief


class ManuscriptRejected(LLMError):
    """A gate rejection that still carries the complete rejected manuscript."""

    def __init__(self, message: str, payload: Dict[str, Any]) -> None:
        super().__init__(message)
        self.payload = payload


class StoryPageItem(BaseModel):
    """Flat extraction target. Do not add nested page/scene objects."""

    page: int = Field(ge=1)
    text: str = ""
    scene: str = ""
    beat: str = ""
    refrain: bool = False


STORY_PAGE_LIST = TypeAdapter(List[StoryPageItem])


@dataclass
class WrittenPage:
    page: int
    text: str
    scene: str
    beat: str
    refrain: bool = False

    @property
    def word_count(self) -> int:
        return len(self.text.split())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "page": self.page,
            "text": self.text,
            "scene": self.scene,
            "beat": self.beat,
            "refrain": self.refrain,
            "word_count": self.word_count,
        }


# Offline scaffold: two or three sentences that respect the age-band word budget,
# carry one sensory detail, and end on a small page-turn hook. This is a scaffold that
# keeps the factory runnable without a model — not a substitute for a real writer.
SCAFFOLD: Dict[str, Dict[str, List[str]]] = {
    "hollow": {
        "text": [
            "{name} lives where the {place} hums all day long. Every morning {name} counts the "
            "{place} and finds one space still empty. The wind smells of wet moss and warm stone.",
            "The {place} is busy and bright, and everyone has a job to do. {name} has a job too: "
            "counting the spaces. One of them stays quiet and empty all morning.",
        ],
        "scene": [
            "wide establishing shot of {name} inside the {place}, one clearly empty space in frame, "
            "warm dappled morning light",
            "medium shot of {name} counting along the {place}, calm palette, soft depth of field",
        ],
    },
    "inciting": {
        "text": [
            "Then a {object} flickers once, then twice, and will not stay quiet. It sounds like a "
            "secret that has decided to be found, and {name}'s hands feel suddenly warm.",
            "A small sound arrives from the far edge of the {place}. It is thin and bright, like a "
            "bell underwater, and it keeps saying the same three notes.",
        ],
        "scene": [
            "close on the {object} glowing, {name}'s hand reaching in, light on the fingertips",
            "low angle from the grass, the {object} pulsing light across {name}'s face",
        ],
    },
    "refusal": {
        "text": [
            "{name} takes the safe path instead, the one that smells of warm bread and soap. It is "
            "quiet there, and kind, and it leads away from the small bright sound.",
            "The safe path has a gate, and the gate has a latch, and the latch is easy to close. "
            "{name} closes it gently, and the sound gets smaller behind the wood.",
        ],
        "scene": [
            "the safe path, cosy and enclosed, {name} small at the edge of the frame, lantern dim",
            "over-the-shoulder shot of the closing gate, the {object} dim behind the wood",
        ],
    },
    "first_attempt": {
        "text": [
            "{name} opens the gate again and tries. The {object} slips, rolls, and the wind takes the "
            "light into the tall grass, and {name}'s hands feel suddenly too small.",
            "The first try goes wrong in a very small way. A wet root, a turned ankle, a lantern on "
            "its side, and then the {place} looks much bigger than it did at breakfast.",
        ],
        "scene": [
            "dynamic shot of the {object} rolling away, motion in the grass, hair lifted by wind",
            "close on {name}'s empty hands on wet ground, shallow focus, cool shadows",
        ],
    },
    "dark_moment": {
        "text": [
            "The {place} goes grey and still. {name} sits down in the cold and listens to nothing at "
            "all, and the waiting feels longer than the whole morning.",
            "Grey light, grey grass, grey sound. {name} holds both knees and decides, very quietly, "
            "that maybe the light was never meant for small hands. The {place} listens.",
        ],
        "scene": [
            "desaturated wide shot, {name} sitting alone, the {place} muted and quiet",
            "high angle, {name} very small in a wide grey field, single cool light source",
        ],
    },
    "turn": {
        "text": [
            "Then {friend} leans close, warm as a pocket, and shows {name} that the light was never "
            "gone. A small voice says the true thing out loud, and the grey begins to lift.",
            "{friend} does not argue. {friend} simply stays, and hums, and the hum makes a shape in "
            "the grey that {name} can finally see. The {place} listens.",
        ],
        "scene": [
            "two-shot, {friend} beside {name}, a warm glow held between them",
            "warm close-up of {friend} speaking, colour returning to the palette",
        ],
    },
    "climax": {
        "text": [
            "{name} chooses the harder kindness and steps forward while the {place} holds its breath. "
            "The {object} answers with light that spills out across the wet ground.",
            "There is a cost, and {name} pays it: one step, then another, with the {object} held out "
            "where anyone could take it. The {place} brightens like a held breath let go.",
        ],
        "scene": [
            "heroic but gentle shot, {name} stepping forward, light spilling across the ground",
            "the {place} lit from within, {name} at the centre of the glow, warm rim light",
        ],
    },
    "resolution": {
        "text": [
            "The empty space fills, and the {place} hums a warmer note than before. Everyone can see "
            "it now: the light was made by one small choice.",
            "The neighbours come with quiet hands and warm bread, and the {place} is full of small "
            "noises again. Nobody says the lesson out loud, and everyone understands it.",
        ],
        "scene": [
            "wide warm shot of the filled space, {name} and {friend} together, full saturation",
            "medium shot of the {place} restored, soft evening light, shared warmth",
        ],
    },
    "image_of_hope": {
        "text": [
            "That night {name} counts the {place} again, and every space is full. The {object} keeps "
            "one soft spark inside it, for the next small hand.",
            "The {place} settles into its evening sound, and {name} leaves the gate open a little. "
            "The {object} keeps one soft spark, just in case someone small needs it.",
        ],
        "scene": [
            "final wide shot echoing page one, now complete, dusk palette, open gate",
            "close on the {object} resting in warm dark, one soft spark kept inside",
        ],
    },
}


# Authored refrain variants for the explicit demo scaffold. These are complete
# sentences, not runtime padding; production never uses this path.
SCAFFOLD_REFRAIN: Dict[str, str] = {
    beat: rows["text"][0] + ' "{refrain}"'
    for beat, rows in SCAFFOLD.items()
}



class StoryWriterService:
    MAX_ATTEMPTS = 3
    MAX_POLISH_ROUNDS = 4
    MAX_PAGE_REPAIR_ROUNDS = 7

    def __init__(
        self,
        llm: Optional[LLMClient] = None,
        strict: Optional[bool] = None,
        craft: Optional[PictureBookCraftTool] = None,
        feedback: Optional[WriterFeedbackService] = None,
    ) -> None:
        self.llm = llm or get_llm()
        self.strict = strict_production_enabled() if strict is None else strict
        self.craft = craft or PictureBookCraftTool()
        self.quality = ManuscriptQualityService()
        self.lessons = ProductionLessonsService()
        self.feedback = feedback or WriterFeedbackService()

    # ------------------------------------------------------------------ public
    def write(
        self,
        brief: StoryBrief,
        idea: Optional[Dict[str, Any]] = None,
        characters: Optional[List[Dict[str, Any]]] = None,
        use_llm: bool = True,
        allow_offline: bool = False,
        continuity_llm: bool = False,
    ) -> Dict[str, Any]:
        idea = idea or {}
        characters = CharacterCardService.approve(characters) if characters else []
        idea = {**idea, "characters": characters} if characters else idea

        if self.strict and not allow_offline:
            if not use_llm:
                raise LLMError(
                    "STRICT_PRODUCTION refuses the offline scaffold; pass --demo only for a demo draft"
                )
            if not self.llm.available:
                raise LLMError(
                    "STRICT_PRODUCTION requires Ollama and the locked writer model "
                    f"{getattr(self.llm, 'model', 'gemma4:31b-it-q4_K_M')}"
                )
            self.llm.require_writer_model()

        if use_llm and self.llm.available:
            try:
                pages, critique, quality = self._write_with_llm(
                    brief, idea, characters, continuity_llm=continuity_llm
                )
                editor_report: Dict[str, Any] = {}
                if literary_editor_enabled():
                    checked: Dict[str, Any] = {}

                    def passes_gates(candidate: List[WrittenPage]) -> bool:
                        rows = [p.to_dict() for p in candidate]
                        checked["craft"] = self.craft.critique_and_guide(rows, brief)
                        checked["quality"] = self.quality.evaluate(
                            rows, brief, idea=idea, characters=characters,
                            craft=checked["craft"], llm=self.llm, use_llm=continuity_llm,
                        )
                        return checked["quality"].passed

                    pages, editor_report = edit_story(self.llm, pages, brief, passes_gates)
                    if editor_report["applied"]:
                        critique, quality = checked["craft"], checked["quality"]
                return {
                    "literary_editor": editor_report,
                    "mode": "llm",
                    "provider": self.llm.provider,
                    "model": self.llm.model,
                    "title": brief.title,
                    "pages": [p.to_dict() for p in pages],
                    "brief": brief.to_dict(),
                    "characters": characters,
                    "character_cards": characters,
                    "idea": idea,
                    "central_object": idea.get("central_object", ""),
                    "craft": critique.to_dict(),
                    "quality": quality.to_dict(),
                    "strict": self.strict,
                }
            except (LLMError, ValueError) as exc:
                if self.strict and not allow_offline:
                    if isinstance(exc, LLMError):
                        raise
                    raise LLMError(f"strict production writer failed: {exc}") from exc
                fallback_reason = f"LLM failed ({exc}); used offline scaffold"
        else:
            if self.strict and not allow_offline:
                raise LLMError(
                    "STRICT_PRODUCTION requires a live Ollama writer; the offline scaffold is disabled"
                )
            fallback_reason = "LLM not configured; used offline scaffold"

        pages = self._write_offline(brief, idea, characters)
        critique = self.craft.critique_and_guide([p.to_dict() for p in pages], brief)
        notice = fallback_reason
        if brief.language not in SCAFFOLD_LANGUAGES:
            notice = (
                f"{fallback_reason}. The offline scaffold writes English only, so this draft is English "
                f"even though the brief asks for {language_name(brief.language)}: configure LLM_* "
                "to get a native German/Spanish manuscript."
            )
        return {
            "mode": "offline" if brief.language in SCAFFOLD_LANGUAGES else "offline_en_fallback",
            "provider": None,
            "model": None,
            "title": brief.title,
            "pages": [p.to_dict() for p in pages],
            "brief": brief.to_dict(),
            "characters": characters,
            "character_cards": characters,
            "idea": idea,
            "central_object": idea.get("central_object", ""),
            "craft": critique.to_dict(),
            "strict": self.strict,
            "notice": notice,
        }

    def translate_pages(self, pages: List[Dict[str, Any]], target_language: str) -> Optional[List[str]]:
        """Translate page text into the second language for a bilingual edition.

        Returns ``None`` when no LLM is available or the model does not return a
        complete page-aligned translation. The caller decides whether to fall back.
        """
        target = (target_language or "").strip().lower()
        if not target or not self.llm.available:
            return None
        source_pages = [
            {"page": int(page.get("page", index + 1)), "text": str(page.get("text", "") or "")}
            for index, page in enumerate(pages)
        ]
        system = (
            "You are a professional children's-book translator. Translate every page into "
            f"{language_name(target)}. Preserve meaning, read-aloud rhythm, refrain wording and "
            "the page order. Return only a flat JSON array."
        )
        user = (
            f"Translate exactly {len(source_pages)} pages into {language_name(target)} ({target}).\n"
            'Schema: [{"page":1,"text":"..."}, ...]\n'
            "Do not merge, split, omit or add pages. Do not add commentary.\n\n"
            f"PAGES:\n{json.dumps(source_pages, ensure_ascii=False)}"
        )
        try:
            result = self.llm.complete(system, user, max_tokens=6000, json_mode=False)
            payload = extract_json(result.text)
            if not isinstance(payload, list):
                return None
            by_page = {
                int(item.get("page")): str(item.get("text", "") or "").strip()
                for item in payload
                if isinstance(item, dict) and item.get("page") is not None
            }
            if len(by_page) != len(source_pages):
                return None
            translated = [by_page[index + 1] for index in range(len(source_pages))]
            if any(not text for text in translated):
                return None
            return translated
        except (LLMError, ValueError, TypeError):
            return None

    # -------------------------------------------------------------------- LLM
    def _write_with_llm(
        self,
        brief: StoryBrief,
        idea: Dict[str, Any],
        characters: List[Dict[str, Any]],
        continuity_llm: bool = False,
    ) -> tuple[List[WrittenPage], CraftCritique, ManuscriptQualityReport]:
        blueprint = self.craft.build_craft_blueprint(
            brief,
            idea,
            characters,
            lessons=self.lessons.summary(),
            feedback_examples=self.feedback.best_examples(3),
        )
        draft = self._free_draft(
            blueprint["system"],
            blueprint["user"] + "\n\nWrite the complete story now, using the page markers.",
        )
        pages = self._structure_draft(draft, brief)
        critique = self.craft.critique_and_guide([p.to_dict() for p in pages], brief)
        quality = self.quality.evaluate(
            [p.to_dict() for p in pages],
            brief,
            idea=idea,
            characters=characters,
            craft=critique,
            llm=self.llm,
            use_llm=continuity_llm,
        )

        # Repair only the pages the gate flagged. Rewriting all 24 pages for one
        # weak page wastes GPU time and risks changing pages that already pass.
        if self.strict and not quality.passed:
            pages, critique, quality = self._repair_flagged_pages(
                brief, idea, characters, pages, critique, quality
            )
        if self.strict and not quality.passed:
            errors = [
                f"p{f.page}: {f.message}"
                for f in quality.findings
                if f.severity == "error"
            ]
            warnings = [
                f"p{note.page} [{note.code}] {note.message}"
                for note in critique.notes
                if note.severity == "warning"
            ]
            message = (
                "manuscript rejected by the literary gate after "
                f"{self.MAX_PAGE_REPAIR_ROUNDS} targeted page repair round(s): "
                f"craft {critique.score:.1f}/100, "
                f"{sum(1 for note in critique.notes if note.severity == 'warning')} warnings, "
                f"{len(errors)} errors"
                + (f" | errors: {'; '.join(errors)}" if errors else "")
                + (f" | craft: {'; '.join(warnings)}" if warnings else "")
            )
            payload = {
                "status": "rejected",
                "reason": message,
                "mode": "llm",
                "provider": self.llm.provider,
                "model": self.llm.model,
                "title": brief.title,
                "pages": [page.to_dict() for page in pages],
                "brief": brief.to_dict(),
                "characters": characters,
                "craft": critique.to_dict(),
                "quality": quality.to_dict(),
                "errors": [finding.to_dict() for finding in quality.findings if finding.severity == "error"],
                "warnings": [
                    note.to_dict()
                    for note in critique.notes
                    if note.severity == "warning"
                ] + list(quality.to_dict().get("warnings") or []),
                "critical": [
                    note.to_dict()
                    for note in critique.notes
                    if note.severity == "critical"
                ],
                "metrics": quality.metrics,
            }
            raise ManuscriptRejected(message, payload)
        return pages, critique, quality

    def _repair_flagged_pages(
        self,
        brief: StoryBrief,
        idea: Dict[str, Any],
        characters: List[Dict[str, Any]],
        pages: List[WrittenPage],
        critique: CraftCritique,
        quality: ManuscriptQualityReport,
    ) -> tuple[List[WrittenPage], CraftCritique, ManuscriptQualityReport]:
        """Repair only the pages the gate flagged, instead of asking for all 24 again."""
        low, high = self.craft.word_window(brief)
        max_sentences = int(brief.style_bible.get("max_sentences_per_page", 4))
        refrain_pages = set(self.craft.refrain_pages(brief))
        page_turn_pages = set(self.craft.page_turn_pages(brief))
        sensory_words = self.quality.sensory_words(brief.language)
        cards = [CharacterCardService.normalise(character) for character in characters]
        character_cards = CharacterCardService.prompt_block(cards)
        mystery_pages = {
            int(finding.page)
            for finding in quality.findings
            if finding.code == "open_mystery" and finding.page
        }

        for _ in range(self.MAX_PAGE_REPAIR_ROUNDS):
            issues: Dict[int, List[str]] = {}
            for finding in quality.findings:
                if finding.page:
                    issues.setdefault(int(finding.page), []).append(finding.message)
                    continue
                phrase = re.search(r"phrase repeated \d+ times: '(.+?)'", finding.message)
                if phrase:
                    needle = phrase.group(1).lower()
                    for page in pages:
                        if needle in page.text.lower():
                            issues.setdefault(page.page, []).append(
                                f"remove the repeated phrase '{phrase.group(1)}'"
                            )
                descriptor = re.search(r"descriptor '(.+?)' appears", finding.message)
                if descriptor:
                    word = descriptor.group(1).lower()
                    for page in pages:
                        if re.search(rf"\b{re.escape(word)}\b", page.text.lower()):
                            issues.setdefault(page.page, []).append(
                                f"replace or remove the overused descriptor '{word}'"
                            )
                opener = re.search(r"pages start with '(.+?)'", finding.message)
                if opener:
                    word = opener.group(1).lower()
                    for page in pages:
                        if page.text.lower().startswith(word):
                            issues.setdefault(page.page, []).append(
                                f"vary the sentence opening away from '{word}'"
                            )
                if finding.code == "central_object_missing":
                    issues.setdefault(1, []).append(finding.message)
                if finding.code in {"refrain_total", "refrain_count"}:
                    refrain_count = int(quality.metrics.get("refrain_count", 0) or 0)
                    used_pages = set(int(p) for p in (quality.metrics.get("refrain_pages") or {}))
                    if refrain_count < 2:
                        needed = 2 - refrain_count
                        targets = [p for p in sorted(refrain_pages) if p not in used_pages][:needed]
                        for page_no in targets:
                            issues.setdefault(page_no, []).append(finding.message)
                    else:
                        for page in pages:
                            if page.page in used_pages:
                                issues.setdefault(page.page, []).append(finding.message)
                if finding.code == "character_type_conflict":
                    match = re.search(r"text \[(.+?)\]", finding.message)
                    wrong_terms = re.findall(r"'(.+?)'", match.group(1)) if match else []
                    for page in pages:
                        if any(re.search(rf"\b{re.escape(term)}s?\b", page.text, re.I) for term in wrong_terms):
                            issues.setdefault(page.page, []).append(finding.message)
                if finding.code == "unregistered_character":
                    match = re.search(r"character '(.+?)'", finding.message)
                    if match:
                        for page in pages:
                            if re.search(rf"\b{re.escape(match.group(1))}\b", page.text, re.I):
                                issues.setdefault(page.page, []).append(finding.message)
                if finding.code == "attribute_conflict":
                    match = re.search(r"'s (\w+) is described", finding.message)
                    if match:
                        for page in pages:
                            if re.search(rf"\b{re.escape(match.group(1))}\b", page.text, re.I):
                                issues.setdefault(page.page, []).append(finding.message)
            for note in critique.notes:
                if note.page:
                    issues.setdefault(int(note.page), []).append(f"[{note.code}] {note.message}")

            if not issues:
                break

            banned_phrases = self._banned_phrases(quality)
            mystery_pages |= {
                int(finding.page)
                for finding in quality.findings
                if finding.code == "open_mystery" and finding.page
            }
            for page_no in sorted(issues)[:12]:
                page = next((item for item in pages if item.page == page_no), None)
                if page is None:
                    continue
                current_words = len(page.text.split())
                refrain_rule = (
                    f'include the refrain exactly once: "{brief.refrain}"'
                    if page_no in refrain_pages
                    else f'do not use the refrain "{brief.refrain}" on this page'
                )
                if page_no in mystery_pages:
                    hook_rule = (
                        "end on a concrete sound, surprise or unfinished action; "
                        "do not ask a question about a secret or hidden thing"
                    )
                elif page_no in page_turn_pages:
                    hook_rule = (
                        "end on a concrete page-turn hook (question, surprise, sound or unfinished action), "
                        "not a flat period"
                    )
                else:
                    hook_rule = "end on a complete sentence"
                system = (
                    "You are a precise children's picture-book line editor. "
                    "Rewrite only the requested page. Return only the page marker and text."
                )
                previous = next((item for item in pages if item.page == page_no - 1), None)
                following = next((item for item in pages if item.page == page_no + 1), None)
                user = (
                    f"PAGE {page_no} of {brief.page_count}\n"
                    f"TITLE: {brief.title}\nAGE BAND: {brief.age_band}\n"
                    f"CHARACTER CARDS:\n{character_cards or '(none)'}\n\n"
                    f"PRODUCTION LESSONS:\n"
                    f"{chr(10).join(self.lessons.prompt_lines()) or '(none yet)'}\n\n"
                    f"APPROVED FEW-SHOT REPAIRS:\n"
                    f"{WriterFeedbackService.format_examples(self.feedback.best_examples(2)) or '(none yet)'}\n\n"
                    f"PREVIOUS PAGE CONTEXT:\n{previous.text if previous else '(none)'}\n\n"
                    f"NEXT PAGE CONTEXT:\n{following.text if following else '(none)'}\n\n"
                    f"CURRENT TEXT ({current_words} words):\n{page.text}\n\n"
                    f"ILLUSTRATION CUE:\n{page.scene}\n\n"
                    "DEFECTS TO FIX:\n"
                    + "\n".join(f"- {issue}" for issue in issues[page_no][:12])
                    + "\n\nBANNED REPEATED PHRASES (never use any):\n"
                    + ("\n".join(f"- {phrase}" for phrase in banned_phrases) or "- none")
                    + f"\n\nHARD RULES\n"
                    f"- Write {low}-{high} words and no more than {max_sentences} sentences. "
                    "Count the words before answering; never add filler to reach the floor.\n"
                    "- Include one concrete sensory detail (sound, smell, texture, temperature or light).\n"
                    f"- {hook_rule}.\n"
                    f"- {refrain_rule}.\n"
                    "- No semicolons, no ellipses, no lower-case character names, no direct moral sentence.\n"
                    "- Do not reuse a phrase from another page; vary the sentence opening.\n"
                    "- If this page opens a secret, hidden object or mystery, resolve it later in the book; "
                    "never leave an opened mystery unresolved.\n"
                    + (
                        "- Do not use 'a secret', 'hidden', 'mystery', 'hiding' or 'treasure' on this page; "
                        "replace the hint with a concrete action, object or observation.\n"
                        if page_no in mystery_pages
                        else ""
                    )
                    + "- Keep the same story facts, character, central object and scene.\n"
                    f"Return exactly: PAGE {page_no}: <rewritten text>"
                )
                try:
                    result = self.llm.complete(
                        system, user, temperature=0.55, top_p=0.9, max_tokens=800,
                        num_ctx=getattr(self.llm, "num_ctx", None),
                    )
                except LLMError as exc:
                    print(f"[writer] page {page_no} repair skipped: {exc}", flush=True)
                    continue
                match = re.search(
                    rf"(?im)^\s*PAGE\s*{page_no}\s*[:\-—]\s*(.+)$",
                    strip_thinking_tags(result.text),
                )
                if not match:
                    continue
                replacement = self._clean(match.group(1))
                words = len(replacement.split())
                sentences = [s for s in re.split(r"(?<=[.!?])\s+", replacement) if s.strip()]
                refrain_count = len(
                    re.findall(re.escape(brief.refrain), replacement, flags=re.IGNORECASE)
                ) if brief.refrain else 0
                if not (
                    max(1, low - 4) <= words <= high + 4
                    and len(sentences) <= max_sentences
                ):
                    continue
                if any(phrase.lower() in replacement.lower() for phrase in banned_phrases):
                    continue
                if "..." in replacement or "…" in replacement:
                    continue
                if not any(word in replacement.lower() for word in sensory_words):
                    continue
                if page_no in mystery_pages and re.search(
                    r"\b(?:secret|hidden|mystery|hiding|treasure)\b", replacement, re.I
                ):
                    continue
                if page_no in refrain_pages and refrain_count != 1:
                    continue
                if page_no not in refrain_pages and refrain_count:
                    continue
                self.feedback.record_repair(
                    page=page_no,
                    system=system,
                    user=user,
                    rejected=page.text,
                    accepted=f"PAGE {page_no}: {replacement}",
                    issues=issues[page_no],
                    character_cards=cards,
                    book=brief.title,
                )
                page.text = replacement

            critique = self.craft.critique_and_guide([item.to_dict() for item in pages], brief)
            quality = self.quality.evaluate(
                [item.to_dict() for item in pages],
                brief,
                idea=idea,
                characters=characters,
                craft=critique,
                llm=self.llm,
                use_llm=False,
            )
            if quality.passed:
                break

        residual_codes = {
            finding.code
            for finding in quality.findings
            if finding.severity == "error"
            and finding.code in {"incomplete_sentence", "sentence_count", "unsafe_content"}
        }
        if residual_codes:
            banned_words = BANNED_BY_LANGUAGE.get(brief.language, BANNED)
            pages = self._repair_residual_pages(brief, pages, residual_codes, banned_words)

        critique = self.craft.critique_and_guide([item.to_dict() for item in pages], brief)
        quality = self.quality.evaluate(
            [item.to_dict() for item in pages],
            brief,
            idea=idea,
            characters=characters,
            craft=critique,
            llm=self.llm,
            use_llm=False,
        )
        return pages, critique, quality

    def _repair_residual_pages(
        self,
        brief: StoryBrief,
        pages: List[WrittenPage],
        codes: set[str],
        banned_words: set[str],
    ) -> List[WrittenPage]:
        """Rewrite pages that still miss sentence-count or completion rules."""
        low, high = self.craft.word_window(brief)
        max_sentences = int(brief.style_bible.get("max_sentences_per_page", 4))
        sensory_words = self.quality.sensory_words(brief.language)
        for page in pages:
            if "incomplete_sentence" in codes and not re.search(r"\.{3,}|…", page.text):
                continue
            sentences = [s for s in re.split(r"(?<=[.!?])\s+", page.text) if s.strip()]
            if "sentence_count" in codes and len(sentences) <= max_sentences:
                continue
            page_banned = sorted(
                word for word in banned_words
                if re.search(rf"\b{re.escape(word)}\b", page.text, re.I)
            )
            if "unsafe_content" in codes and not page_banned:
                continue
            banned_line = (
                f" Never use these words: {', '.join(page_banned)}." if page_banned else ""
            )
            system = (
                "You are a precise children's picture-book line editor. "
                "Return only the rewritten page text."
            )
            user = (
                f"CURRENT PAGE:\n{page.text}\n\n"
                f"Rewrite this page in {low}-{high} words and at most {max_sentences} sentences. "
                "Keep one concrete sensory detail, the same characters and the same action. "
                "End with a complete sentence and a concrete page-turn hook. "
                "Never use an ellipsis or three dots." + banned_line
            )
            for _ in range(3):
                try:
                    result = self.llm.complete(
                        system, user, temperature=0.4, top_p=0.9, max_tokens=300,
                        num_ctx=getattr(self.llm, "num_ctx", None),
                    )
                except LLMError:
                    break
                candidate = self._clean(strip_thinking_tags(result.text)).strip('"\' ')
                words = len(candidate.split())
                candidate_sentences = [
                    item for item in re.split(r"(?<=[.!?])\s+", candidate) if item.strip()
                ]
                if "..." in candidate or "…" in candidate:
                    continue
                if not (max(1, low - 4) <= words <= high + 4):
                    continue
                if len(candidate_sentences) > max_sentences:
                    continue
                if not candidate.endswith((".", "!", "?")):
                    continue
                if not any(word in candidate.lower() for word in sensory_words):
                    continue
                if any(
                    re.search(rf"\b{re.escape(word)}\b", candidate, re.I)
                    for word in page_banned
                ):
                    continue
                page.text = candidate
                break
        return pages

    def _repair_scene_cues(self, pages: List[WrittenPage]) -> List[WrittenPage]:
        """Ask the writer model to make an illustration cue visual, not a copy.

        There is deliberately no deterministic fallback: if the model cannot
        produce a valid cue, the page keeps its original cue and the gate is
        allowed to reject it.
        """
        if not getattr(self.llm, "available", False):
            return pages
        for page in pages:
            if len(self._overlap(page.text, page.scene)) < 4:
                continue
            prompt = (
                "Rewrite the illustration cue for this picture-book page. "
                "Do not repeat more than three content words from the page text. "
                "Add a camera angle, light, background detail and character expression. "
                "Keep the same action and characters. Return only the cue, 10-25 words."
            )
            user = (
                f"PAGE TEXT:\n{page.text}\n\nCURRENT CUE:\n{page.scene}\n\n"
                "Return one illustration cue only."
            )
            for _ in range(2):
                try:
                    result = self.llm.complete(
                        prompt, user, temperature=0.4, top_p=0.9, max_tokens=160,
                        num_ctx=getattr(self.llm, "num_ctx", None),
                    )
                except LLMError:
                    break
                candidate = self._clean(result.text).strip('"\' ')
                if (
                    len(candidate.split()) >= 5
                    and len(self._overlap(page.text, candidate)) < 4
                ):
                    page.scene = candidate
                    break
        return pages

    @staticmethod
    def _overlap(text: str, scene: str) -> set:
        pattern = re.compile(r"[a-zA-Z']+")
        left = {word.lower() for word in pattern.findall(text or "") if len(word) > 3}
        right = {word.lower() for word in pattern.findall(scene or "") if len(word) > 3}
        return left & right

    def _revise_manuscript(
        self,
        brief: StoryBrief,
        idea: Dict[str, Any],
        characters: List[Dict[str, Any]],
        pages: List[WrittenPage],
        quality: ManuscriptQualityReport,
        round_number: int,
    ) -> str:
        issues = [
            f"p{finding.page}: {finding.message}" if finding.page else finding.message
            for finding in quality.findings
        ]
        issues.extend(
            f"p{note.get('page')} [{note.get('code')}]: {note.get('message')}"
            for note in quality.craft.get("warnings", [])
        )
        issues.extend(
            f"p{note.get('page')} [{note.get('code')}]: {note.get('message')}"
            for note in quality.craft.get("critical_notes", [])
        )
        cards = [CharacterCardService.normalise(character) for character in characters]
        character_cards = CharacterCardService.prompt_block(cards)
        refrain_pages = self._refrain_pages(brief)
        page_turn_pages = self.craft.page_turn_pages(brief)
        banned_phrases = self._banned_phrases(quality)
        current = "\n".join(
            f"PAGE {page.page}: {page.text}\nSCENE: {page.scene}" for page in pages
        )
        system = (
            "You are a senior children's picture-book author and editor. "
            "Rewrite the complete manuscript in natural, read-aloud English. "
            "Never paste stock phrases, never add filler, and never change the facts to satisfy a checker."
        )
        user = (
            f"REVISION TASK round {round_number}\n"
            f"TITLE: {brief.title}\nLOGLINE: {brief.logline}\n"
            f"AGE BAND: {brief.age_band}\n"
            f"REFRAIN: \"{brief.refrain}\" (2-4 total occurrences, never twice on one page)\n"
            f"REFRAIN PAGES (exactly these, one use each, nowhere else): "
            f"{', '.join(str(page) for page in refrain_pages)}\n"
            f"PAGE-TURN HOOK PAGES: {', '.join(str(page) for page in page_turn_pages)}\n"
            f"BANNED REPEATED PHRASES (never use any): "
            f"{'; '.join(banned_phrases) or '(none yet)'}\n"
            f"CHARACTER CARDS (exact visual facts):\n{character_cards or '(none)'}\n\n"
            "CURRENT MANUSCRIPT\n"
            f"{current}\n\n"
            "DEFECTS TO FIX (fix every one; do not add any other change):\n"
            + "\n".join(f"- {issue}" for issue in issues[:40])
            + "\n\n"
            "RULES\n"
            "- Keep the same 24 story pages and the same page numbers.\n"
            "- Complete sentences only: no ellipses, no semicolons, no lower-case names.\n"
            "- Do not state the lesson directly; show it through action.\n"
            f"- End pages {', '.join(str(page) for page in page_turn_pages)} with a concrete "
            "question, surprise, sound or unfinished action; all other pages end on a complete sentence.\n"
            "- Vary sensory details; never reuse a descriptive phrase, adjective or sensory clause across pages.\n"
            "- If a page opens a secret, hidden object or mystery, reveal, find or open it later in the book; "
            "never leave it unresolved.\n"
            "- Keep the central object, animal/species and clothing exactly as the cards say.\n"
            f"- Use the refrain 2-4 times, only on pages {', '.join(str(page) for page in refrain_pages)}, "
            "once per page and nowhere else.\n\n"
            "Return only page markers in this exact format:\n"
            f"PAGE 1: ...\nPAGE 2: ...\n...\nPAGE {brief.page_count}: ...\n"
            "Do not return JSON in this step. Do not add commentary."
        )
        return self._free_draft(
            system,
            user,
            temperature=1.05,
            top_p=0.98,
            top_k=80,
        )

    def _free_draft(self, system: str, user: str, **kwargs: Any) -> str:
        result = self.llm.complete(
            system,
            user,
            max_tokens=6000,
            json_mode=False,
            num_ctx=getattr(self.llm, "num_ctx", None),
            **kwargs,
        )
        draft = strip_thinking_tags(result.text)
        if not draft.strip():
            raise ValueError("model returned an empty draft")
        return draft

    def _structure_draft(self, draft: str, brief: StoryBrief) -> List[WrittenPage]:
        system = (
            "You are a precise editorial data extractor. Return only a flat JSON array. "
            "Never nest page, scene or character objects inside another object."
        )
        base_user = (
            f"Convert the story draft into exactly {brief.page_count} flat JSON objects.\n"
            'Schema: [{"page":1,"text":"...","scene":"...","beat":"hollow","refrain":false}, ...]\n'
            f"Rules: page numbers must be 1..{brief.page_count}; keep the author's words; "
            "scene is one illustration sentence of at least eight words naming the character, "
            "action and place; beat is one of the brief beats; "
            "do not add front matter, back matter, commentary or markdown.\n\n"
            f"DRAFT:\n{draft}"
        )

        last_error = ""
        for _attempt in range(self.MAX_ATTEMPTS):
            user = base_user
            if last_error:
                user += (
                    "\n\nVALIDATION ERROR FROM PREVIOUS ATTEMPT:\n"
                    f"{last_error}\nReturn only corrected JSON."
                )
            result = self.llm.complete(
                system,
                user,
                max_tokens=6000,
                json_mode=False,
                num_ctx=getattr(self.llm, "num_ctx", None),
            )
            payload = extract_json(result.text)
            if isinstance(payload, dict):
                payload = payload.get("pages")
            if not isinstance(payload, list):
                last_error = "response did not contain a JSON array"
                continue
            try:
                items = STORY_PAGE_LIST.validate_python(payload)
                return self._normalise_items(items, brief)
            except ValidationError as exc:
                last_error = str(exc)
            except ValueError as exc:
                last_error = str(exc)

        raise ValueError(
            f"could not extract a valid flat story page list after {self.MAX_ATTEMPTS} attempts: "
            f"{last_error}"
        )

    def _normalise_items(self, items: List[StoryPageItem], brief: StoryBrief) -> List[WrittenPage]:
        if len(items) != brief.page_count:
            raise ValueError(f"expected {brief.page_count} pages, got {len(items)}")
        expected_pages = list(range(1, brief.page_count + 1))
        if [item.page for item in items] != expected_pages:
            raise ValueError(f"page numbers must be exactly 1..{brief.page_count}")

        pages: List[WrittenPage] = []
        for item in items:
            text = self._clean(item.text)
            scene = self._clean(item.scene)
            if not text:
                raise ValueError(f"page {item.page} has no story text; the writer must supply it")
            if len(scene.split()) < 5:
                repaired = self._repair_scene(item, text, brief)
                if not repaired:
                    raise ValueError(
                        f"page {item.page} needs a concrete illustration scene, "
                        "not a generic caption"
                    )
                scene = repaired
            pages.append(
                WrittenPage(
                    page=item.page,
                    text=text,
                    scene=scene,
                    beat=self._beat_for_page(brief, item.page),
                    refrain=brief.refrain.lower() in text.lower(),
                )
            )
        return pages

    def _repair_scene(self, item: StoryPageItem, text: str, brief: StoryBrief) -> str:
        """Turn a bare caption into one concrete, illustratable scene."""
        system = (
            "You are a children's picture-book art director. Rewrite the supplied "
            "scene as one concrete visual sentence: name the characters, the setting, "
            "and the visible action. Never describe text, speech bubbles, or camera "
            "instructions. Return only JSON: {\"scene\":\"...\"}."
        )
        user = (
            f"Book: {brief.title}\nPage {item.page} text: {text}\n"
            f"Current scene: {item.scene}\nReturn the improved scene."
        )
        try:
            result = self.llm.complete(
                system, user, max_tokens=200, json_mode=True, temperature=0.5
            )
            payload = extract_json(result.text)
            scene = str(
                (payload or {}).get("scene", "") if isinstance(payload, dict) else ""
            ).strip()
            if len(scene.split()) >= 5:
                return scene
        except Exception:
            pass
        return ""

    # ---------------------------------------------------------------- offline
    def _write_offline(
        self, brief: StoryBrief, idea: Dict[str, Any], characters: List[Dict[str, Any]]
    ) -> List[WrittenPage]:
        hero = next((c for c in characters if "explorer" in str(c.get("role", "")).lower()), None)
        friend = next((c for c in characters if c is not hero), None)
        name = (hero or {}).get("name") or idea.get("hero_name") or "The child"
        friend_name = (friend or {}).get("name") or "a small friend"
        place = self._place(idea)
        obj = self._object(idea)

        slots = {
            "name": name,
            "friend": friend_name,
            "place": place,
            "object": obj,
            "refrain": brief.refrain,
        }
        refrain_pages = self._refrain_pages(brief)
        pages: List[WrittenPage] = []
        for page_no in range(1, brief.page_count + 1):
            beat = self._beat_object_for_page(brief, page_no)
            variant = page_no % 2
            if page_no in refrain_pages:
                text = SCAFFOLD_REFRAIN[beat.name].format(**slots)
            else:
                text = SCAFFOLD[beat.name]["text"][variant].format(**slots)
            scene = SCAFFOLD[beat.name]["scene"][variant].format(**slots)
            pages.append(
                WrittenPage(
                    page=page_no,
                    text=text,
                    scene=scene,
                    beat=beat.name,
                    refrain=page_no in refrain_pages,
                )
            )
        return pages

    @staticmethod
    def _refrain_pages(brief: StoryBrief) -> List[int]:
        return PictureBookCraftTool.refrain_pages(brief)

    @staticmethod
    def _banned_phrases(quality: ManuscriptQualityReport) -> List[str]:
        metrics = quality.metrics or {}
        return [
            str(row.get("phrase", ""))
            for row in metrics.get("ngrams", [])
            if int(row.get("count", 0)) > 2 and str(row.get("phrase", "")).strip()
        ][:12]

    @staticmethod
    def _clean(text: str) -> str:
        text = strip_thinking_tags(text)
        text = re.sub(r"^\s*(?:page|p)\s*\d+\s*[:\-—]\s*", "", text, flags=re.IGNORECASE)
        return re.sub(r"\s+", " ", text.replace("**", "")).strip()

    @staticmethod
    def _place(idea: Dict[str, Any]) -> str:
        setting = str(idea.get("setting", "forest")).lower()
        for word in ("forest", "river", "castle", "valley", "village", "sea", "mountain"):
            if word in setting:
                return word
        return "forest"

    @staticmethod
    def _object(idea: Dict[str, Any]) -> str:
        explicit = str(idea.get("central_object", "") or "").strip()
        if explicit:
            return explicit
        text = f"{idea.get('world', '')} {idea.get('premise', '')}".lower()
        for word in ("lantern", "wish", "map", "key", "bell", "star", "seed"):
            if word in text:
                return word
        return "lantern"

    @staticmethod
    def _beat_for_page(brief: StoryBrief, page: int) -> str:
        for beat in brief.beats:
            if page in beat.pages:
                return beat.name
        return brief.beats[-1].name

    @staticmethod
    def _beat_object_for_page(brief: StoryBrief, page: int) -> Beat:
        for beat in brief.beats:
            if page in beat.pages:
                return beat
        return brief.beats[-1]
