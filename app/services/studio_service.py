"""Mobile-first studio workspace: projects, manuscripts, uploads, jobs and exports."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

import requests
from flask import current_app
from PIL import Image
from werkzeug.utils import secure_filename

from app.services.book_structure_service import BookStructureService, TRADE_STORY_PAGES
from app.services.coloring_service import ColoringService
from app.services.ebook_service import EbookService
from app.services.editorial_review_service import EditorialReviewService
from app.services.llm_client import WRITER_MODEL, get_llm
from app.services.market_research_service import MarketResearchService
from app.services.page_layout_service import KDP_BLEED_MM, PageLayoutService
from app.services.placeholder_art_service import PlaceholderArtService
from app.services.publication_gate_service import PublicationGateService
from app.services.prefect_orchestration_service import PrefectOrchestrationService
from app.services.proofreading_service import (
    ProofreadingError, ProofreadingService, ProofreadingUnavailable,
)
from app.services.quality_service import QualityService
from app.services.render_service import RenderService
from app.services.story_director_service import Beat, StoryBrief, StoryDirectorService
from app.services.story_ingest_service import StoryIngestError, StoryIngestService
from app.services.story_writer_service import StoryWriterService
from app.services.visual_style_bible_service import VisualStyleBibleService
from app.services.visual_review_service import VisualReviewService
from app.services import language_policy

PROJECT_FILE = "project.json"
BOOK_FILE = "book.json"
IDEA_FILE = "idea.json"
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
SAFE_PROJECT = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


class StudioError(RuntimeError):
    """User-facing studio error with a stable code."""

    def __init__(self, code: str, message: str = "", status: int = 400) -> None:
        super().__init__(message or code)
        self.code = code
        self.status = status


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _slug(text: str, fallback: str = "book") -> str:
    value = re.sub(r"[^a-zA-Z0-9]+", "-", str(text or "")).strip("-").lower()
    return value[:60] or fallback


def _json_write(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on", "y"}


class StudioService:
    def __init__(self, root: Optional[str] = None) -> None:
        if root:
            self.root = Path(root)
        else:
            configured = current_app.config.get("STUDIO_DIR") if current_app else None
            self.root = Path(configured or Path(current_app.config["OUTPUT_DIR"]) / "studio")
        self.root.mkdir(parents=True, exist_ok=True)

    def _project_dir(self, project_id: str) -> Path:
        if not SAFE_PROJECT.fullmatch(project_id or ""):
            raise StudioError("invalid_project", "invalid project id")
        target = (self.root / project_id).resolve()
        if target.parent != self.root.resolve():
            raise StudioError("invalid_project", "project escapes the studio folder")
        if not target.exists():
            raise StudioError("project_not_found", "project not found", 404)
        return target

    def _public_project(self, project_dir: Path) -> Dict[str, Any]:
        meta_path = project_dir / PROJECT_FILE
        meta = _read_json(meta_path) if meta_path.exists() else {}
        book_path = project_dir / BOOK_FILE
        book = _read_json(book_path) if book_path.exists() else {}
        art_dir = project_dir / "art"
        art_count = len([
            path for path in art_dir.glob("*")
            if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
        ]) if art_dir.exists() else 0
        return {
            **meta,
            "id": project_dir.name,
            "title": meta.get("title") or book.get("title") or project_dir.name,
            "has_idea": (project_dir / IDEA_FILE).exists(),
            "has_book": book_path.exists(),
            "pages": len(book.get("pages", [])) if book else 0,
            "art_count": art_count,
            "approved": bool(book.get("approved", False)) if book else False,
            "status": meta.get("status", "idea" if not book else "manuscript"),
        }

    def list_projects(self) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for folder in self.root.iterdir():
            if folder.is_dir() and (folder / PROJECT_FILE).exists():
                try:
                    items.append(self._public_project(folder))
                except (OSError, ValueError):
                    continue
        return sorted(items, key=lambda item: item.get("updated_at", ""), reverse=True)

    def get_project(self, project_id: str) -> Dict[str, Any]:
        project_dir = self._project_dir(project_id)
        return {**self._public_project(project_dir), "dir": str(project_dir)}

    def _backup_project(self, project_dir: Path) -> None:
        configured = current_app.config.get("STUDIO_BACKUP_DIR") if current_app else None
        if not configured:
            return
        target = Path(configured) / "projects" / project_dir.name
        try:
            target.mkdir(parents=True, exist_ok=True)
            for name in (PROJECT_FILE, BOOK_FILE, IDEA_FILE, "market_brief.json"):
                source = project_dir / name
                if source.exists():
                    shutil.copy2(source, target / name)
        except OSError:
            pass

    def _update_project(self, project_dir: Path, **changes: Any) -> Dict[str, Any]:
        path = project_dir / PROJECT_FILE
        data = _read_json(path) if path.exists() else {"id": project_dir.name}
        data.update(changes)
        data["updated_at"] = _now()
        _json_write(path, data)
        self._backup_project(project_dir)
        return data

    @staticmethod
    def _parse_characters(raw: Any) -> List[Dict[str, Any]]:
        if isinstance(raw, dict):
            raw = [raw]
        if isinstance(raw, str):
            text = raw.strip()
            if not text:
                raw = []
            else:
                try:
                    parsed = json.loads(text)
                    raw = parsed if isinstance(parsed, list) else [parsed]
                except ValueError:
                    raw = [line.strip() for line in text.splitlines() if line.strip()]
        characters: List[Dict[str, Any]] = []
        for item in raw or []:
            if isinstance(item, str):
                name, _, description = item.partition("|")
                item = {"name": name.strip(), "visual_summary": description.strip()}
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "")).strip()
            if not name:
                continue
            visual = str(
                item.get("visual_summary")
                or item.get("visual")
                or item.get("description")
                or item.get("appearance")
                or ""
            ).strip()
            token = str(item.get("consistency_token") or "").strip()
            if not token:
                token = f"[{_slug(name, 'hero')}_ref: {visual or item.get('role', 'storybook character')}]"
            characters.append({
                "id": str(item.get("id") or _slug(name, "hero")),
                "name": name,
                "role": str(item.get("role", "protagonist")),
                "visual_summary": visual,
                "consistency_token": token,
            })
        return characters

    @staticmethod
    def _language_pair(payload: Dict[str, Any]) -> tuple[str, str]:
        requested = str(payload.get("language", "en") or "en").strip().lower()
        secondary = str(payload.get("language_secondary", "") or "").strip().lower()
        if "-" in requested:
            primary_part, secondary_part = requested.split("-", 1)
            if primary_part in {"en", "de", "es"} and secondary_part in {"en", "de", "es"}:
                requested, secondary = primary_part, secondary_part
        if not language_policy.is_enabled(requested):
            raise StudioError("language_disabled", f"language '{requested}' is not enabled")
        if secondary and not language_policy.is_enabled(secondary):
            raise StudioError("language_disabled", f"language '{secondary}' is not enabled")
        if secondary == requested:
            secondary = ""
        return requested, secondary

    def create_project(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        title = str(payload.get("title", "")).strip()
        if not title:
            raise StudioError("title_required", "title is required")
        language, language_secondary = self._language_pair(payload)
        age_min = max(0, min(18, int(payload.get("age_min", 4) or 4)))
        age_max = max(age_min, min(18, int(payload.get("age_max", 8) or 8)))
        direction = "rtl" if str(payload.get("reading_direction", "ltr")).lower() == "rtl" else "ltr"
        characters = self._parse_characters(payload.get("characters") or payload.get("characters_json"))
        if not characters:
            characters = [{
                "id": "hero",
                "name": "Hero",
                "role": "protagonist",
                "visual_summary": "a curious child with a warm, readable face",
                "consistency_token": "[hero_ref: a curious child, warm face, storybook outfit]",
            }]
        premise = str(payload.get("premise") or payload.get("idea") or "").strip()
        idea = {
            "title": title,
            "premise": premise,
            "setting": str(payload.get("setting", "")).strip(),
            "world": str(payload.get("world", "")).strip(),
            "central_conflict": str(payload.get("central_conflict", "")).strip() or premise,
            "lesson_value": str(payload.get("lesson_value", "")).strip(),
            "style": str(payload.get("style", "storybook_whimsical")).strip() or "storybook_whimsical",
            "age_min": age_min,
            "age_max": age_max,
            "language": language,
            "language_secondary": language_secondary,
            "bilingual_pair": f"{language}-{language_secondary}" if language_secondary else "",
            "reading_direction": direction,
            "characters": characters,
        }
        project_id = f"{_slug(title)}-{uuid.uuid4().hex[:8]}"
        project_dir = self.root / project_id
        for folder in ("uploads/references", "uploads/images", "training", "art", "pack"):
            (project_dir / folder).mkdir(parents=True, exist_ok=True)
        _json_write(project_dir / IDEA_FILE, idea)
        brief = StoryDirectorService().build_trade_brief(
            idea, age_min, age_max, language=language, reading_direction=direction
        )
        brief_dict = brief.to_dict()
        brief_dict["language_secondary"] = language_secondary
        brief_dict["bilingual_pair"] = f"{language}-{language_secondary}" if language_secondary else ""
        book = {
            "title": title,
            "language": language,
            "language_secondary": language_secondary,
            "bilingual_pair": f"{language}-{language_secondary}" if language_secondary else "",
            "reading_direction": direction,
            "max_spreads": 2,
            "characters": characters,
            "brief": brief_dict,
            "pages": [
                {"page": index + 1, "text": "", "scene": "", "beat": "", "refrain": False, "word_count": 0}
                for index in range(TRADE_STORY_PAGES)
            ],
            "approved": False,
        }
        self._attach_structure(book)
        _json_write(project_dir / BOOK_FILE, book)
        meta = {
            "id": project_id,
            "title": title,
            "created_at": _now(),
            "updated_at": _now(),
            "status": "idea",
            "language": language,
            "language_secondary": language_secondary,
            "bilingual_pair": f"{language}-{language_secondary}" if language_secondary else "",
            "reading_direction": direction,
            "age_min": age_min,
            "age_max": age_max,
            "characters": characters,
        }
        _json_write(project_dir / PROJECT_FILE, meta)
        self._backup_project(project_dir)
        return self.get_project(project_id)

    @staticmethod
    def _split_text_pages(text: str) -> List[str]:
        text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not text:
            return []
        chunks = [chunk.strip() for chunk in re.split(r"\n\s*---+\s*\n", text) if chunk.strip()]
        if len(chunks) != TRADE_STORY_PAGES:
            blank_chunks = [chunk.strip() for chunk in re.split(r"\n\s*\n", text) if chunk.strip()]
            if len(blank_chunks) == TRADE_STORY_PAGES:
                chunks = blank_chunks
            else:
                lines = [line.strip() for line in text.splitlines() if line.strip()]
                if len(lines) == TRADE_STORY_PAGES:
                    chunks = lines
        return chunks

    @classmethod
    def _normalise_pages(cls, raw_pages: Any) -> List[Dict[str, Any]]:
        if isinstance(raw_pages, dict):
            raw_pages = raw_pages.get("pages", [])
        if not isinstance(raw_pages, list):
            raise StudioError("pages_required", "manuscript must contain a pages list")
        pages: List[Dict[str, Any]] = []
        for index, item in enumerate(raw_pages, start=1):
            if isinstance(item, str):
                item = {"text": item}
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or item.get("content") or item.get("paragraph") or "").strip()
            scene = str(item.get("scene") or item.get("summary") or item.get("illustration") or text).strip()
            secondary = str(
                item.get("text_secondary") or item.get("secondary") or item.get("translation") or ""
            ).strip()
            pages.append({
                "page": index,
                "text": text,
                "text_secondary": secondary,
                "scene": scene,
                "beat": str(item.get("beat", "")),
                "refrain": bool(item.get("refrain", False)),
                "word_count": len(text.split()),
            })
        if len(pages) != TRADE_STORY_PAGES:
            raise StudioError(
                "page_count",
                f"a trade manuscript needs exactly {TRADE_STORY_PAGES} story pages; got {len(pages)}",
            )
        return pages

    def _attach_structure(self, book: Dict[str, Any]) -> None:
        book.setdefault("trim_size", "US_8_5_X_8_5")
        pages = list(book.get("pages", []))
        if len(pages) != TRADE_STORY_PAGES:
            return
        secondary_pages = [str(page.get("text_secondary", "") or "") for page in pages]
        has_secondary = any(secondary_pages)
        structure = BookStructureService().build(
            title=str(book.get("title", "Storybook")),
            story=[str(page.get("text", "")) for page in pages],
            language=str(book.get("language", "en")),
            subtitle=str(book.get("brief", {}).get("logline", ""))[:120],
            beats=[str(page.get("beat", "")) for page in pages],
            scenes=[str(page.get("scene", page.get("text", ""))) for page in pages],
            reading_direction=str(book.get("reading_direction", "ltr")),
            max_spreads=int(book.get("max_spreads", 2)),
            story_secondary=secondary_pages if has_secondary else None,
            language_secondary=str(book.get("language_secondary", "")),
            title_secondary=str(book.get("title_secondary", "")),
            subtitle_secondary=str(book.get("subtitle_secondary", "")),
        )
        for source, planned in zip(pages, BookStructureService.story_only(structure)):
            source["spread"] = planned.spread
            source["spread_text"] = planned.spread_text
            source["physical_page"] = planned.page
            source["reading_direction"] = planned.reading_direction
        book["structure"] = structure.to_dict()

    def read_book(self, project_id: str) -> Dict[str, Any]:
        project_dir = self._project_dir(project_id)
        path = project_dir / BOOK_FILE
        if not path.exists():
            raise StudioError("book_not_found", "manuscript has not been created yet", 404)
        return _read_json(path)

    def save_manuscript(self, project_id: str, raw_text: str = "", filename: str = "") -> Dict[str, Any]:
        project_dir = self._project_dir(project_id)
        idea = _read_json(project_dir / IDEA_FILE) if (project_dir / IDEA_FILE).exists() else {}
        text = (raw_text or "").strip()
        data: Any = None
        if text:
            try:
                data = json.loads(text)
            except ValueError:
                data = None
        if data is None:
            pages = self._split_text_pages(text)
            if not pages:
                raise StudioError("manuscript_required", "paste JSON, page text, or upload a file")
            data = {"pages": pages}
        if isinstance(data, list):
            data = {"pages": data}
        if not isinstance(data, dict):
            raise StudioError("invalid_manuscript", "manuscript must be a JSON object or list")
        if "book" in data and isinstance(data["book"], dict):
            data = data["book"]
        pages = self._normalise_pages(data.get("pages", []))
        characters = self._parse_characters(data.get("characters") or idea.get("characters") or [])
        language, language_secondary = self._language_pair({
            **idea, **data,
            "language": data.get("language") or idea.get("language") or "en",
        })
        direction = "rtl" if str(
            data.get("reading_direction") or idea.get("reading_direction", "ltr")
        ).lower() == "rtl" else "ltr"
        brief = data.get("brief")
        if not isinstance(brief, dict):
            brief = StoryDirectorService().build_trade_brief(
                {**idea, **data},
                int(idea.get("age_min", 4)),
                int(idea.get("age_max", 8)),
                language=language,
                reading_direction=direction,
            ).to_dict()
        book = {
            **data,
            "title": str(data.get("title") or idea.get("title") or "Storybook"),
            "language": language,
            "language_secondary": language_secondary,
            "bilingual_pair": f"{language}-{language_secondary}" if language_secondary else "",
            "reading_direction": direction,
            "max_spreads": int(data.get("max_spreads", 2) or 2),
            "characters": characters,
            "brief": brief,
            "pages": pages,
            "approved": False,
            "review": {},
        }
        self._attach_structure(book)
        _json_write(project_dir / BOOK_FILE, book)
        (project_dir / "proofreading.json").unlink(missing_ok=True)
        self._update_project(
            project_dir,
            status="manuscript",
            title=book["title"],
            language=language,
            reading_direction=direction,
            filename=filename or "",
        )
        return book

    def run_market_research(self, project_id: str) -> Dict[str, Any]:
        """Mandatory market study that must precede writing or story ingestion."""
        project_dir = self._project_dir(project_id)
        idea = _read_json(project_dir / IDEA_FILE) if (project_dir / IDEA_FILE).exists() else {}
        book = _read_json(project_dir / BOOK_FILE) if (project_dir / BOOK_FILE).exists() else {}
        language = str(book.get("language") or idea.get("language") or "en")
        language_secondary = str(book.get("language_secondary") or idea.get("language_secondary") or "")
        market = MarketResearchService().build_brief(
            {**idea, **book},
            language=language,
            language_secondary=language_secondary,
            age_min=int(idea.get("age_min", 4) or 4),
            age_max=int(idea.get("age_max", 8) or 8),
            output_path=str(project_dir / "market_brief.json"),
        )
        if book:
            book["market_brief"] = market
            _json_write(project_dir / BOOK_FILE, book)
        self._update_project(project_dir, status="market", market_verdict=market["verdict"])
        return market

    def ingest_story(
        self,
        project_id: str,
        raw_text: str = "",
        filename: str = "",
        raw_bytes: Optional[bytes] = None,
        characters: Any = None,
        title: str = "",
        language: str = "",
        language_secondary: str = "",
        secondary_text: str = "",
        character_images: Optional[Iterable[Any]] = None,
        character_names: Optional[Iterable[str]] = None,
    ) -> Dict[str, Any]:
        """Ingest free text or an uploaded manuscript and build a 24-page book."""
        project_dir = self._project_dir(project_id)
        idea = _read_json(project_dir / IDEA_FILE) if (project_dir / IDEA_FILE).exists() else {}
        primary, secondary = self._language_pair({
            "language": language or idea.get("language", "en"),
            "language_secondary": language_secondary or idea.get("language_secondary", ""),
        })
        parsed_characters = self._parse_characters(characters or idea.get("characters") or [])
        character_bundle: Dict[str, Any] = {"reference_sheet": "", "images": [], "characters": parsed_characters}
        if character_images:
            try:
                character_bundle = StoryIngestService.prepare_character_images(
                    project_dir, character_images, parsed_characters, character_names
                )
            except StoryIngestError as exc:
                raise StudioError("invalid_character_image", str(exc)) from exc
            parsed_characters = character_bundle["characters"]
        payload = raw_bytes if raw_bytes is not None else str(raw_text or "").encode("utf-8")
        try:
            ingested = StoryIngestService.ingest(
                payload, filename or "story.txt", title=title,
                characters=parsed_characters, language=primary, language_secondary=secondary,
            )
        except StoryIngestError as exc:
            raise StudioError("story_ingest_failed", str(exc)) from exc
        if secondary_text.strip():
            secondary_pages = StoryIngestService.split_pages(secondary_text)
        else:
            secondary_pages = [""] * TRADE_STORY_PAGES
        brief = StoryDirectorService().build_trade_brief(
            {**idea, **ingested.to_dict(), "language": primary, "language_secondary": secondary},
            int(idea.get("age_min", 4) or 4),
            int(idea.get("age_max", 8) or 8),
            language=primary,
            reading_direction=str(idea.get("reading_direction", "ltr")),
        )
        beats = [beat.name for beat in brief.beats for _ in beat.pages]
        pages = []
        for index, text in enumerate(ingested.pages):
            pages.append({
                "page": index + 1,
                "text": text,
                "text_secondary": secondary_pages[index] if index < len(secondary_pages) else "",
                "scene": StoryIngestService.scene_for_page(text, parsed_characters),
                "beat": beats[index] if index < len(beats) else "",
                "refrain": False,
                "word_count": len(text.split()),
            })
        book = {
            "title": ingested.title,
            "language": primary,
            "language_secondary": secondary,
            "bilingual_pair": f"{primary}-{secondary}" if secondary else "",
            "reading_direction": str(idea.get("reading_direction", "ltr")),
            "max_spreads": 2,
            "characters": parsed_characters,
            "character_images": character_bundle.get("images", []),
            "reference_sheet": character_bundle.get("reference_sheet", ""),
            "brief": brief.to_dict(),
            "pages": pages,
            "approved": False,
            "ingested_from": filename or "free text",
            "ingest_warnings": ingested.warnings,
        }
        market = MarketResearchService().build_brief(
            {**idea, **book},
            language=primary,
            language_secondary=secondary,
            age_min=int(idea.get("age_min", 4) or 4),
            age_max=int(idea.get("age_max", 8) or 8),
            output_path=str(project_dir / "market_brief.json"),
        )
        book["market_brief"] = market
        self._attach_structure(book)
        _json_write(project_dir / BOOK_FILE, book)
        story_dir = project_dir / "uploads" / "stories"
        story_dir.mkdir(parents=True, exist_ok=True)
        source_name = secure_filename(filename or "story.txt") or "story.txt"
        (story_dir / source_name).write_bytes(payload)
        _json_write(story_dir / "story_meta.json", {
            "filename": source_name,
            "title": ingested.title,
            "language": primary,
            "language_secondary": secondary,
            "warnings": ingested.warnings,
        })
        _json_write(project_dir / IDEA_FILE, {
            **idea, "title": ingested.title, "language": primary,
            "language_secondary": secondary,
            "bilingual_pair": f"{primary}-{secondary}" if secondary else "",
            "characters": parsed_characters,
            "character_images": character_bundle.get("images", []),
            "reference_sheet": character_bundle.get("reference_sheet", ""),
        })
        self._update_project(
            project_dir, status="ingested", title=ingested.title, language=primary,
            language_secondary=secondary, bilingual_pair=f"{primary}-{secondary}" if secondary else "",
            story_source=source_name,
        )
        return {"book": book, "market_brief": market, "warnings": ingested.warnings}

    def ensure_bilingual(self, project_id: str, demo: bool = False,
                         log: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
        """Translate pages when a bilingual project has no second-language text."""
        project_dir = self._project_dir(project_id)
        book = self.read_book(project_id)
        secondary_language = str(book.get("language_secondary", "") or "")
        if not secondary_language:
            return book
        pages = list(book.get("pages", []))
        if any(str(page.get("text_secondary", "")).strip() for page in pages):
            return book
        translated = StoryWriterService().translate_pages(pages, secondary_language)
        if translated:
            for page, text in zip(pages, translated):
                page["text_secondary"] = text
            notice = f"bilingual translation: {book.get('language')} -> {secondary_language}"
        elif demo:
            for page in pages:
                page["text_secondary"] = str(page.get("text", ""))
            notice = "bilingual demo fallback: second language mirrors the first language"
        else:
            raise StudioError(
                "translation_failed",
                f"could not translate the manuscript to {secondary_language}; configure Ollama or upload secondary_text",
            )
        book["pages"] = pages
        book["bilingual_notice"] = notice
        book["approved"] = False
        book["review"] = {}
        self._attach_structure(book)
        _json_write(project_dir / BOOK_FILE, book)
        (project_dir / "proofreading.json").unlink(missing_ok=True)
        if log:
            log(notice)
        return book

    def update_pages(self, project_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        project_dir = self._project_dir(project_id)
        book = self.read_book(project_id)
        incoming = payload.get("pages")
        if isinstance(incoming, list):
            pages = self._normalise_pages(incoming)
        else:
            pages = list(book.get("pages", []))
            if len(pages) != TRADE_STORY_PAGES:
                raise StudioError("page_count", "manuscript must have 24 pages")
            for index, page in enumerate(pages, start=1):
                page["text"] = str(payload.get(f"page_{index}_text", page.get("text", ""))).strip()
                page["text_secondary"] = str(
                    payload.get(f"page_{index}_secondary", page.get("text_secondary", ""))
                ).strip()
                page["scene"] = str(payload.get(f"page_{index}_scene", page.get("scene", ""))).strip()
                page["word_count"] = len(page["text"].split())
        book["pages"] = pages
        if "max_spreads" in payload:
            book["max_spreads"] = max(0, min(4, int(payload.get("max_spreads", 2) or 2)))
        if "reading_direction" in payload:
            book["reading_direction"] = (
                "rtl" if str(payload["reading_direction"]).lower() == "rtl" else "ltr"
            )
        book["approved"] = False
        book["review"] = {}
        self._attach_structure(book)
        _json_write(project_dir / BOOK_FILE, book)
        (project_dir / "proofreading.json").unlink(missing_ok=True)
        self._update_project(project_dir, status="manuscript")
        return book

    def _require_editorial_approval(self, project_id: str) -> Dict[str, Any]:
        """Reject caller-supplied approval flags and stale/unpassed review reports."""
        book = self.read_book(project_id)
        review = book.get("review") if isinstance(book.get("review"), dict) else {}
        if not book.get("approved") or review.get("passed") is not True:
            raise StudioError(
                "editorial_approval_required",
                "the current manuscript must pass TaleForge editorial review before illustration or production",
            )
        return book

    def approve_manuscript(self, project_id: str) -> Dict[str, Any]:
        project_dir = self._project_dir(project_id)
        book = self.read_book(project_id)
        brief_dict = dict(book.get("brief") or {})
        raw_beats = brief_dict.get("beats") or []
        brief_dict["beats"] = [
            Beat(**beat) if isinstance(beat, dict) else beat for beat in raw_beats
        ]
        try:
            brief = StoryBrief(**brief_dict)
        except TypeError as exc:
            raise StudioError("invalid_brief", f"cannot review manuscript: {exc}") from exc
        report = EditorialReviewService(strict=False).review(
            book["pages"], brief, use_llm=False, strict=False
        )
        book["review"] = report.to_dict()
        book["approved"] = bool(report.passed)
        _json_write(project_dir / BOOK_FILE, book)
        self._update_project(project_dir, status="approved" if report.passed else "needs_revision")
        return {"book": book, "review": report.to_dict()}

    @staticmethod
    def _unique_path(folder: Path, filename: str) -> Path:
        candidate = folder / filename
        stem, suffix = candidate.stem, candidate.suffix
        index = 2
        while candidate.exists():
            candidate = folder / f"{stem}_{index}{suffix}"
            index += 1
        return candidate

    def _save_image_upload(self, file: Any, folder: Path, label: str = "image") -> Dict[str, Any]:
        original = str(getattr(file, "filename", "") or "")
        safe = secure_filename(original)
        if not safe:
            raise StudioError("filename_required", "an image filename is required")
        suffix = Path(safe).suffix.lower()
        if suffix not in IMAGE_SUFFIXES:
            raise StudioError("image_type", f"{label} must be a PNG, JPG, WEBP or BMP image")
        target = self._unique_path(folder, safe)
        target.parent.mkdir(parents=True, exist_ok=True)
        file.save(str(target))
        try:
            with Image.open(target) as image:
                image.verify()
                width, height = image.size
        except Exception as exc:
            target.unlink(missing_ok=True)
            raise StudioError("invalid_image", f"{label} is not a readable image") from exc
        if not target.resolve().is_relative_to(folder.resolve()):
            target.unlink(missing_ok=True)
            raise StudioError("invalid_path", "upload escaped the project folder")
        return {"filename": target.name, "path": str(target), "width": width, "height": height}

    def save_reference(self, project_id: str, file: Any) -> Dict[str, Any]:
        project_dir = self._project_dir(project_id)
        saved = self._save_image_upload(file, project_dir / "uploads" / "references", "reference sheet")
        reference = project_dir / "reference_sheet.png"
        with Image.open(saved["path"]) as image:
            image.convert("RGB").save(reference, format="PNG")
        self._update_project(project_dir, reference_sheet=str(reference), status="reference")
        return {**saved, "reference_sheet": str(reference)}

    def save_images(self, project_id: str, files: Iterable[Any], kind: str = "art") -> Dict[str, Any]:
        project_dir = self._project_dir(project_id)
        folder = project_dir / ("training" if kind == "training" else "uploads/images")
        if kind == "art":
            folder = project_dir / "art"
        saved = []
        for file in files:
            if getattr(file, "filename", ""):
                saved.append(self._save_image_upload(file, folder, kind))
        if not saved:
            raise StudioError("files_required", "at least one image is required")
        self._update_project(project_dir, status="uploads", upload_kind=kind)
        return {"items": saved, "kind": kind, "folder": str(folder)}

    def _page_image(self, project_dir: Path, page: Dict[str, Any]) -> Optional[Path]:
        number = int(page.get("page", 1))
        physical = int(page.get("physical_page", number))
        names = [
            f"page_{number:03d}.png",
            f"p{number:02d}.png",
            f"page_{number}.png",
            f"wide_{physical:03d}.png",
            f"wide_{physical}.png",
        ]
        for name in names:
            candidate = project_dir / "art" / name
            if candidate.exists():
                return candidate
        return None

    def gallery(self, project_id: str) -> Dict[str, Any]:
        project_dir = self._project_dir(project_id)
        book = self.read_book(project_id)
        reference = project_dir / "reference_sheet.png"
        layout = PageLayoutService.build_layout(str(book.get("trim_size", "US_8_5_X_8_5")), "full_bleed", bleed_mm=KDP_BLEED_MM)
        page_mm = layout.page_box_mm
        items: List[Dict[str, Any]] = []
        for page in book.get("pages", []):
            path = self._page_image(project_dir, page)
            item = {
                "key": f"page_{int(page.get('page', 1)):03d}",
                "page": int(page.get("page", 1)),
                "kind": "page",
                "filename": path.name if path else "",
                "url": f"/studio/projects/{project_id}/art/{path.name}" if path else "",
                "status": "missing",
                "score": None,
                "notes": ["generate this page"] if not path else [],
            }
            if path:
                try:
                    quality = QualityService.evaluate_image(
                        str(path),
                        page_mm=page_mm,
                        reference_image_path=str(reference) if reference.exists() else None,
                        reference_required=False,
                    )
                    item.update({
                        "status": "pass" if quality["passed"] else "fail",
                        "score": quality["score"]["overall"],
                        "quality": quality,
                        "notes": quality["notes"],
                    })
                except Exception as exc:
                    item.update({"status": "error", "notes": [str(exc)]})
            items.append(item)
        for side in ("front", "back"):
            path = project_dir / "art" / f"cover_{side}.png"
            item = {
                "key": f"cover_{side}",
                "page": None,
                "kind": f"cover_{side}",
                "filename": path.name if path.exists() else "",
                "url": f"/studio/projects/{project_id}/art/{path.name}" if path.exists() else "",
                "status": "missing",
                "score": None,
                "notes": ["generate the covers"] if not path.exists() else [],
            }
            if path.exists():
                try:
                    quality = QualityService.evaluate_image(
                        str(path),
                        page_mm=page_mm,
                        reference_image_path=str(reference) if reference.exists() else None,
                    )
                    item.update({
                        "status": "pass" if quality["passed"] else "fail",
                        "score": quality["score"]["overall"],
                        "quality": quality,
                        "notes": quality["notes"],
                    })
                except Exception as exc:
                    item.update({"status": "error", "notes": [str(exc)]})
            items.append(item)
        return {"items": items, "reference_sheet": str(reference) if reference.exists() else None}

    def downloads(self, project_id: str) -> Dict[str, Any]:
        project_dir = self._project_dir(project_id)
        pack = project_dir / "pack"
        items: List[Dict[str, Any]] = []
        for folder in (pack, project_dir / "art"):
            if not folder.exists():
                continue
            for path in sorted(folder.rglob("*")):
                if not path.is_file() or path.suffix.lower() not in {".pdf", ".epub", ".zip", ".json", ".png"}:
                    continue
                if "final_export" in path.parts or "coloring_pages" in path.parts:
                    continue
                relative = path.relative_to(project_dir).as_posix()
                kind = "image"
                if path.suffix.lower() == ".pdf":
                    kind = "coloring" if "coloring" in path.name else "pdf"
                elif path.suffix.lower() == ".epub":
                    kind = "epub"
                elif path.suffix.lower() == ".zip":
                    kind = "bundle"
                items.append({
                    "name": path.name,
                    "path": relative,
                    "kind": kind,
                    "size": path.stat().st_size,
                    "url": f"/studio/download/{project_id}/{relative}",
                })
        return {"items": items, "pack": str(pack)}

    def artifact(self, project_id: str, relative: str) -> Path:
        project_dir = self._project_dir(project_id)
        target = (project_dir / relative).resolve()
        if not target.is_relative_to(project_dir.resolve()) or not target.is_file():
            raise StudioError("artifact_not_found", "artifact not found", 404)
        return target

    @staticmethod
    def _run_command(command: List[str], log: Callable[[str], None], cwd: Path) -> int:
        log("$ " + " ".join(command))
        process = subprocess.Popen(
            command,
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        assert process.stdout is not None
        for line in process.stdout:
            log(line.rstrip())
        return process.wait()

    @staticmethod
    def unload_ollama(log: Callable[[str], None]) -> None:
        llm = get_llm()
        if llm.provider != "ollama" or not llm.base_url:
            return
        try:
            response = requests.post(
                f"{llm.base_url}/api/generate",
                json={"model": llm.model or WRITER_MODEL, "prompt": "", "keep_alive": 0},
                timeout=8,
            )
            log(f"ollama unload: {response.status_code}")
        except Exception as exc:
            log(f"ollama unload skipped: {exc}")

    def _demo_art(self, project_dir: Path, book: Dict[str, Any], log: Callable[[str], None]) -> None:
        service = PlaceholderArtService(allow_in_strict=True)
        layout = PageLayoutService.build_layout(str(book.get("trim_size", "US_8_5_X_8_5")), "full_bleed", bleed_mm=KDP_BLEED_MM)
        art = project_dir / "art"
        art.mkdir(parents=True, exist_ok=True)
        for page in book.get("pages", []):
            number = int(page.get("page", 1))
            if page.get("spread") == "right":
                continue
            width, height = layout.page_px
            service.make_scene_art(
                str(page.get("scene", page.get("text", "storybook scene"))),
                (width, height),
                str(art / f"page_{number:03d}.png"),
                seed_text=str(page.get("scene", number)),
            )
        for side in ("front", "back"):
            service.make_scene_art(
                f"{book.get('title', 'Storybook')} {side} cover",
                (layout.page_px[0], layout.page_px[1]),
                str(art / f"cover_{side}.png"),
                seed_text=f"{book.get('title', '')}-{side}",
            )
        log("demo art: generated placeholder scenes and covers")

    def execute_job(
        self,
        action: str,
        project_id: str,
        params: Optional[Dict[str, Any]] = None,
        log: Optional[Callable[[str], None]] = None,
        progress: Optional[Callable[[int, str], None]] = None,
    ) -> Dict[str, Any]:
        params = params or {}
        logger = log or (lambda _line: None)
        report = progress or (lambda _percent, _message: None)
        project_dir = self._project_dir(project_id)
        root = Path(current_app.root_path).parent

        def step(percent: int, message: str) -> None:
            report(percent, message)
            logger(f"[{percent}%] {message}")

        if action == "noop":
            logger("noop job completed")
            return {"ok": True}
        if action == "market":
            step(10, "market research")
            market = self.run_market_research(project_id)
            step(100, "market brief saved")
            return {"ok": True, "market_brief": market}
        if action == "ingest":
            step(10, "market research before story ingestion")
            self.run_market_research(project_id)
            story_file = str(params.get("story_file", "") or "")
            raw_bytes = Path(story_file).read_bytes() if story_file and Path(story_file).is_file() else None
            step(30, "analysing and splitting the uploaded story")
            result = self.ingest_story(
                project_id,
                raw_text=str(params.get("story_text", "") or params.get("text", "") or ""),
                filename=str(params.get("filename", "") or (Path(story_file).name if story_file else "story.txt")),
                raw_bytes=raw_bytes,
                characters=params.get("characters"),
                title=str(params.get("title", "") or ""),
                language=str(params.get("language", "") or ""),
                language_secondary=str(params.get("language_secondary", "") or ""),
                secondary_text=str(params.get("secondary_text", "") or ""),
            )
            step(70, "bilingual alignment")
            self.ensure_bilingual(project_id, demo=_bool(params.get("demo")), log=logger)
            step(100, "story ingested as 24 pages")
            return {"ok": True, **result}
        if action == "write":
            demo = _bool(params.get("demo")) or _bool(current_app.config.get("STUDIO_DEMO_JOBS"))
            step(10, "market research before writing")
            self.run_market_research(project_id)
            step(25, "writing the manuscript")
            command = [
                sys.executable,
                str(root / "scripts" / "write_book.py"),
                "--idea-json", str(project_dir / IDEA_FILE),
                "--out", str(project_dir / BOOK_FILE),
            ]
            if demo:
                command.append("--demo")
            code = self._run_command(command, logger, root)
            self.unload_ollama(logger)
            if code != 0:
                raise StudioError("write_failed", f"write_book exited with {code}")
            written = self.read_book(project_id)
            step(70, "bilingual alignment")
            self.ensure_bilingual(project_id, demo=demo, log=logger)
            written = self.read_book(project_id)
            self._attach_structure(written)
            _json_write(project_dir / BOOK_FILE, written)
            self._update_project(project_dir, status="written")
            step(100, "manuscript ready")
            return {"ok": True, "book": str(project_dir / BOOK_FILE)}
        if action == "art":
            step(10, "preparing scene and cover prompts")
            demo = _bool(params.get("demo")) or _bool(current_app.config.get("STUDIO_DEMO_JOBS"))
            book = self.read_book(project_id) if demo else self._require_editorial_approval(project_id)
            reference_manifest_path = project_dir / "references" / "reference_manifest.json"
            if not demo:
                if not reference_manifest_path.exists():
                    raise StudioError(
                        "reference_approval_required",
                        "generate and approve the character reference pack before illustration",
                    )
                reference_manifest_data = _read_json(reference_manifest_path)
                reference_sheet = (reference_manifest_data.get("sheet") or {}).get("path")
                if reference_manifest_data.get("approved") is not True or not reference_sheet or not Path(reference_sheet).is_file():
                    raise StudioError(
                        "reference_approval_required",
                        "the character reference manifest is not approved or its sheet is missing",
                    )
                book["reference_sheet"] = str(reference_sheet)
                book["reference_manifest"] = str(reference_manifest_path)
                _json_write(project_dir / BOOK_FILE, book)
            only_pages = [int(page) for page in (params.get("only_pages") or [])]
            reference_value = str(book.get("reference_sheet", "") or "")
            reference = Path(reference_value) if reference_value else project_dir / "reference_sheet.png"
            if not reference.is_absolute():
                reference = project_dir / reference
            command = [
                sys.executable,
                str(root / "scripts" / "generate_scenes.py"),
                "--book", str(project_dir / BOOK_FILE),
                "--art-dir", str(project_dir / "art"),
                "--out", str(project_dir / "scene_prompts.json"),
                "--generate",
                "--trim", str(book.get("trim_size", "US_8_5_X_8_5")),
                "--max-retries", str(params.get("max_image_retries", 3)),
                "--max-spreads", str(book.get("max_spreads", 2)),
                "--reading-direction", str(book.get("reading_direction", "ltr")),
            ]
            if not only_pages:
                command.append("--covers")
            if reference.exists():
                command.extend(["--reference-sheet", str(reference)])
            if not demo:
                command.extend(["--reference-manifest", str(reference_manifest_path)])
            if only_pages:
                for page in only_pages:
                    command.extend(["--only-page", str(page)])
            if demo:
                command.append("--demo")
            code = self._run_command(command, logger, root)
            if code != 0:
                if demo:
                    logger("generate_scenes failed; falling back to explicit demo placeholder art")
                    self._demo_art(project_dir, book, logger)
                else:
                    raise StudioError("art_failed", f"generate_scenes exited with {code}")
            elif demo and not list((project_dir / "art").glob("*.png")):
                logger("no provider in demo mode; generating explicit placeholder art")
                self._demo_art(project_dir, book, logger)
            if not demo:
                self._write_studio_art_manifest(project_dir, book)
            after_art = self.read_book(project_id)
            self._attach_structure(after_art)
            _json_write(project_dir / BOOK_FILE, after_art)
            self._update_project(project_dir, status="art")
            step(100, "scenes and covers ready")
            return {"ok": True, "art": str(project_dir / "art")}
        if action == "produce":
            step(10, "building PDF/X, EPUB and ZIP")
            demo = _bool(params.get("demo")) or _bool(current_app.config.get("STUDIO_DEMO_JOBS"))
            book = self.read_book(project_id) if demo else self._require_editorial_approval(project_id)
            if not demo:
                proof_path = project_dir / "proofreading.json"
                proof_report = _read_json(proof_path) if proof_path.exists() else {}
                if proof_report.get("available") is not True or proof_report.get("passed") is not True:
                    raise StudioError(
                        "proofreading_required",
                        "a passing, available proofreading report is required before production",
                    )
                reference_manifest_path = project_dir / "references" / "reference_manifest.json"
                art_manifest_path = project_dir / "art" / "art_manifest.json"
                if not reference_manifest_path.exists() or not art_manifest_path.exists():
                    raise StudioError(
                        "art_approval_required",
                        "approved character references and the generated art manifest are required before production",
                    )
                reference_data = _read_json(reference_manifest_path)
                art_data = _read_json(art_manifest_path)
                provider = art_data.get("provider") or {}
                if (
                    reference_data.get("approved") is not True
                    or provider.get("available") is not True
                    or art_data.get("placeholder")
                    or art_data.get("missing") != 0
                ):
                    raise StudioError(
                        "art_approval_required",
                        "production art has not passed reference/provider/completeness requirements",
                    )
                visual_review_path = project_dir / "visual_review.json"
                visual_review = _read_json(visual_review_path) if visual_review_path.exists() else {}
                if visual_review.get("passed") is not True:
                    raise StudioError(
                        "visual_review_required",
                        "a passing image-first visual review is required before print and digital layout",
                    )
            out = project_dir / "pack"
            command = [
                sys.executable,
                str(root / "scripts" / "produce_book.py"),
                "--book", str(project_dir / BOOK_FILE),
                "--scenes", str(project_dir / "art"),
                "--out", str(out),
                "--trim", str(book.get("trim_size", "US_8_5_X_8_5")),
                "--max-spreads", str(book.get("max_spreads", 2)),
                "--reading-direction", str(book.get("reading_direction", "ltr")),
                "--barcode-mode", str(params.get("barcode_mode", "kdp_blank")),
            ]
            if demo:
                command.extend(["--no-prepress", "--allow-review-warnings"])
            code = self._run_command(command, logger, root)
            if code != 0:
                raise StudioError("produce_failed", f"produce_book exited with {code}")
            self._build_coloring_and_zip(project_dir, book, logger)
            self._update_project(project_dir, status="exported")
            step(100, "export pack ready")
            return {"ok": True, "pack": str(out)}
        if action == "full_auto":
            return self._full_auto(project_id, params, logger, step, project_dir, root)
        raise StudioError("unknown_action", f"unknown job action: {action}")

    def _full_auto(
        self,
        project_id: str,
        params: Dict[str, Any],
        logger: Callable[[str], None],
        step: Callable[[int, str], None],
        project_dir: Path,
        root: Path,
    ) -> Dict[str, Any]:
        """Run the book factory as observable, strictly sequential stages."""
        demo = _bool(params.get("demo")) or _bool(current_app.config.get("STUDIO_DEMO_JOBS"))
        application = current_app._get_current_object()
        story_files = sorted((project_dir / "uploads" / "stories").glob("*"))
        story_files = [path for path in story_files if path.is_file() and path.name != "story_meta.json"]

        def stage(percent: int, label: str, callback: Callable[[], Any]):
            def run() -> Any:
                step(percent, label)
                return callback()
            return run

        def prepare_manuscript() -> Dict[str, Any]:
            if params.get("story_text") or story_files:
                story_file = story_files[0] if story_files else None
                return self.ingest_story(
                    project_id,
                    raw_text=str(params.get("story_text", "") or ""),
                    filename=str(params.get("filename", "") or (story_file.name if story_file else "story.txt")),
                    raw_bytes=story_file.read_bytes() if story_file else None,
                    characters=params.get("characters"),
                    title=str(params.get("title", "") or ""),
                    language=str(params.get("language", "") or ""),
                    language_secondary=str(params.get("language_secondary", "") or ""),
                    secondary_text=str(params.get("secondary_text", "") or ""),
                )
            return self.execute_job("write", project_id, params={**params, "demo": demo}, log=logger)

        def review_manuscript() -> Dict[str, Any]:
            result = self.approve_manuscript(project_id)
            review = result.get("review") or {}
            if not bool(review.get("passed")):
                raise StudioError(
                    "editorial_review_failed",
                    "editorial review rejected the manuscript; illustration and production were stopped",
                )
            return result

        def proofread_manuscript() -> Dict[str, Any]:
            book = self.read_book(project_id)
            if demo:
                report = {"passed": True, "available": True, "skipped": "explicit demo run"}
                (project_dir / "proofreading.json").write_text(
                    json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                return report
            service = ProofreadingService(strict=True)
            try:
                primary_pages, primary = service.proofread_and_repair(
                    book.get("pages", []),
                    language=str(book.get("language", "en") or "en"),
                    llm=get_llm(),
                    rounds=2,
                )
                book["pages"] = primary_pages
                report = {"primary": primary, "passed": bool(primary.get("passed")), "available": bool(primary.get("available", True))}
                secondary_language = str(book.get("language_secondary", "") or "").strip().lower()
                if secondary_language:
                    secondary_pages = [
                        {**page, "text": str(page.get("text_secondary", "") or "")}
                        for page in book.get("pages", [])
                    ]
                    if not all(page["text"].strip() for page in secondary_pages):
                        raise StudioError(
                            "secondary_text_missing",
                            "the declared secondary language has one or more empty story pages",
                        )
                    repaired_secondary, secondary = service.proofread_and_repair(
                        secondary_pages, language=secondary_language, llm=get_llm(), rounds=2
                    )
                    for page, repaired in zip(book["pages"], repaired_secondary):
                        page["text_secondary"] = repaired["text"]
                    report["secondary"] = secondary
                    report["passed"] = bool(report["passed"] and secondary.get("passed"))
                    report["available"] = bool(report["available"] and secondary.get("available", True))
                if not report["passed"] or not report["available"]:
                    raise StudioError("proofreading_failed", "proofreading did not pass for every edition")
                _json_write(project_dir / BOOK_FILE, book)
                (project_dir / "proofreading.json").write_text(
                    json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                # Proofreading can change words; re-run the deterministic editorial gate.
                final_review = self.approve_manuscript(project_id).get("review") or {}
                if not final_review.get("passed"):
                    raise StudioError(
                        "editorial_review_failed_after_proofreading",
                        "the manuscript failed editorial review after proofreading",
                    )
                report["editorial_review_after_proofreading"] = final_review
                (project_dir / "proofreading.json").write_text(
                    json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                return report
            except ProofreadingUnavailable as exc:
                report = {"passed": False, "available": False, "error": str(exc)}
                (project_dir / "proofreading.json").write_text(
                    json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                raise StudioError("proofreading_unavailable", str(exc)) from exc
            except ProofreadingError as exc:
                report = {"passed": False, "available": True, "error": str(exc)}
                (project_dir / "proofreading.json").write_text(
                    json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                raise StudioError("proofreading_failed", str(exc)) from exc
            except StudioError as exc:
                report = {"passed": False, "available": exc.code != "proofreading_unavailable", "error": str(exc)}
                (project_dir / "proofreading.json").write_text(
                    json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                raise
            except Exception as exc:  # noqa: BLE001 - persist a truthful fail-closed report
                report = {"passed": False, "available": False, "error": f"{type(exc).__name__}: {exc}"}
                (project_dir / "proofreading.json").write_text(
                    json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                raise StudioError("proofreading_failed", str(exc)) from exc

        def generate_reference_pack() -> Dict[str, Any]:
            if demo:
                return {"passed": True, "skipped": "explicit demo run"}
            reference_dir = project_dir / "references"
            manifest_path = reference_dir / "reference_manifest.json"
            command = [
                sys.executable,
                str(root / "scripts" / "generate_references.py"),
                "--book", str(project_dir / BOOK_FILE),
                "--out", str(reference_dir),
                "--approve",
                "--max-retries", str(max(1, min(3, int(params.get("reference_retries", 2) or 2)))),
            ]
            code = self._run_command(command, logger, root)
            if code != 0 or not manifest_path.exists():
                raise StudioError(
                    "reference_generation_failed",
                    "character references could not be generated and approved; see the reference manifest/logs",
                )
            manifest = _read_json(manifest_path)
            sheet = (manifest.get("sheet") or {}).get("path")
            if manifest.get("approved") is not True or not sheet or not Path(sheet).is_file():
                raise StudioError(
                    "reference_approval_failed",
                    "character reference quality checks did not approve every required view and the reference sheet",
                )
            book = self.read_book(project_id)
            book["reference_sheet"] = str(sheet)
            book["reference_manifest"] = str(manifest_path)
            _json_write(project_dir / BOOK_FILE, book)
            return {"passed": True, "manifest": str(manifest_path), "sheet": str(sheet)}

        def run_visual_review() -> Dict[str, Any]:
            if demo:
                return {"passed": True, "skipped": "explicit demo run"}
            review_path = project_dir / "visual_review.json"
            command = [
                sys.executable,
                str(root / "scripts" / "visual_review.py"),
                "--book", str(project_dir / BOOK_FILE),
                "--art-dir", str(project_dir / "art"),
                "--out", str(review_path),
                "--scene-manifest", str(project_dir / "scene_prompts.json"),
                "--reference-manifest", str(project_dir / "references" / "reference_manifest.json"),
                "--repair-rounds", "1",
                "--max-retries", str(params.get("max_image_retries", 3)),
            ]
            code = self._run_command(command, logger, root)
            if code != 0 or not review_path.exists():
                raise StudioError(
                    "visual_review_failed",
                    "image-first visual review did not pass; production was stopped",
                )
            review = _read_json(review_path)
            if review.get("passed") is not True:
                raise StudioError(
                    "visual_review_failed",
                    "image-first visual review found defects; repair flagged pages before production",
                )
            return review

        def preflight_and_gate() -> Dict[str, Any]:
            preflight = self._run_preflight(project_dir, demo=demo, log=logger)
            return self._run_quality_gate(project_dir, demo=demo, preflight=preflight, log=logger)

        stages = [
            ("market_research", stage(5, "market research", lambda: self.run_market_research(project_id))),
            ("manuscript", stage(15, "write or ingest the manuscript", prepare_manuscript)),
            ("bilingual_alignment", stage(40, "bilingual alignment", lambda: self.ensure_bilingual(project_id, demo=demo, log=logger))),
            ("editorial_approval", stage(45, "editorial review and approval", review_manuscript)),
            ("proofreading", stage(49, "proofread all language editions", proofread_manuscript)),
            ("unload_writer_model", stage(50, "release writer model memory", lambda: self.unload_ollama(logger))),
            ("approved_character_references", stage(52, "generate and approve character reference views", generate_reference_pack)),
            ("illustrations_and_covers", stage(58, "generate scenes and covers", lambda: self.execute_job("art", project_id, params={**params, "demo": demo}, log=logger))),
            ("image_first_visual_review", stage(75, "review every illustration before layout", run_visual_review)),
            ("print_and_digital_exports", stage(82, "produce print and digital editions", lambda: self.execute_job("produce", project_id, params={**params, "demo": demo}, log=logger))),
            ("preflight_and_publication_gate", stage(94, "preflight and EPUB checks", preflight_and_gate)),
        ]
        results = PrefectOrchestrationService.run(
            flow_name="taleforge-full-auto",
            stages=stages,
            flask_app=application,
            log=logger,
        )
        step(100, "full auto complete")
        return {
            "ok": True,
            "market_brief": results.get("market_research"),
            "pack": str(project_dir / "pack"),
            "workflow": {
                "engine": PrefectOrchestrationService.engine_name(),
                "stages": list(results.keys()),
                "publication_gate": results.get("preflight_and_publication_gate"),
            },
        }

    def _write_studio_art_manifest(self, project_dir: Path, book: Dict[str, Any]) -> Dict[str, Any]:
        """Write the provenance contract consumed by PublicationGateService."""
        art_dir = project_dir / "art"
        prompts_path = project_dir / "scene_prompts.json"
        prompts = _read_json(prompts_path) if prompts_path.exists() else {}
        provider = prompts.get("provider") or {}
        reference_manifest = project_dir / "references" / "reference_manifest.json"
        reference_data = _read_json(reference_manifest) if reference_manifest.exists() else {}
        style_path = art_dir / "visual_style_bible.json"
        style_data = _read_json(style_path) if style_path.exists() else {}
        plan_path = art_dir / "visual_story_plan.json"
        plan_data = _read_json(plan_path) if plan_path.exists() else {}
        scene_alignment_path = art_dir / "scene_alignment.json"
        scene_alignment = _read_json(scene_alignment_path) if scene_alignment_path.exists() else {}
        character_consistency_path = art_dir / "character_consistency.json"
        image_files = sorted(
            path for path in art_dir.glob("*")
            if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
            and path.name != "reference_sheet.png"
        )
        portrait_risks = [
            item.get("page") for item in plan_data.get("pages") or []
            if item.get("shot_type") in ("wide", "medium_full", "medium")
            and (
                not item.get("environment_visible")
                or float(item.get("subject_area_ratio", 0) or 0)
                > {"wide": 0.24, "medium_full": 0.44, "medium": 0.55}.get(item.get("shot_type"), 0.24)
            )
        ]
        missing_items = sum(
            1 for item in prompts.get("items") or []
            if item.get("image") is None and not item.get("skipped") and item.get("spec")
        )
        story_pages = list(book.get("pages") or [])
        page_images = VisualReviewService._manifest_images(
            art_dir, str(prompts_path) if prompts_path.is_file() else None
        )
        scene_items_by_page = {
            int(item.get("page", 0)): item
            for item in prompts.get("items") or []
            if isinstance(item, dict) and int(item.get("page", 0) or 0) > 0
        }
        expected_story_pages = len(story_pages)
        story_image_paths = []
        for index, page in enumerate(story_pages, start=1):
            page_number = int(page.get("page", index) or index)
            filename = page_images.get(page_number)
            image_path = art_dir / filename if filename else None
            if image_path is None or not image_path.is_file():
                story_image_paths.append(None)
                continue
            scene_item = scene_items_by_page.get(page_number, {})
            story_image_paths.append({
                "page": page_number,
                "physical_page": int(
                    scene_item.get("physical_page", page.get("physical_page", page_number))
                ),
                "outer_side": scene_item.get("outer_side"),
                "gutter_side": scene_item.get("gutter_side"),
                "wide": bool(scene_item.get("wide")),
                "path": str(image_path.resolve()),
            })
        generated_story_pages = sum(path is not None for path in story_image_paths)
        missing_art = max(
            len(prompts.get("failed_pages") or []) + len(prompts.get("failed_covers") or []),
            missing_items,
            expected_story_pages - generated_story_pages,
        )
        covers = prompts.get("covers") or {}

        def cover_exists(side: str) -> bool:
            entry = covers.get(side) or {}
            image = entry.get("image") if isinstance(entry, dict) else entry
            image_path = image.get("path") if isinstance(image, dict) else image
            if not image_path:
                return False
            candidate = Path(str(image_path))
            return candidate.is_file() or (art_dir / candidate).is_file()

        covers_complete = all(cover_exists(side) for side in ("front", "back"))
        payload = {
            "reference_sheet": (reference_data.get("sheet") or {}).get("path"),
            "reference_manifest": str(reference_manifest),
            "covers": covers,
            "covers_complete": covers_complete,
            "images": [str(path) for path in image_files],
            "expected_story_pages": expected_story_pages,
            "generated_story_pages": generated_story_pages,
            "reading_direction": str(book.get("reading_direction") or "ltr"),
            "story_images": story_image_paths,
            "scene_alignment_path": (
                str(scene_alignment_path.resolve()) if scene_alignment_path.is_file() else ""
            ),
            "missing": missing_art,
            "provider": provider,
            "placeholder": not bool(provider.get("available")),
            "scene_alignment": scene_alignment,
            "visual_style_bible": {
                "path": str(style_path.resolve()) if style_path.is_file() else "",
                "fingerprint": style_data.get("fingerprint"),
                "passed": bool(style_data) and not VisualStyleBibleService.validate(style_data),
            },
            "shot_plan": {
                "path": str(plan_path.resolve()) if plan_path.is_file() else "",
                "passed": bool(plan_data.get("passed")),
                "distribution": plan_data.get("distribution") or {},
                "close_up_budget": plan_data.get("close_up_budget"),
                "portrait_risks": portrait_risks,
            },
            "character_consistency": {
                "path": str(character_consistency_path) if character_consistency_path.exists() else "",
            },
        }
        target = art_dir / "art_manifest.json"
        _json_write(target, payload)
        return payload

    def _run_preflight(
        self, project_dir: Path, demo: bool, log: Callable[[str], None]
    ) -> Dict[str, int]:
        pack = project_dir / "pack"
        codes: Dict[str, int] = {}
        if not pack.exists():
            log("preflight skipped: no pack folder")
            return codes
        root = Path(current_app.root_path).parent
        book_path = project_dir / BOOK_FILE
        book = _read_json(book_path) if book_path.exists() else {}
        trim = str(book.get("trim_size") or "US_8_5_X_8_5")
        candidates = sorted(pack.glob("*_interior.pdf"))
        if candidates:
            command = [
                sys.executable, str(root / "scripts" / "preflight.py"),
                "--pdf", str(candidates[0]), "--kind", "interior", "--trim", trim,
            ]
            if not demo:
                command.append("--require-pdfx")
            code = self._run_command(command, log, root)
            codes["interior"] = code
            if code != 0 and not demo:
                raise StudioError("preflight_failed", f"preflight exited with {code}")
            log(f"preflight interior: {'PASS' if code == 0 else 'demo warning'}")
        covers = sorted(pack.glob("*wrap*.pdf")) or sorted(pack.glob("*cover*.pdf"))
        if covers:
            command = [
                sys.executable, str(root / "scripts" / "preflight.py"),
                "--pdf", str(covers[0]), "--kind", "cover", "--trim", trim,
                "--page-count", "32",
            ]
            if not demo:
                command.append("--require-pdfx")
            code = self._run_command(command, log, root)
            codes["cover"] = code
            if code != 0 and not demo:
                raise StudioError("preflight_failed", f"cover preflight exited with {code}")
            log(f"preflight cover: {'PASS' if code == 0 else 'demo warning'}")
        return codes

    def _run_quality_gate(
        self,
        project_dir: Path,
        demo: bool,
        preflight: Dict[str, int],
        log: Callable[[str], None],
    ) -> Dict[str, Any]:
        pack = project_dir / "pack"
        epub_report: Dict[str, Any] = {}
        epubs = sorted(pack.glob("*.epub"))
        if epubs:
            epub_report = EbookService.validate_epub_fxl(
                str(epubs[0]), require_images=True, require_fonts=True, require_cover=True,
                require_epubcheck=not demo,
            )
        proof_path = project_dir / "proofreading.json"
        proofreading_report = _read_json(proof_path) if proof_path.exists() else None
        reference_manifest = project_dir / "references" / "reference_manifest.json"
        reference_data = _read_json(reference_manifest) if reference_manifest.exists() else {}
        reference = Path(str((reference_data.get("sheet") or {}).get("path") or ""))
        art_manifest = project_dir / "art" / "art_manifest.json"
        visual_review = project_dir / "visual_review.json"
        book_path = project_dir / BOOK_FILE
        book = _read_json(book_path) if book_path.exists() else {}
        trim = str(book.get("trim_size") or "US_8_5_X_8_5")
        gate = PublicationGateService(trim_size=trim, page_count=32).evaluate(
            art_dir=str(project_dir / "art"),
            reference_sheet=str(reference) if reference.is_file() else None,
            reference_manifest=str(reference_manifest) if reference_manifest.exists() else None,
            art_manifest=str(art_manifest) if art_manifest.exists() else None,
            visual_review=str(visual_review) if visual_review.exists() else None,
            demo=demo,
            preflight=preflight,
            epub_report=epub_report,
            proofreading_report=proofreading_report,
            proofreading_required=not demo,
        )
        (project_dir / "quality_gate.json").write_text(
            json.dumps(gate, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        log(
            f"quality gate: {'PASS' if gate['passed'] else 'FAIL'} "
            f"| publication ready: {gate['publication_ready']}"
        )
        if not demo and not gate["passed"]:
            raise StudioError(
                "quality_gate_failed",
                "publication quality gate failed; see quality_gate.json for the failing checks",
            )
        return gate

    def _build_coloring_and_zip(self, project_dir: Path, book: Dict[str, Any], log: Callable[[str], None]) -> None:
        pack = project_dir / "pack"
        pack.mkdir(parents=True, exist_ok=True)
        images = sorted((project_dir / "art").glob("page_*.png"))
        if images:
            try:
                line_dir = pack / "coloring_pages"
                lines = ColoringService.build_coloring_book([str(path) for path in images], str(line_dir))
                pdf = RenderService(str(pack)).render_coloring_book_pdf(
                    [{"kind": "title", "text": "Coloring Book"}] + [
                        {"page": index + 1, "image": path} for index, path in enumerate(lines)
                    ],
                    output_name=f"{_slug(book.get('title', 'book'))}_coloring_book.pdf",
                    title=f"{book.get('title', 'Storybook')} — Coloring Book",
                )
                log(f"coloring book: {pdf}")
            except Exception as exc:
                log(f"coloring book skipped: {exc}")
        zip_path = pack / f"{_slug(book.get('title', 'book'))}_complete.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(pack.rglob("*")):
                if path.is_file() and path != zip_path:
                    archive.write(path, path.relative_to(pack))
        log(f"complete zip: {zip_path}")
