"""Derived-language editions that reuse the approved English artwork.

One English book produces four additional editions:

* ``de``    — German transcreation, proofread with LanguageTool ``de-DE``
* ``es``    — Spanish transcreation, proofread with LanguageTool ``es``
* ``de-en`` — German/English bilingual, page-aligned
* ``es-en`` — Spanish/English bilingual, page-aligned

Images are never regenerated. Every edition points at the same English scene
files, and the layout engine reflows the longer German or dual-language text
inside the planned negative-space zone.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.services.bilingual_service import BilingualService
from app.services.language_policy import language_name
from app.services.proofreading_service import ProofreadingService
from app.services.text_layout_service import TextLayoutService, TextStyle

EDITION_SPECS = ("de", "es", "de-en", "es-en")


@dataclass
class Edition:
    code: str
    language: str
    secondary_language: str
    title: str
    pages: List[Dict[str, Any]] = field(default_factory=list)
    image_generation_calls: int = 0
    proofreading: Dict[str, Any] = field(default_factory=dict)
    fidelity: Dict[str, Any] = field(default_factory=dict)
    layout: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "language": self.language,
            "language_name": language_name(self.language),
            "secondary_language": self.secondary_language,
            "title": self.title,
            "pages": self.pages,
            "image_generation_calls": self.image_generation_calls,
            "proofreading": self.proofreading,
            "fidelity": self.fidelity,
            "layout": self.layout,
        }


class EditionService:
    def __init__(
        self,
        llm: Any = None,
        proofreader: Optional[ProofreadingService] = None,
        layout: Optional[TextLayoutService] = None,
    ) -> None:
        self.llm = llm
        self.proofreader = proofreader or ProofreadingService(strict=False)
        self.layout = layout or TextLayoutService()
        self.bilingual = BilingualService()

    @staticmethod
    def _source_pages(book: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [
            {
                "page": int(page.get("page", index + 1) or index + 1),
                "text": str(page.get("text", "") or ""),
                "scene": str(page.get("scene", "") or ""),
                "image": page.get("image"),
                "shot_spec": page.get("shot_spec"),
                "text_position": page.get("text_position", ""),
            }
            for index, page in enumerate(book.get("pages", []))
            if str(page.get("kind", "story")) == "story" and str(page.get("text", "") or "").strip()
        ]

    TRANSCREATION_CHUNK = 8

    @staticmethod
    def _translation_items(payload: Any) -> List[Dict[str, Any]]:
        """Accept the several JSON shapes an open model may return."""
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        if not isinstance(payload, dict):
            return []
        for key in ("pages", "translations", "results", "items", "data", "edition"):
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
        if payload.get("page") is not None and payload.get("text") is not None:
            return [payload]
        mapped = []
        for key, value in payload.items():
            if isinstance(value, str) and str(key).strip().isdigit():
                mapped.append({"page": int(key), "text": value})
        return mapped

    def _transcreate_chunk(
        self,
        source: List[Dict[str, Any]],
        language: str,
        title: str,
        refrain: str,
    ) -> Dict[int, str]:
        system = (
            "You are a native children's-book author, not a translator. "
            f"Rewrite each page in natural, idiomatic {language_name(language)} that "
            "sounds as if it was written in that language first. Preserve the story "
            "beats, page order, images and refrain meaning. Keep read-aloud rhythm."
        )
        last_error: Optional[Exception] = None
        for attempt in range(3):
            shape = (
                '[{"page":1,"text":"..."}]' if attempt == 0
                else '{"pages":[{"page":1,"text":"..."}]}'
            )
            user = (
                f"TRANSCREATE exactly {len(source)} pages into {language_name(language)} ({language}).\n"
                f"Book title: {title}\nRefrain to recreate musically: {refrain or '(none)'}\n"
                "Do not translate word-for-word. Use familiar expressions a native parent "
                "would read aloud. Every text value must be the full read-aloud text for that "
                "page, never a name, label, or summary. Keep the supplied page numbers. "
                f"Return only JSON in this shape: {shape}.\n\n"
                + json.dumps(source, ensure_ascii=False)
            )
            result = self.llm.complete(
                system, user, max_tokens=4000, json_mode=True, temperature=0.4
            )
            try:
                from app.services.llm_client import extract_json

                payload = extract_json(result.text)
                items = self._translation_items(payload)
                if not items:
                    raise ValueError("transcreation did not return a JSON page array")
                by_page = {
                    int(item["page"]): str(item.get("text", "") or "").strip()
                    for item in items
                    if item.get("page") is not None
                }
                expected = {int(page["page"]) for page in source}
                if set(by_page) != expected or any(not text for text in by_page.values()):
                    raise ValueError("transcreation must return every requested page exactly once")
                for page in source:
                    text = by_page[int(page["page"])]
                    source_words = max(1, len(page["text"].split()))
                    translated_words = len(text.split())
                    if source_words >= 6 and not 0.45 <= translated_words / source_words <= 2.5:
                        raise ValueError(
                            f"page {page['page']} translation looks truncated "
                            f"({translated_words} vs {source_words} words)"
                        )
                return by_page
            except (ValueError, TypeError, KeyError) as exc:
                last_error = exc
        raise ValueError(f"transcreation failed: {last_error}")

    def transcreate_pages(
        self,
        pages: List[Dict[str, Any]],
        language: str,
        title: str = "",
        refrain: str = "",
    ) -> List[Dict[str, Any]]:
        """Ask the writer model for native transcreation, never literal translation.

        Chunking keeps a 24-page book inside the model's reliable JSON window;
        a single oversized response is the usual cause of "not a JSON array".
        """
        if self.llm is None or not getattr(self.llm, "available", False):
            raise RuntimeError("transcreation needs a live writer model")
        source = [{"page": int(page["page"]), "text": page["text"]} for page in pages]
        translated: Dict[int, str] = {}
        for offset in range(0, len(source), self.TRANSCREATION_CHUNK):
            chunk = source[offset : offset + self.TRANSCREATION_CHUNK]
            translated.update(
                self._transcreate_chunk(chunk, language, title, refrain)
            )
        return [
            {**page, "text": translated[int(page["page"])], "language": language}
            for page in pages
        ]

    def proofread(self, pages: List[Dict[str, Any]], language: str) -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
        return self.proofreader.proofread_and_repair(
            pages, language=language, llm=self.llm, rounds=2
        )

    def fidelity(self, english: List[Dict[str, Any]], other: List[Dict[str, Any]], language: str) -> Dict[str, Any]:
        """Check page alignment and, when available, ask the model to judge meaning."""
        problems: List[str] = []
        if len(english) != len(other):
            problems.append(f"page count differs ({len(english)} vs {len(other)})")
        pairs = []
        for left, right in zip(english, other):
            if int(left["page"]) != int(right["page"]):
                problems.append(f"page order differs at {left['page']}")
            ratio = len(left["text"].split()) / max(1, len(right["text"].split()))
            if ratio < 0.45 or ratio > 2.2:
                problems.append(
                    f"page {left['page']}: word ratio {ratio:.2f} suggests drift"
                )
            pairs.append({"page": left["page"], "en": left["text"], "translated": right["text"]})
        score: Optional[float] = None
        if self.llm is not None and getattr(self.llm, "available", False):
            system = (
                "You are a bilingual children's-book editor. Compare each English page "
                "with its target-language page. Score semantic fidelity 0-100 and list "
                "only real meaning drift, not stylistic preference."
            )
            user = (
                f"Target language: {language_name(language)}. Return JSON "
                '{"score":0-100,"issues":["..."]}.\n'
                + json.dumps(pairs, ensure_ascii=False)
            )
            try:
                from app.services.llm_client import extract_json

                result = self.llm.complete(system, user, max_tokens=1500, json_mode=False)
                payload = extract_json(result.text)
                if isinstance(payload, dict):
                    score = float(payload.get("score", 0) or 0)
                    problems.extend(str(item) for item in (payload.get("issues") or []))
            except Exception:
                score = None
        return {
            "language": language,
            "score": score,
            "passed": not problems and (score is None or score >= 85),
            "problems": problems,
        }

    def layout_report(self, pages: List[Dict[str, Any]], language: str, bilingual: bool = False) -> Dict[str, Any]:
        width_mm = 126.0
        height_mm = 54.0 if bilingual else 40.0
        results = []
        for page in pages:
            text = page.get("text", "") if not bilingual else page.get("primary", "")
            fit = self.layout.layout(
                str(text or ""), width_mm, height_mm,
                TextStyle(font_size=12.5, language=language, leading_ratio=1.38),
                min_font_size=8.0,
            )
            results.append({"page": page.get("page"), **fit.to_dict()})
        return {
            "passed": all(item["fitted"] for item in results),
            "pages": results,
            "dynamic_reflow": True,
        }

    def build(self, book: Dict[str, Any], editions: Optional[List[str]] = None) -> Dict[str, Any]:
        english = self._source_pages(book)
        if not english:
            raise ValueError("book has no story pages")
        selected = editions or list(EDITION_SPECS)
        title = str(book.get("title", "Storybook"))
        refrain = str(book.get("brief", {}).get("refrain", "") or "")
        images = {page["page"]: page.get("image") for page in english}
        output: List[Dict[str, Any]] = []
        for code in selected:
            code = code.strip().lower()
            if code in ("de", "es"):
                translated = self.transcreate_pages(english, code, title=title, refrain=refrain)
                translated, proof = self.proofread(translated, code)
                fidelity = self.fidelity(english, translated, code)
                pages = [
                    {**page, "image": images.get(page["page"])}
                    for page in translated
                ]
                layout = self.layout_report(pages, code)
                output.append(Edition(
                    code=code, language=code, secondary_language="",
                    title=title, pages=pages, image_generation_calls=0,
                    proofreading=proof, fidelity=fidelity, layout=layout,
                ).to_dict())
            elif code in ("de-en", "es-en"):
                secondary = code.split("-")[0]
                translated = self.transcreate_pages(english, secondary, title=title, refrain=refrain)
                translated, proof = self.proofread(translated, secondary)
                fidelity = self.fidelity(english, translated, secondary)
                book_pages = self.bilingual.build(
                    [page["text"] for page in english],
                    [page["text"] for page in translated],
                    language_primary="en", language_secondary=secondary,
                    title_primary=title, title_secondary=title,
                    mode="stacked",
                )
                pages = []
                for index, item in enumerate(book_pages.pages):
                    source = english[index]
                    pages.append({
                        **item,
                        "image": images.get(source["page"]),
                        "shot_spec": source.get("shot_spec"),
                        "text_position": source.get("text_position", ""),
                    })
                layout = self.layout_report(pages, secondary, bilingual=True)
                output.append(Edition(
                    code=code, language="en", secondary_language=secondary,
                    title=title, pages=pages, image_generation_calls=0,
                    proofreading=proof, fidelity=fidelity, layout=layout,
                ).to_dict())
        return {
            "source_language": "en",
            "editions": output,
            "image_generation_calls": 0,
            "image_reuse": True,
            "passed": all(
                edition["proofreading"].get("passed")
                and edition["fidelity"].get("passed")
                and edition["layout"].get("passed")
                for edition in output
            ),
        }

    def write(self, payload: Dict[str, Any], output_dir: str) -> List[str]:
        target = Path(output_dir)
        target.mkdir(parents=True, exist_ok=True)
        paths = []
        for edition in payload.get("editions", []):
            path = target / f"{edition['code']}.json"
            path.write_text(json.dumps(edition, ensure_ascii=False, indent=2), encoding="utf-8")
            paths.append(str(path))
        return paths
