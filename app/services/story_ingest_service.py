"""Ingest a free-form story or manuscript and turn it into 24 story pages.

Supported inputs: ``.txt``, ``.md``, ``.json`` and ``.docx`` (read directly from
the OOXML package, so python-docx is not required).  The service is deliberately
deterministic: it preserves the author's sentences, balances them across the
trade-book page count, and creates a concrete scene brief for every page.
"""
from __future__ import annotations

import io
import json
import math
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional
from xml.etree import ElementTree as ET

from defusedxml import ElementTree as DefusedET
from defusedxml.common import DefusedXmlException

from PIL import Image, ImageDraw, ImageOps
from werkzeug.utils import secure_filename

TRADE_STORY_PAGES = 24
CHARACTER_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
REFERENCE_SHEET_SIZE = 2048
DOCX_NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
SENTENCE_SPLIT = re.compile(r"(?<=[.!?؟])\s+")
WHITESPACE = re.compile(r"\s+")


class StoryIngestError(ValueError):
    """Raised when an uploaded story cannot be turned into a valid manuscript."""


@dataclass
class IngestedStory:
    title: str = ""
    text: str = ""
    pages: List[str] = field(default_factory=list)
    characters: List[Dict[str, Any]] = field(default_factory=list)
    language: str = "en"
    language_secondary: str = ""
    source_format: str = "text"
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "text": self.text,
            "pages": self.pages,
            "characters": self.characters,
            "language": self.language,
            "language_secondary": self.language_secondary,
            "source_format": self.source_format,
            "warnings": self.warnings,
        }


