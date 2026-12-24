"""Offline proofreading before a manuscript can be approved.

The preferred backend is LanguageTool's offline engine through
``language_tool_python`` (Java required). Kovid Goyal's ``langtool`` CLI can be
used with ``LANGTOOL_BIN`` when installed; the Java backend is the documented
fallback and is what CI exercises when available.

Corrections are never applied by string replacement here. The service reports
the exact matches, then asks the writer model to rewrite the affected pages.
"""
from __future__ import annotations

import atexit
import json
import os
import shutil
import subprocess
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

LANGUAGE_CODES = {"en": "en-US", "de": "de-DE", "es": "es", "fr": "fr", "ar": "ar"}
CRITICAL_ISSUE_TYPES = {
    "misspelling", "grammar", "typographical", "duplication", "punctuation",
    "typography", "capitalization", "agreement", "sentence_structure",
}
CRITICAL_CATEGORIES = {"TYPOS", "GRAMMAR", "PUNCTUATION", "CASING", "CONFUSION"}


class ProofreadingUnavailable(RuntimeError):
    """Raised when strict production has no offline proofreading backend."""


class ProofreadingError(RuntimeError):
    """Raised when critical errors remain after the model repair loop."""


@dataclass
class ProofMatch:
    message: str
    offset: int
    length: int
    rule_id: str
    issue_type: str
    category: str
    replacements: List[str] = field(default_factory=list)
    critical: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "message": self.message,
            "offset": self.offset,
            "length": self.length,
            "rule_id": self.rule_id,
            "issue_type": self.issue_type,
            "category": self.category,
            "replacements": self.replacements[:5],
            "critical": self.critical,
        }


