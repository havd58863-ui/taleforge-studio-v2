"""Regression guard: the production writer may never inject fixed prose."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.services.llm_client import LLMResult, WRITER_MODEL
from app.services.manuscript_quality_service import (
    ManuscriptQualityReport,
    ManuscriptQualityService,
    QualityFinding,
)
from app.services.picture_book_craft_tool import PictureBookCraftTool
from app.services.story_director_service import StoryDirectorService
from app.services.story_writer_service import (
    ManuscriptRejected,
    StoryWriterService,
    WrittenPage,
)


class RewriteLLM:
    provider = "ollama"
    model = WRITER_MODEL
    num_ctx = 16384
    available = True

    def __init__(self) -> None:
        self.calls = []

    def complete(self, system, user, **kwargs):
        self.calls.append({"system": system, "user": user, **kwargs})
        return LLMResult(
            text="PAGE 1: Mara hears a bell and follows its clear note into the rain.",
            model=self.model,
            provider=self.provider,
            latency_ms=1,
        )

    def require_writer_model(self):
        return None


def _brief():
    return StoryDirectorService().build_trade_brief(
        {
            "title": "The Quiet Bell",
            "setting": "a rain-washed village",
            "world": "a village where every door has a bell",
            "premise": "Mara follows a bell to help a neighbour.",
            "central_object": "a small brass bell",
            "characters": [
                {"name": "Mara", "role": "child", "visual_summary": "girl in a yellow raincoat"},
            ],
        },
        4,
        8,
        refrain="Ring once, ring true.",
    )


def test_no_fixed_story_clauses_in_production_writer():
    root = Path(__file__).resolve().parents[1]
    writer = (root / "app/services/story_writer_service.py").read_text(encoding="utf-8")
    write_book = (root / "scripts/write_book.py").read_text(encoding="utf-8")
    forbidden = (
        "Then a floorboard creaks.",
        "a damp breeze touches her cheek",
        "She carries ",
        "drifts softly",
        "_finalise_gate",
        "_fit_clause",
        "_cap_page_sentences",
        "_trim_to_limit",
        "_enforce_refrain_contract",
        "_polish_remaining_errors",
        "_fallback_scene",
        "_softened_phrase",
        "_repeated_phrases",
        "_fallback_pages_from_draft",
        "The air smells of warm bread",
        "but it moved",
        "golden rim light",
        "synonyms =",
        "Storybook illustration for",
    )
    for marker in forbidden:
        assert marker not in writer, f"fixed-text repair path remains: {marker}"
    assert "_cap_sentences" not in write_book
    assert "manuscript rejected by the editorial review gate" in write_book
    assert "rejected_manuscript.json" in write_book


def test_writer_has_no_deterministic_text_repair_helpers():
    for name in (
        "_polish_remaining_errors",
        "_fallback_scene",
        "_softened_phrase",
        "_repeated_phrases",
        "_fallback_pages_from_draft",
    ):
        assert not hasattr(StoryWriterService, name), f"deterministic repair helper remains: {name}"


class UnavailableLLM(RewriteLLM):
    available = False


def test_scene_cue_repair_is_llm_only():
    brief = _brief()
    page = WrittenPage(
        page=1,
        text="Mara hears a bell and follows its clear note into the rain.",
        scene="Mara hears a bell and follows its clear note into the rain",
        beat=brief.beats[0].name,
    )
    original = page.scene
    llm = UnavailableLLM()
    service = StoryWriterService(llm=llm, strict=True)
    pages = service._repair_scene_cues([page])
    assert pages[0].scene == original
    assert not llm.calls


def test_failed_page_is_replaced_only_by_llm_output():
    brief = _brief()
    page = WrittenPage(
        page=1,
        text="Mara waits by the door.",
        scene="Mara beside a rain-dark door",
        beat=brief.beats[0].name,
    )
    critique = StoryWriterService(craft=None).craft.critique_and_guide([page.to_dict()], brief)
    quality = ManuscriptQualityReport(
        passed=False,
        findings=[
            QualityFinding("no_sensory_detail", "warning", "add a concrete sensory detail", 1),
        ],
        craft=critique.to_dict(),
    )
    llm = RewriteLLM()
    service = StoryWriterService(llm=llm, strict=True)
    pages, _, _ = service._repair_flagged_pages(
        brief, {"characters": [{"name": "Mara"}]}, [{"name": "Mara"}], [page], critique, quality
    )
    assert pages[0].text == "Mara hears a bell and follows its clear note into the rain."
    assert llm.calls, "the failed page must be sent back to the model"
    assert "PREVIOUS PAGE CONTEXT" in llm.calls[0]["user"]
    assert "NEXT PAGE CONTEXT" in llm.calls[0]["user"]


class MysteryRewriteLLM(RewriteLLM):
    def complete(self, system, user, **kwargs):
        self.calls.append({"system": system, "user": user, **kwargs})
        return LLMResult(
            text="PAGE 1: A warm secret path glows beyond the door.",
            model=self.model,
            provider=self.provider,
            latency_ms=1,
        )


def test_repair_removes_unresolved_mystery_instead_of_reopening_it():
    brief = _brief()
    page = WrittenPage(
        page=1,
        text="Mara waits by the door.",
        scene="Mara beside a rain-dark door",
        beat=brief.beats[0].name,
    )
    critique = StoryWriterService(craft=None).craft.critique_and_guide([page.to_dict()], brief)
    quality = ManuscriptQualityReport(
        passed=False,
        findings=[
            QualityFinding("open_mystery", "error", "a mystery is opened but never resolved in the story", 1),
        ],
        craft=critique.to_dict(),
    )
    llm = MysteryRewriteLLM()
    service = StoryWriterService(llm=llm, strict=True)
    pages, _, _ = service._repair_flagged_pages(
        brief, {"characters": [{"name": "Mara"}]}, [{"name": "Mara"}], [page], critique, quality
    )
    assert pages[0].text == "Mara waits by the door."
    assert "Do not use 'a secret'" in llm.calls[0]["user"]


def test_open_mystery_allows_only_a_final_page_action_hook():
    assert ManuscriptQualityService._open_mystery_findings(
        ["Arlo sleeps.", "A secret door begins to creak."]
    ) == []
    assert [
        finding.code
        for finding in ManuscriptQualityService._open_mystery_findings(
            ["Arlo sleeps.", "A secret waits."]
        )
    ] == ["open_mystery"]
    assert [
        finding.code
        for finding in ManuscriptQualityService._open_mystery_findings(
            ["A secret door begins to creak.", "Arlo sleeps."]
        )
    ] == ["open_mystery"]


def test_blueprint_names_exact_refrain_and_page_turn_pages():
    brief = _brief()
    blueprint = PictureBookCraftTool().build_craft_blueprint(brief)
    text = blueprint["user"]
    refrain_pages = PictureBookCraftTool.refrain_pages(brief)
    hook_pages = PictureBookCraftTool.page_turn_pages(brief)

    assert f"REFRAIN PAGES (exactly these, one use each, nowhere else): {', '.join(map(str, refrain_pages))}" in text
    assert f"PAGE-TURN HOOK PAGES: {', '.join(map(str, hook_pages))}" in text
    assert "Never leave an opened mystery unresolved" in text


def test_repair_prompt_lists_banned_phrases_and_rejects_them():
    brief = _brief()
    page = WrittenPage(
        page=1,
        text="Mara waits by the door.",
        scene="Mara beside a rain-dark door",
        beat=brief.beats[0].name,
    )
    critique = StoryWriterService(craft=None).craft.critique_and_guide([page.to_dict()], brief)
    quality = ManuscriptQualityReport(
        passed=False,
        findings=[QualityFinding("no_sensory_detail", "warning", "add a sensory detail", 1)],
        craft=critique.to_dict(),
        metrics={"ngrams": [{"phrase": "the air smells of", "count": 3}]},
    )
    llm = RewriteLLM()
    service = StoryWriterService(llm=llm, strict=True)

    service._repair_flagged_pages(
        brief, {"characters": [{"name": "Mara"}]}, [{"name": "Mara"}], [page], critique, quality
    )

    assert "BANNED REPEATED PHRASES" in llm.calls[0]["user"]
    assert "the air smells of" in llm.calls[0]["user"]


class RejectingLLM:
    provider = "ollama"
    model = WRITER_MODEL
    num_ctx = 16384
    available = True

    def complete(self, system, user, **kwargs):
        if "Convert the story draft" in user:
            pages = [
                {
                    "page": index,
                    "text": "The air smells of rain and the same grey stone.",
                    "scene": "Mara stands beside a rain-dark door with a small bell",
                    "beat": "hollow",
                    "refrain": False,
                }
                for index in range(1, 25)
            ]
            return LLMResult(json.dumps(pages), self.model, self.provider, 1)
        if "Rewrite only the requested page" in user:
            match = re.search(r"PAGE\s+(\d+)", user)
            return LLMResult(
                f"PAGE {match.group(1) if match else 1}: A small bell rings once.",
                self.model,
                self.provider,
                1,
            )
        return LLMResult("PAGE 1: A draft.", self.model, self.provider, 1)


def test_gate_rejection_carries_every_page_and_finding():
    brief = _brief()
    service = StoryWriterService(llm=RejectingLLM(), strict=True)

    with pytest.raises(ManuscriptRejected) as raised:
        service._write_with_llm(brief, {"characters": []}, [])

    payload = raised.value.payload
    assert payload["status"] == "rejected"
    assert len(payload["pages"]) == brief.page_count
    assert payload["errors"]
    assert payload["warnings"] == (
        payload["craft"]["warnings"] + payload["quality"]["warnings"]
    )
