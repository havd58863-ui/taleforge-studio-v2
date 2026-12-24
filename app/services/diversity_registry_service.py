"""Persistent diversity registry for ideas, titles, characters and refrains.

The registry is a small, reviewable JSON file in the repository. Production runs
also merge the private Hugging Face output history when a token is available, so
the next book cannot repeat the previous one even on a fresh Kaggle worker.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set

DEFAULT_REGISTRY_PATH = Path(__file__).resolve().parents[2] / "assets" / "diversity_registry.json"

GENERIC_TITLE_TOKENS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with",
    "new", "little", "big", "my", "his", "her", "book", "story", "tale",
}


def _tokens(text: str) -> Set[str]:
    return {
        token for token in re.findall(r"[a-z0-9]+", str(text).lower())
        if token not in GENERIC_TITLE_TOKENS and len(token) > 2
    }


@dataclass
class DiversityRegistry:
    records: List[Dict[str, Any]] = field(default_factory=list)
    source: str = "local"

    @property
    def titles(self) -> List[str]:
        return [str(record.get("title", "")).strip() for record in self.records if record.get("title")]

    @property
    def characters(self) -> List[str]:
        names: List[str] = []
        for record in self.records:
            for name in record.get("characters", []) or []:
                if name and name not in names:
                    names.append(str(name))
        return names

    @property
    def niches(self) -> List[str]:
        values: List[str] = []
        for record in self.records:
            for niche in record.get("niches", []) or []:
                if niche and niche not in values:
                    values.append(str(niche))
        return values

    @property
    def refrains(self) -> List[str]:
        values: List[str] = []
        for record in self.records:
            refrain = str(record.get("refrain", "") or "").strip()
            if refrain and refrain not in values:
                values.append(refrain)
        return values

    def recent_niches(self, limit: int = 2) -> List[str]:
        values: List[str] = []
        for record in self.records[-max(1, limit):]:
            for niche in record.get("niches", []) or []:
                if niche and niche not in values:
                    values.append(str(niche))
        return values

    def title_tokens(self) -> Set[str]:
        tokens: Set[str] = set()
        for title in self.titles:
            tokens.update(_tokens(title))
        return tokens

    def title_too_similar(self, title: str) -> Optional[str]:
        wanted = _tokens(title)
        if not wanted:
            return None
        for existing in self.titles:
            other = _tokens(existing)
            if not other:
                continue
            shared = wanted & other
            if len(shared) >= 2:
                return existing
            if shared and (len(wanted) <= 3 or len(other) <= 3):
                return existing
            if len(shared) / len(wanted | other) >= 0.45:
                return existing
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "titles": self.titles,
            "characters": self.characters,
            "niches": self.niches,
            "refrains": self.refrains,
            "records": self.records,
        }


class DiversityRegistryService:
    def __init__(self, path: Optional[str | Path] = None) -> None:
        self.path = Path(path or DEFAULT_REGISTRY_PATH)

    def _read_local(self) -> List[Dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return []
        rows = payload if isinstance(payload, list) else payload.get("records", [])
        return [row for row in rows if isinstance(row, dict)]

    def load(self, history: Any = None) -> DiversityRegistry:
        records = self._read_local()
        if history is not None:
            history_records = getattr(history, "records", None) or []
            for record in history_records:
                if isinstance(record, dict) and record.get("title"):
                    records.append(record)
            if not history_records:
                history_characters = [
                    str(name) for name in (getattr(history, "characters", []) or []) if name
                ]
                history_niches = [
                    str(niche) for niche in (getattr(history, "niches", []) or []) if niche
                ]
                history_refrains = [
                    str(refrain) for refrain in (getattr(history, "refrains", []) or []) if refrain
                ]
                if history_characters or history_niches or history_refrains:
                    records.append(
                        {
                            "title": "Published catalogue",
                            "characters": history_characters,
                            "niches": history_niches,
                            "refrain": history_refrains[0] if history_refrains else "",
                        }
                    )
        deduped: List[Dict[str, Any]] = []
        seen_titles: Set[str] = set()
        for record in records:
            title = str(record.get("title", "") or "").strip()
            if not title or title in seen_titles:
                continue
            seen_titles.add(title)
            deduped.append(record)
        return DiversityRegistry(records=deduped, source="local+hf" if history else "local")

    def record(
        self,
        idea: Dict[str, Any],
        brief: Any,
        niches: Optional[Iterable[str]] = None,
    ) -> Path:
        rows = self._read_local()
        title = str(idea.get("title", "") or "").strip()
        if not title:
            return self.path
        rows = [row for row in rows if str(row.get("title", "")).strip() != title]
        rows.append(
            {
                "title": title,
                "characters": [
                    str(character.get("name", "")).strip()
                    for character in (idea.get("characters") or [])
                    if str(character.get("name", "")).strip()
                ],
                "niches": sorted({str(niche) for niche in (niches or []) if str(niche)}),
                "refrain": str(
                    (brief.get("refrain", "") if isinstance(brief, dict) else getattr(brief, "refrain", ""))
                    or ""
                ).strip(),
                "central_object": str(idea.get("central_object", "") or "").strip(),
                "recorded_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(rows, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return self.path
