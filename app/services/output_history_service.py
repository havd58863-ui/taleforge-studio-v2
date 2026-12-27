"""Read the published-output history to prevent duplicate books.

The private Hugging Face output dataset is the canonical history. The service
only reads manuscript/idea metadata, never credentials or generated binaries.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from hf_revision import resolve_hf_revision


def normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


@dataclass
class HistorySnapshot:
    repo_id: str = ""
    titles: List[str] = field(default_factory=list)
    characters: List[str] = field(default_factory=list)
    niches: List[str] = field(default_factory=list)
    refrains: List[str] = field(default_factory=list)
    records: List[Dict[str, Any]] = field(default_factory=list)
    files: List[str] = field(default_factory=list)
    available: bool = False
    error: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "repo_id": self.repo_id,
            "titles": list(self.titles),
            "characters": list(self.characters),
            "niches": list(self.niches),
            "refrains": list(self.refrains),
            "records": list(self.records),
            "files": list(self.files),
            "available": self.available,
            "error": self.error,
        }

    def duplicate_title(self, title: str) -> bool:
        wanted = normalize(title)
        return bool(wanted) and wanted in {normalize(item) for item in self.titles}

    def duplicate_character(self, name: str) -> bool:
        wanted = normalize(name)
        return bool(wanted) and wanted in {normalize(item) for item in self.characters}


class OutputHistoryService:
    def __init__(
        self,
        repo_id: Optional[str] = None,
        token: Optional[str] = None,
        api: Any = None,
        repo_type: str = "dataset",
    ) -> None:
        self.repo_id = repo_id or os.getenv("HF_REPO_ID", "").strip() or "youssine/taleforge-outputs"
        self.token = token or os.getenv("HF_TOKEN", "").strip()
        self.repo_type = repo_type
        self._api = api

    def _client(self):
        if self._api is not None:
            return self._api
        if not self.token:
            return None
        try:
            from huggingface_hub import HfApi

            self._api = HfApi(token=self.token)
            return self._api
        except Exception:
            return None

    @staticmethod
    def _extract(payload: Dict[str, Any], path: str) -> tuple:
        title = str(payload.get("title", "") or "").strip()
        characters = payload.get("characters") or payload.get("idea", {}).get("characters") or []
        names = [
            str(character.get("name", "") or "").strip()
            for character in characters
            if isinstance(character, dict)
        ]
        market = payload.get("market_brief") or {}
        opportunity = payload.get("market_opportunity") or {}
        niches = market.get("tropes") or opportunity.get("tropes") or []
        brief = payload.get("brief") or {}
        refrain = brief.get("refrain") or payload.get("refrain") or ""
        return title, [name for name in names if name], [str(n) for n in niches if n], str(refrain), path

    def snapshot(self, limit: int = 200) -> HistorySnapshot:
        api = self._client()
        snapshot = HistorySnapshot(repo_id=self.repo_id)
        if api is None:
            snapshot.error = "Hugging Face history is unavailable (no token or client)"
            return snapshot
        try:
            revision = resolve_hf_revision(
                "HF_OUTPUT_HISTORY_REVISION",
                repo_id=self.repo_id,
                repo_type=self.repo_type,
                api=api,
            )
            files = api.list_repo_files(
                self.repo_id, repo_type=self.repo_type, revision=revision
            )
        except Exception as exc:  # noqa: BLE001 - history is advisory, not a hard blocker
            snapshot.error = f"{type(exc).__name__}: {exc}"
            return snapshot

        snapshot.files = sorted(files)
        candidates = [
            path for path in snapshot.files
            if path.endswith(("manuscript.json", "idea.json"))
            and (path.startswith("runs/") or path.count("/") <= 1)
        ][:limit]
        for path in candidates:
            try:
                from huggingface_hub import hf_hub_download

                local = hf_hub_download(
                    repo_id=self.repo_id,
                    filename=path,
                    repo_type=self.repo_type,
                    token=self.token,
                    revision=revision,
                )
                payload = json.loads(Path(local).read_text(encoding="utf-8"))
                if not isinstance(payload, dict):
                    continue
                title, characters, niches, refrain, _ = self._extract(payload, path)
                if title and title not in snapshot.titles:
                    snapshot.titles.append(title)
                for name in characters:
                    if name not in snapshot.characters:
                        snapshot.characters.append(name)
                for niche in niches:
                    if niche not in snapshot.niches:
                        snapshot.niches.append(niche)
                if refrain and refrain not in snapshot.refrains:
                    snapshot.refrains.append(refrain)
                if title:
                    snapshot.records.append(
                        {
                            "title": title,
                            "characters": characters,
                            "niches": niches,
                            "refrain": refrain,
                        }
                    )
            except Exception:
                continue
        snapshot.available = True
        return snapshot
