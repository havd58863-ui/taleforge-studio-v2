"""Deterministic scene filenames used by text-only and art production stages."""
from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from app.services.book_structure_service import FRONT_MATTER_PAGES, BookStructure, BookPage


def scene_path_for_page(structure: BookStructure, page: BookPage, art_dir: Path) -> Optional[Path]:
    if page.kind != "story":
        return None
    if page.spread == "left":
        return art_dir / f"wide_{page.page:03d}.png"
    if page.spread == "right":
        return art_dir / f"wide_{page.page - 1:03d}.png"
    story_index = page.page - FRONT_MATTER_PAGES
    return art_dir / f"page_{story_index:03d}.png"


def scene_image_plan(structure: BookStructure, art_dir: Path) -> List[Optional[str]]:
    """Return the exact paths generate_scenes.py will write, without requiring files."""
    return [
        str(path) if (path := scene_path_for_page(structure, page, art_dir)) else None
        for page in structure.pages
    ]

