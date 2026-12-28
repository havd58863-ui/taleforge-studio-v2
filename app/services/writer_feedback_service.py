"""Append-only writer feedback data and dynamic few-shot selection.

Each successful editor -> writer repair is stored as a standard JSONL
system/user/assistant turn.  Thinking blocks are removed before anything is
written, so the training set and the next prompt never contain raw reasoning.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from app.services.huggingface_revision_service import resolve_hf_revision

DEFAULT_PATH = Path(
    os.getenv("TALEFORGE_WRITER_FEEDBACK_PATH", "data/writer_feedback.jsonl")
)
DEFAULT_REPO = os.getenv("HF_WRITER_DATA_REPO", "youssine/taleforge-writer-data")

THINKING_RE = re.compile(r"<think\b[^>]*>.*?</think\s*>", re.I | re.S)


def clean_text(text: str) -> str:
    return THINKING_RE.sub("", str(text or "")).strip()


class WriterFeedbackService:
    def __init__(self, path: Optional[str | Path] = None, repo_id: Optional[str] = None) -> None:
        self.path = Path(path or DEFAULT_PATH)
        self.repo_id = (repo_id or DEFAULT_REPO).strip()

    def append(self, record: Dict[str, Any]) -> None:
        payload = dict(record)
        payload.setdefault("schema", "taleforge.writer_feedback.v1")
        payload.setdefault("created_at", datetime.now(timezone.utc).isoformat())
        for key in ("system", "user", "assistant"):
            if key in payload:
                payload[key] = clean_text(payload[key])
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")

    def record_repair(
        self,
        *,
        page: int,
        system: str,
        user: str,
        rejected: str,
        accepted: str,
        issues: Iterable[str],
        character_cards: Iterable[Dict[str, Any]],
        book: str = "",
    ) -> None:
        self.append(
            {
                "kind": "repair",
                "approved": True,
                "page": int(page),
                "book": book,
                "issues": [clean_text(item) for item in issues],
                "rejected": clean_text(rejected),
                "character_cards": list(character_cards),
                "system": system,
                "user": user,
                "assistant": clean_text(accepted),
            }
        )

    def records(self, approved_only: bool = True) -> List[Dict[str, Any]]:
        if not self.path.exists():
            return []
        records: List[Dict[str, Any]] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                item = json.loads(line)
            except (OSError, ValueError):
                continue
            if not isinstance(item, dict):
                continue
            if approved_only and not item.get("approved"):
                continue
            if all(clean_text(item.get(key, "")) for key in ("system", "user", "assistant")):
                records.append(item)
        return records

    def best_examples(self, limit: int = 3) -> List[Dict[str, str]]:
        """Newest approved repairs, deduplicated by accepted assistant text."""
        seen: set[str] = set()
        examples: List[Dict[str, str]] = []
        for item in reversed(self.records()):
            assistant = clean_text(item.get("assistant", ""))
            if assistant in seen:
                continue
            seen.add(assistant)
            examples.append(
                {
                    "system": clean_text(item.get("system", "")),
                    "user": clean_text(item.get("user", "")),
                    "assistant": assistant,
                    "page": item.get("page"),
                    "issues": [clean_text(value) for value in item.get("issues", [])],
                    "rejected": clean_text(item.get("rejected", "")),
                }
            )
            if len(examples) >= max(1, int(limit)):
                break
        return list(reversed(examples))

    @staticmethod
    def _compact(item: Dict[str, Any]) -> str:
        """Keep few-shot prompts small; full editor prompts nest and explode."""
        assistant = clean_text(item.get("assistant", ""))[:500]
        issues = "; ".join(clean_text(value) for value in item.get("issues", []))[:400]
        rejected = clean_text(item.get("rejected", ""))[:300]
        if issues or rejected:
            return (
                f"PAGE {item.get('page', '?')}\n"
                f"DEFECTS: {issues or '(see rejected line)'}\n"
                f"REJECTED: {rejected or '(not recorded)'}\n"
                f"ACCEPTED: {assistant}"
            )
        note = clean_text(item.get("user", ""))[:900]
        return f"EDITOR NOTE:\n{note}\nACCEPTED: {assistant}"

    @staticmethod
    def format_examples(examples: Iterable[Dict[str, Any]]) -> str:
        return "\n\n".join(
            f"EXAMPLE {index}\n{WriterFeedbackService._compact(item)}"
            for index, item in enumerate(examples, start=1)
        )

    @staticmethod
    def _lines(path: Path) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                records.append(item)
        return records

    def _merged_payload(self, remote: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        merged: List[Dict[str, Any]] = []
        seen: set[str] = set()
        for item in [*remote, *self._lines(self.path)]:
            key = json.dumps(item, ensure_ascii=False, sort_keys=True)
            if key in seen:
                continue
            seen.add(key)
            merged.append(item)
        return merged

    def upload(self, repo_id: Optional[str] = None) -> Dict[str, Any]:
        token = os.getenv("HF_TOKEN", "").strip()
        if not token:
            return {"uploaded": False, "reason": "HF_TOKEN is not set"}
        if not self.path.exists():
            return {"uploaded": False, "reason": "no writer_feedback.jsonl in this run"}
        try:
            from huggingface_hub import HfApi, hf_hub_download

            api = HfApi(token=token)
            repo = (repo_id or self.repo_id or DEFAULT_REPO).strip()
            api.create_repo(repo_id=repo, repo_type="dataset", private=True, exist_ok=True)
            remote: List[Dict[str, Any]] = []
            remote_files = api.list_repo_files(repo_id=repo, repo_type="dataset")
            if "writer_feedback.jsonl" in remote_files:
                revision = resolve_hf_revision(repo, repo_type="dataset", token=token, api=api)
                pinned_files = api.list_repo_files(
                    repo_id=repo, repo_type="dataset", revision=revision
                )
                if "writer_feedback.jsonl" in pinned_files:
                    cached = hf_hub_download(
                        repo_id=repo,
                        filename="writer_feedback.jsonl",
                        repo_type="dataset",
                        token=token,
                        revision=revision,
                    )
                    remote = self._lines(Path(cached))
            merged = self._merged_payload(remote)
            upload_path = self.path.with_name(f"{self.path.name}.merged")
            upload_path.write_text(
                "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in merged),
                encoding="utf-8",
            )
            try:
                api.upload_file(
                    path_or_fileobj=str(upload_path),
                    path_in_repo="writer_feedback.jsonl",
                    repo_id=repo,
                    repo_type="dataset",
                    commit_message="TaleForge writer feedback update",
                )
            finally:
                upload_path.unlink(missing_ok=True)
            return {
                "uploaded": True,
                "repo": repo,
                "url": f"https://huggingface.co/datasets/{repo}/blob/main/writer_feedback.jsonl",
                "records": len(merged),
            }
        except Exception as exc:  # noqa: BLE001 - reported, never hides a book
            return {"uploaded": False, "reason": f"{type(exc).__name__}: {exc}"}