class StoryIngestService:
    """Extract, normalise and split a user-supplied story."""

    @staticmethod
    def _clean(text: str) -> str:
        text = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
        text = re.sub(r"[\t ]+", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    @classmethod
    def extract_text(cls, filename: str, raw: bytes) -> str:
        suffix = Path(str(filename or "")).suffix.lower()
        if suffix == ".docx":
            return cls._docx_text(raw)
        if suffix == ".json":
            return cls._json_text(raw)
        if suffix in {".md", ".markdown"}:
            text = raw.decode("utf-8-sig", errors="replace")
            text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)
            text = re.sub(r"[*_`>]+", "", text)
            return cls._clean(text)
        if suffix not in {".txt", ".text", ""}:
            raise StoryIngestError(
                "unsupported story format; upload .txt, .md, .json or .docx"
            )
        return cls._clean(raw.decode("utf-8-sig", errors="replace"))

    @staticmethod
    def _docx_text(raw: bytes) -> str:
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                xml = archive.read("word/document.xml")
        except (KeyError, zipfile.BadZipFile) as exc:
            raise StoryIngestError("the .docx file is not a valid Word document") from exc
        try:
            root = DefusedET.fromstring(xml)
        except DefusedXmlException as exc:
            raise StoryIngestError("unsafe XML in .docx document") from exc
        except ET.ParseError as exc:
            raise StoryIngestError("the .docx document contains invalid XML") from exc
        paragraphs: List[str] = []
        for paragraph in root.findall(".//w:p", DOCX_NS):
            parts = [node.text or "" for node in paragraph.findall(".//w:t", DOCX_NS)]
            line = "".join(parts).strip()
            if line:
                paragraphs.append(line)
        return StoryIngestService._clean("\n\n".join(paragraphs))

    @staticmethod
    def _json_text(raw: bytes) -> str:
        try:
            payload = json.loads(raw.decode("utf-8-sig", errors="replace"))
        except ValueError as exc:
            raise StoryIngestError("the .json file is not valid JSON") from exc
        if isinstance(payload, list):
            return "\n\n".join(
                str(item.get("text", item)) if isinstance(item, dict) else str(item)
                for item in payload
            )
        if isinstance(payload, dict):
            for key in ("text", "story", "manuscript", "content", "body"):
                value = payload.get(key)
                if isinstance(value, str) and value.strip():
                    return StoryIngestService._clean(value)
            pages = payload.get("pages")
            if isinstance(pages, list):
                return "\n\n".join(
                    str(item.get("text", "")) if isinstance(item, dict) else str(item)
                    for item in pages
                )
        raise StoryIngestError("the JSON story has no text or pages field")

    @classmethod
    def split_pages(cls, text: str, target: int = TRADE_STORY_PAGES) -> List[str]:
        """Split prose into exactly ``target`` balanced pages without dropping text."""
        clean = cls._clean(text)
        if not clean:
            raise StoryIngestError("the story is empty")
        explicit = [part.strip() for part in re.split(r"\n\s*---+\s*\n", clean) if part.strip()]
        if len(explicit) == target:
            return explicit
        paragraphs = [part.strip() for part in re.split(r"\n\s*\n", clean) if part.strip()]
        if len(paragraphs) == target:
            return paragraphs

        units: List[str] = []
        for paragraph in paragraphs or [clean]:
            sentences = [item.strip() for item in SENTENCE_SPLIT.split(paragraph) if item.strip()]
            units.extend(sentences or [paragraph])
        if len(units) < target:
            units = [part.strip() for part in re.split(r"\n+", clean) if part.strip()] or units

        if len(units) >= target:
            total_words = sum(len(unit.split()) for unit in units)
            target_words = max(1, total_words / target)
            expanded: List[str] = []
            for unit in units:
                words = unit.split()
                if len(words) <= max(2, target_words * 1.4):
                    expanded.append(unit)
                    continue
                clauses = [part.strip() for part in re.split(r"(?<=[,;:])\s+", unit) if part.strip()]
                if len(clauses) > 1:
                    expanded.extend(clauses)
                    continue
                chunk = max(1, len(words) // max(1, round(len(words) / target_words)))
                expanded.extend(
                    " ".join(words[index:index + chunk])
                    for index in range(0, len(words), chunk)
                )
            pages: List[str] = [""] * target
            page_index = 0
            page_words = 0
            for unit in expanded:
                unit_words = len(unit.split())
                if (
                    page_index < target - 1
                    and page_words
                    and page_words + unit_words > target_words * 1.25
                ):
                    page_index += 1
                    page_words = 0
                pages[page_index] = f"{pages[page_index]} {unit}".strip()
                page_words += unit_words
            return pages

        # Very short story: split words into deterministic page-sized groups.
        words = clean.split()
        chunk = max(1, len(words) // target + (1 if len(words) % target else 0))
        pages = [" ".join(words[index:index + chunk]) for index in range(0, len(words), chunk)]
        while len(pages) < target:
            pages.append("")
        return pages[:target]

    @classmethod
    def ingest(
        cls,
        raw: bytes,
        filename: str = "",
        *,
        title: str = "",
        characters: Optional[Iterable[Dict[str, Any]]] = None,
        language: str = "en",
        language_secondary: str = "",
    ) -> IngestedStory:
        text = cls.extract_text(filename, raw)
        pages = cls.split_pages(text)
        story_title = title.strip()
        if not story_title:
            first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
            first_line = re.sub(
                r"^(?:page|chapter|part|seite|kapitel|فصل|صفحة)\s*\d+\s*[.:\-]\s*",
                "",
                first_line,
                flags=re.IGNORECASE,
            ).strip()
            words = first_line.split()
            story_title = " ".join(words[:8]) if words else "Untitled Story"
            if len(words) > 8:
                story_title = story_title.rstrip(" ,;:-")
        warnings: List[str] = []
        if sum(1 for page in pages if page.strip()) < TRADE_STORY_PAGES:
            warnings.append(
                "the uploaded story is shorter than 24 full pages; empty pages were kept so the trade layout stays valid"
            )
        return IngestedStory(
            title=story_title,
            text=text,
            pages=pages,
            characters=[dict(item) for item in (characters or [])],
            language=language,
            language_secondary=language_secondary,
            source_format=Path(filename or "text").suffix.lower().lstrip(".") or "text",
            warnings=warnings,
        )


    # --------------------------------------------------------- character images
    @staticmethod
    def _slug(value: str, fallback: str = "character") -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")
        return slug or fallback

    @classmethod
    def prepare_character_images(
        cls,
        project_dir: Path,
        images: Iterable[Any],
        characters: Optional[Iterable[Dict[str, Any]]] = None,
        names: Optional[Iterable[str]] = None,
    ) -> Dict[str, Any]:
        """Save uploaded character images and build one reusable reference sheet.

        Each image is linked to a character by explicit name hint, by a character
        name contained in the filename, or by the filename stem. The same files
        are mirrored into ``training/`` so they can be used as a LoRA dataset.
        """
        project = Path(project_dir)
        character_list = [dict(item) for item in (characters or [])]
        hints = [str(name or "").strip() for name in (names or [])]
        entries: List[Dict[str, Any]] = []
        rendered: List[tuple[str, Image.Image]] = []
        characters_dir = project / "uploads" / "characters"
        training_dir = project / "training" / "characters"
        characters_dir.mkdir(parents=True, exist_ok=True)
        training_dir.mkdir(parents=True, exist_ok=True)

        for index, item in enumerate(images or []):
            if isinstance(item, dict):
                filename = str(item.get("filename", ""))
                raw = item.get("data", b"")
            else:
                filename, raw = item
            filename = secure_filename(Path(str(filename or "")).name) or f"character-{index + 1}.png"
            suffix = Path(filename).suffix.lower()
            if suffix not in CHARACTER_IMAGE_EXTENSIONS:
                raise StoryIngestError(
                    "character images must be PNG, JPG/JPEG or WEBP"
                )
            try:
                with Image.open(io.BytesIO(raw)) as handle:
                    handle.verify()
                with Image.open(io.BytesIO(raw)) as handle:
                    image = ImageOps.exif_transpose(handle).convert("RGB")
            except Exception as exc:
                raise StoryIngestError(f"invalid character image '{filename}'") from exc

            hint = hints[index] if index < len(hints) else ""
            stem = Path(filename).stem
            name = hint or stem.replace("_", " ").replace("-", " ").strip()
            matched = None
            if hint:
                matched = next(
                    (character for character in character_list
                     if str(character.get("name", "")).strip().lower() == hint.lower()),
                    None,
                )
            if matched is None:
                matched = next(
                    (character for character in character_list
                     if str(character.get("name", "")).strip().lower() in stem.lower()),
                    None,
                )
            if matched is None and not hint and len(character_list) == 1:
                matched = character_list[0]
            if matched is not None:
                name = str(matched.get("name") or name).strip() or name
            slug = cls._slug(name or stem, f"character-{index + 1}")

            character_dir = characters_dir / slug
            character_dir.mkdir(parents=True, exist_ok=True)
            saved = character_dir / filename
            counter = 2
            while saved.exists():
                saved = character_dir / f"{Path(filename).stem}-{counter}{suffix}"
                counter += 1
            saved.write_bytes(raw)
            training = training_dir / f"{slug}-{index + 1:02d}{suffix}"
            training.write_bytes(raw)
            rendered.append((name, image))
            entries.append({
                "character": name,
                "character_slug": slug,
                "source_filename": filename,
                "image": str(saved.relative_to(project)),
                "training_image": str(training.relative_to(project)),
            })

            if matched is None:
                matched = {
                    "id": slug,
                    "name": name.title() if name.islower() else name,
                    "role": "character",
                    "visual_summary": "reference image supplied by the author",
                    "consistency_token": f"[{slug}_ref: author-supplied character reference]",
                }
                character_list.append(matched)
            references = matched.setdefault("reference_images", [])
            if str(saved) not in references:
                references.append(str(saved))
            matched["reference_image"] = str(saved)
            matched["training_images"] = list(matched.get("training_images", [])) + [str(training)]

        if not entries:
            return {"reference_sheet": "", "images": [], "characters": character_list}

        reference_path = project / "reference_sheet.png"
        if len(rendered) == 1:
            image = rendered[0][1]
            image.thumbnail((REFERENCE_SHEET_SIZE, REFERENCE_SHEET_SIZE), Image.Resampling.LANCZOS)
            image.save(reference_path, format="PNG", optimize=True)
        else:
            columns = max(1, math.ceil(math.sqrt(len(rendered))))
            rows = max(1, math.ceil(len(rendered) / columns))
            cell = REFERENCE_SHEET_SIZE // max(columns, rows)
            sheet = Image.new("RGB", (cell * columns, cell * rows), "#FFF9EF")
            draw = ImageDraw.Draw(sheet)
            for index, (name, image) in enumerate(rendered):
                fitted = ImageOps.contain(image, (cell, cell), Image.Resampling.LANCZOS)
                x = (index % columns) * cell + (cell - fitted.width) // 2
                y = (index // columns) * cell + (cell - fitted.height) // 2
                sheet.paste(fitted, (x, y))
                if name and name.isascii():
                    draw.rectangle(
                        ((index % columns) * cell, (index // columns + 1) * cell - 24,
                         (index % columns + 1) * cell, (index // columns + 1) * cell),
                        fill="#FFF9EF",
                    )
                    draw.text(
                        ((index % columns) * cell + 6, (index // columns + 1) * cell - 18),
                        name[:40],
                        fill="#2F4858",
                    )
            sheet.save(reference_path, format="PNG", optimize=True)

        manifest = {
            "reference_sheet": "reference_sheet.png",
            "images": entries,
        }
        (characters_dir / "manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        return {
            "reference_sheet": str(reference_path),
            "images": entries,
            "characters": character_list,
        }

    @staticmethod
    def scene_for_page(text: str, characters: Optional[Iterable[Dict[str, Any]]] = None) -> str:
        clean = WHITESPACE.sub(" ", str(text or "")).strip()
        if not clean:
            return "A quiet establishing illustration for the story page."
        chosen: List[str] = []
        for sentence in SENTENCE_SPLIT.split(clean):
            chosen.append(sentence.strip())
            if len(" ".join(chosen).split()) >= 8:
                break
        scene = " ".join(chosen)[:260].strip()
        names = [str(item.get("name", "")).strip() for item in (characters or []) if item.get("name")]
        if names:
            return f"{scene} Featuring {', '.join(names[:3])}."
        return scene
