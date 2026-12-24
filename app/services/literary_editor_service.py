"""Literary editor: judge the story as a whole, revise once, keep only a real improvement.

The deterministic gates check form (word budget, refrain, safety). This pass asks the
model about plot, character, emotion, read-aloud rhythm and ending. Enable it with
``LITERARY_EDITOR=1``. It never blocks a book: on any failure the original is kept.
"""
from __future__ import annotations

import json
import os
from dataclasses import replace
from typing import Any, Callable, Dict, List, Tuple

from app.services.llm_client import LLMError

CRITERIA = ("plot", "character", "emotion", "rhythm", "ending")


def literary_editor_enabled() -> bool:
    return os.getenv("LITERARY_EDITOR", "").strip().lower() in {"1", "true", "yes", "on"}


def _manuscript(pages: List[Any]) -> str:
    return "\n".join(f"p{p.page}: {p.text}" for p in pages)


def _judge(llm: Any, pages: List[Any], brief: Any) -> Tuple[int, List[str]]:
    system = (
        "You are a demanding acquisitions editor at a leading children's publisher. "
        "Judge honestly; an ordinary manuscript scores 5 or 6."
    )
    user = (
        f"Age band {brief.age_band}, language {brief.language}.\n{_manuscript(pages)}\n\n"
        f"Score each of {', '.join(CRITERIA)} from 1 to 10 and give at most 5 concrete notes "
        'with page numbers. Return JSON: {"scores":{"plot":0,"character":0,"emotion":0,'
        '"rhythm":0,"ending":0},"notes":["..."]}'
    )
    data = llm.complete(system, user, temperature=0.2, json_mode=True, max_tokens=1200).json()
    total = sum(min(10, max(1, int(data["scores"][name]))) for name in CRITERIA)
    return total, [str(note) for note in data.get("notes", [])][:5]


def _revise(llm: Any, pages: List[Any], brief: Any, notes: List[str]) -> List[Any]:
    system = "You are a senior picture-book author revising your own manuscript."
    user = (
        f"Age band {brief.age_band}. Write in language {brief.language}. "
        f"Words per page: {brief.words_per_page[0]}-{brief.words_per_page[1]}. "
        f'Keep this refrain word for word where it already appears: "{brief.refrain}".\n'
        f"{_manuscript(pages)}\n\nEditor's notes:\n{json.dumps(notes, ensure_ascii=False)}\n\n"
        "Rewrite only the pages the notes require. Keep names and events consistent with the "
        'illustrations. Return JSON: {"pages":[{"page":1,"text":"..."}]}'
    )
    data = llm.complete(system, user, temperature=0.7, json_mode=True, max_tokens=3000).json()
    changes: Dict[int, str] = {
        int(item["page"]): str(item["text"]).strip()
        for item in data["pages"]
        if str(item.get("text", "")).strip()
    }
    return [
        replace(
            page,
            text=changes[page.page],
            refrain=brief.refrain.lower() in changes[page.page].lower(),
        ) if page.page in changes else page
        for page in pages
    ]


def edit_story(llm: Any, pages: List[Any], brief: Any,
               passes_gates: Callable[[List[Any]], bool]) -> Tuple[List[Any], Dict[str, Any]]:
    report: Dict[str, Any] = {"applied": False, "max_score": 10 * len(CRITERIA)}
    try:
        before, notes = _judge(llm, pages, brief)
        report.update(score_before=before, notes=notes)
        if not notes:
            return pages, report
        revised = _revise(llm, pages, brief, notes)
        if not passes_gates(revised):
            report["reason"] = "revision failed the editorial gates; original kept"
            return pages, report
        after, _ = _judge(llm, revised, brief)
        report["score_after"] = after
        if after <= before:
            report["reason"] = "revision did not score higher; original kept"
            return pages, report
        report["applied"] = True
        return revised, report
    except (LLMError, ValueError, KeyError, TypeError, AttributeError) as exc:
        report["reason"] = f"literary editor skipped: {type(exc).__name__}: {exc}"
        return pages, report