class ProofreadingService:
    """LanguageTool-backed proofreading for configured production locales."""

    _tools: Dict[str, Any] = {}

    def __init__(self, strict: Optional[bool] = None) -> None:
        self.strict = (
            os.getenv("STRICT_PRODUCTION", "").strip().lower() in ("1", "true", "yes")
            if strict is None else bool(strict)
        )

    @staticmethod
    def language_code(language: str) -> str:
        normalized = (language or "en").strip().lower()
        if normalized in LANGUAGE_CODES:
            return LANGUAGE_CODES[normalized]
        for locale in LANGUAGE_CODES.values():
            if normalized == locale.lower():
                return locale
        raise ProofreadingUnavailable(
            f"no configured LanguageTool locale for language '{normalized}'"
        )

    @staticmethod
    def _langtool_cli(text: str, language: str) -> Optional[Dict[str, Any]]:
        binary = os.getenv("LANGTOOL_BIN", "").strip()
        if not binary or not Path(binary).exists():
            return None
        try:
            result = subprocess.run(
                [binary, "check", "--json", "--language", ProofreadingService.language_code(language), "-"],
                input=text, capture_output=True, text=True, timeout=60,
            )
            if result.returncode not in (0, 1):
                return None
            payload = json.loads(result.stdout or "{}")
            raw = payload.get("matches") or []
            matches = [
                ProofMatch(
                    message=str(item.get("message", "")),
                    offset=int(item.get("offset", 0) or 0),
                    length=int(item.get("length", 0) or 0),
                    rule_id=str((item.get("rule") or {}).get("id", "")),
                    issue_type=str((item.get("rule") or {}).get("issueType", "")),
                    category=str((item.get("rule") or {}).get("category", {}).get("id", "")),
                    replacements=[str(value) for value in (item.get("replacements") or [])][:5],
                    critical=str((item.get("rule") or {}).get("issueType", "")).lower()
                    in CRITICAL_ISSUE_TYPES,
                )
                for item in raw
            ]
            return {
                "language": ProofreadingService.language_code(language),
                "backend": "langtool",
                "available": True,
                "matches": [item.to_dict() for item in matches],
                "critical": sum(1 for item in matches if item.critical),
                "errors": len(matches),
                "passed": not any(item.critical for item in matches),
            }
        except Exception:
            return None

    def _tool(self, language: str):
        code = self.language_code(language)
        if code in self._tools:
            return self._tools[code]
        try:
            import language_tool_python
        except Exception as exc:  # noqa: BLE001 - reported as unavailable
            raise ProofreadingUnavailable(
                "language_tool_python is not installed; install requirements-optional.txt"
            ) from exc
        if not shutil.which("java"):
            raise ProofreadingUnavailable(
                "LanguageTool needs Java; install default-jre-headless or use a langtool binary"
            )
        tool = language_tool_python.LanguageTool(code)
        self._tools[code] = tool
        return tool

    @property
    def available(self) -> bool:
        try:
            self._tool("en")
            return True
        except ProofreadingUnavailable:
            return False

    @staticmethod
    def _critical(match: Any) -> bool:
        issue = str(getattr(match, "rule_issue_type", "") or "").lower()
        category = str(getattr(match, "category", "") or "").upper()
        rule_id = str(getattr(match, "rule_id", "") or "").upper()
        if issue in CRITICAL_ISSUE_TYPES or category in CRITICAL_CATEGORIES:
            return True
        return rule_id.startswith(("MORFOLOGIK", "GRAMMAR", "TYPOS", "PUNCT"))

    def check_text(self, text: str, language: str = "en") -> Dict[str, Any]:
        code = self.language_code(language)
        cli = self._langtool_cli(text or "", language)
        if cli is not None:
            return cli
        try:
            tool = self._tool(language)
        except ProofreadingUnavailable as exc:
            if self.strict:
                raise
            return {
                "language": code,
                "backend": "unavailable",
                "available": False,
                "reason": str(exc),
                "matches": [],
                "critical": 0,
                "errors": 0,
            }
        matches = [
            ProofMatch(
                message=str(getattr(item, "message", "")),
                offset=int(getattr(item, "offset", 0) or 0),
                length=int(getattr(item, "error_length", 0) or 0),
                rule_id=str(getattr(item, "rule_id", "")),
                issue_type=str(getattr(item, "rule_issue_type", "")),
                category=str(getattr(item, "category", "")),
                replacements=[str(value) for value in (getattr(item, "replacements", []) or [])][:5],
                critical=self._critical(item),
            )
            for item in tool.check(text or "")
        ]
        critical = [item for item in matches if item.critical]
        return {
            "language": code,
            "backend": "language_tool_python",
            "available": True,
            "matches": [item.to_dict() for item in matches],
            "critical": len(critical),
            "errors": len(matches),
            "passed": not critical,
        }

    def proofread_pages(self, pages: Iterable[Dict[str, Any]], language: str = "en") -> Dict[str, Any]:
        reports = []
        total_critical = 0
        total_errors = 0
        for index, page in enumerate(pages):
            report = self.check_text(str(page.get("text", "") or ""), language)
            report["page"] = int(page.get("page", index + 1) or index + 1)
            reports.append(report)
            total_critical += int(report["critical"])
            total_errors += int(report["errors"])
        available = bool(reports) and all(bool(item.get("available")) for item in reports)
        passed = available and all(bool(item.get("passed")) for item in reports)
        return {
            "language": self.language_code(language),
            "pages": reports,
            "available": available,
            "critical": total_critical,
            "errors": total_errors,
            "passed": passed,
            "reason": "proofreading backend unavailable or one or more pages were not checked"
            if not available else "",
        }

    @staticmethod
    def _repair_prompt(report: Dict[str, Any], language: str) -> tuple[str, str]:
        system = (
            "You are a senior copy editor for children's picture books. "
            "Fix only the listed language errors. Keep the author's voice, rhythm, "
            "refrain and page order. Do not add or remove story events."
        )
        user = (
            f"Rewrite the affected page text in {language}. Return only JSON: "
            '[{"page":1,"text":"..."}].\n'
            "Fix every critical spelling, grammar and punctuation error listed below. "
            "Never replace a phrase mechanically; rewrite the sentence naturally.\n\n"
            + json.dumps(report, ensure_ascii=False)[:12000]
        )
        return system, user

    def repair_with_llm(
        self,
        pages: List[Dict[str, Any]],
        report: Dict[str, Any],
        llm: Any,
        language: str = "en",
        max_tokens: int = 6000,
    ) -> Optional[List[Dict[str, Any]]]:
        if not getattr(llm, "available", False):
            return None
        system, user = self._repair_prompt(report, language)
        try:
            result = llm.complete(system, user, max_tokens=max_tokens, json_mode=False)
            from app.services.llm_client import extract_json

            payload = extract_json(result.text)
            if not isinstance(payload, list):
                return None
            by_page = {
                int(item.get("page")): str(item.get("text", "") or "").strip()
                for item in payload
                if isinstance(item, dict) and item.get("page") is not None
            }
            if not by_page:
                return None
            repaired = []
            for index, page in enumerate(pages):
                number = int(page.get("page", index + 1) or index + 1)
                if number in by_page and by_page[number]:
                    repaired.append({**page, "text": by_page[number]})
                else:
                    repaired.append(dict(page))
            return repaired
        except Exception:  # noqa: BLE001 - a failed repair is reported by the caller
            return None

    def proofread_and_repair(
        self,
        pages: List[Dict[str, Any]],
        language: str = "en",
        llm: Any = None,
        rounds: int = 2,
    ) -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
        current = [dict(page) for page in pages]
        reports = []
        for _ in range(max(1, rounds)):
            report = self.proofread_pages(current, language)
            reports.append(report)
            if report["passed"] or llm is None:
                return current, report
            repaired = self.repair_with_llm(current, report, llm, language)
            if repaired is None:
                return current, report
            current = repaired
        final = self.proofread_pages(current, language)
        reports.append(final)
        if self.strict and not final["passed"]:
            raise ProofreadingError(
                f"critical {self.language_code(language)} errors remain after {rounds} repair rounds"
            )
        return current, final


def close_proofreading_tools() -> None:
    for tool in list(ProofreadingService._tools.values()):
        try:
            tool.close()
        except Exception:
            pass
    ProofreadingService._tools.clear()


atexit.register(close_proofreading_tools)
