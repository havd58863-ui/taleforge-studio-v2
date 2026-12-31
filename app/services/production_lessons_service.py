"""Lightweight production memory shared between books.

The file is deliberately small: it records the market gap, the recurring
warning codes and the measured craft/editorial/visual scores. The next idea and
the next manuscript receive that summary as guidance, so the factory stops
repeating the same defect instead of rediscovering it every run.
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from hf_revision import resolve_hf_revision

DEFAULT_PATH = Path(os.getenv("TALEFORGE_LESSONS_PATH", "production_lessons.json"))
MAX_ENTRIES = 50

VISUAL_DEFECT_RULES = (
    ("missing_illustration", ("missing illustration",)),
    ("character_mismatch", (
        "character mismatch", "identity mismatch", "identity drift", "wrong character",
        "human girl", "portrait instead", "does not match the reference",
    )),
    ("clothing_mismatch", ("clothing", "outfit", "garment", "pajama", "dress")),
    ("scene_mismatch", (
        "scene mismatch", "missing the", "does not depict", "setting", "action",
        "prop", "object", "background",
    )),
    ("anatomy", ("anatomy", "finger", "limb", "deformed", "extra eye", "broken hand")),
    ("text_area", ("text area", "quadrant", "clutter", "negative space")),
    ("sharpness", ("blur", "sharp", "resolution", "dpi")),
    ("duplicate", ("duplicate", "same image")),
    ("reference_drift", ("reference similarity", "visual similarity", "drifted", "drift", "style drift")),
)


def _normalise_code(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").lower()).strip("_")


def _words(text: str) -> list[str]:
    return re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ']+", str(text or ""))


def _opening_pattern(text: str) -> str:
    words = _words(text)
    return " ".join(words[:2]).lower() if words else ""


def _ending_pattern(text: str) -> str:
    words = _words(text)
    if not words:
        return ""
    stripped = str(text or "").rstrip()
    if stripped.endswith("?"):
        terminal = "?"
    elif stripped.endswith("!"):
        terminal = "!"
    elif stripped.endswith("...") or stripped.endswith("…"):
        terminal = "..."
    else:
        terminal = "."
    return " ".join(words[-2:]).lower() + terminal


def _page_turn_pattern(text: str) -> str:
    stripped = str(text or "").rstrip()
    if stripped.endswith("?"):
        return "question"
    if stripped.endswith("!"):
        return "exclamation"
    if stripped.endswith("...") or stripped.endswith("…"):
        return "ellipsis"
    return "statement"


def _visual_codes(defects: list[str]) -> list[str]:
    text = " ".join(str(item) for item in defects).lower()
    codes: list[str] = []
    for code, needles in VISUAL_DEFECT_RULES:
        if any(needle in text for needle in needles):
            codes.append(code)
    return codes or ["visual_other"]


class ProductionLessonsService:
    def __init__(
        self,
        path: Optional[str | Path] = None,
        repo_id: Optional[str] = None,
        filename: str = "production_lessons.json",
    ) -> None:
        self.path = Path(path or DEFAULT_PATH)
        self.repo_id = (repo_id or os.getenv("HF_REPO_ID", "")).strip()
        self.filename = filename

    def load(self) -> Dict[str, Any]:
        if self.path.exists():
            try:
                payload = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    return payload
            except (OSError, ValueError):
                pass
        if self.repo_id and os.getenv("HF_TOKEN"):
            try:
                from huggingface_hub import hf_hub_download

                revision = resolve_hf_revision(
                    "HF_PRODUCTION_LESSONS_REVISION",
                    repo_id=self.repo_id,
                    repo_type="dataset",
                )
                downloaded = hf_hub_download(
                    repo_id=self.repo_id,
                    filename=self.filename,
                    repo_type="dataset",
                    token=os.getenv("HF_TOKEN"),
                    revision=revision,
                )
                payload = json.loads(Path(downloaded).read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    self.path.write_text(
                        json.dumps(payload, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                    return payload
            except Exception:
                pass
        return {"schema": "taleforge.production_lessons.v1", "entries": []}

    def summary(self, limit: int = 8) -> Dict[str, Any]:
        entries = list(self.load().get("entries") or [])[-max(1, int(limit)):]
        warning_counts: Counter = Counter()
        error_counts: Counter = Counter()
        visual_counts: Counter = Counter()
        opening_counts: Counter = Counter()
        ending_counts: Counter = Counter()
        page_turn_counts: Counter = Counter()
        narrative_form_counts: Counter = Counter()
        recent_narrative_forms: List[str] = []
        gaps: List[str] = []
        craft: List[float] = []
        editorial: List[float] = []
        visual: List[float] = []
        for entry in entries:
            if entry.get("warning_counts"):
                warning_counts.update({
                    _normalise_code(code): int(count)
                    for code, count in (entry.get("warning_counts") or {}).items()
                    if _normalise_code(code)
                })
            else:
                for code in entry.get("warning_codes") or []:
                    if _normalise_code(code):
                        warning_counts[_normalise_code(code)] += 1
            if entry.get("error_counts"):
                error_counts.update({
                    _normalise_code(code): int(count)
                    for code, count in (entry.get("error_counts") or {}).items()
                    if _normalise_code(code)
                })
            else:
                for code in entry.get("error_codes") or []:
                    if _normalise_code(code):
                        error_counts[_normalise_code(code)] += 1
            if entry.get("visual_failure_counts"):
                visual_counts.update({
                    _normalise_code(code): int(count)
                    for code, count in (entry.get("visual_failure_counts") or {}).items()
                    if _normalise_code(code)
                })
            else:
                for code in entry.get("visual_failure_codes") or []:
                    if _normalise_code(code):
                        visual_counts[_normalise_code(code)] += 1
            for pattern in entry.get("opening_patterns") or []:
                if str(pattern).strip():
                    opening_counts[str(pattern).strip()] += 1
            for pattern in entry.get("ending_patterns") or []:
                if str(pattern).strip():
                    ending_counts[str(pattern).strip()] += 1
            for pattern in entry.get("page_turn_patterns") or []:
                if str(pattern).strip():
                    page_turn_counts[str(pattern).strip()] += 1
            form = str(entry.get("narrative_form", "") or "").strip()
            if form:
                narrative_form_counts[form] += 1
                if form in recent_narrative_forms:
                    recent_narrative_forms.remove(form)
                recent_narrative_forms.append(form)
            gap = str(entry.get("market_gap", "") or "").strip()
            if gap and gap not in gaps:
                gaps.append(gap)
            for key, target in (
                ("craft_score", craft),
                ("editorial_score", editorial),
                ("visual_score", visual),
            ):
                value = entry.get(key)
                if isinstance(value, (int, float)):
                    target.append(float(value))
        return {
            "entries": len(entries),
            "recent_gaps": gaps[-5:],
            "recent_narrative_forms": list(reversed(recent_narrative_forms[-4:])),
            "narrative_form_counts": dict(narrative_form_counts),
            "recurring_warnings": [
                {"code": code, "count": count}
                for code, count in warning_counts.most_common(8)
            ],
            "recurring_errors": [
                {"code": code, "count": count}
                for code, count in error_counts.most_common(8)
            ],
            "visual_failure_rules": [
                {"code": code, "count": count}
                for code, count in visual_counts.most_common(8)
            ],
            "successful_openings": [
                {"pattern": pattern, "count": count}
                for pattern, count in opening_counts.most_common(6)
            ],
            "successful_endings": [
                {"pattern": pattern, "count": count}
                for pattern, count in ending_counts.most_common(6)
            ],
            "page_turn_patterns": [
                {"pattern": pattern, "count": count}
                for pattern, count in page_turn_counts.most_common(6)
            ],
            "average_craft": round(sum(craft) / len(craft), 1) if craft else None,
            "average_editorial": round(sum(editorial) / len(editorial), 1) if editorial else None,
            "average_visual": round(sum(visual) / len(visual), 1) if visual else None,
        }

    def prompt_lines(self, limit: int = 8) -> List[str]:
        summary = self.summary(limit=limit)
        lines: List[str] = []
        if summary["recurring_errors"]:
            lines.append(
                "Recurring errors from previous books (must not recur): "
                + ", ".join(
                    f"{item['code']} x{item['count']}"
                    for item in summary["recurring_errors"]
                )
            )
        if summary["recurring_warnings"]:
            lines.append(
                "Recurring warnings from previous books (avoid them): "
                + ", ".join(
                    f"{item['code']} x{item['count']}"
                    for item in summary["recurring_warnings"]
                )
            )
        if summary["visual_failure_rules"]:
            lines.append(
                "Recurring visual defects to prevent: "
                + ", ".join(
                    f"{item['code']} x{item['count']}"
                    for item in summary["visual_failure_rules"]
                )
            )
        if summary["recent_gaps"]:
            lines.append("Market gaps already used recently: " + "; ".join(summary["recent_gaps"]))
        if summary["recent_narrative_forms"]:
            lines.append(
                "Recent narrative forms (vary the next story when its premise allows): "
                + ", ".join(summary["recent_narrative_forms"])
            )
        if summary["successful_openings"]:
            lines.append(
                "Successful opening patterns from previous books: "
                + "; ".join(item["pattern"] for item in summary["successful_openings"])
            )
        if summary["successful_endings"]:
            lines.append(
                "Successful ending patterns from previous books: "
                + "; ".join(item["pattern"] for item in summary["successful_endings"])
            )
        if summary["page_turn_patterns"]:
            lines.append(
                "Page-turn patterns that worked: "
                + ", ".join(item["pattern"] for item in summary["page_turn_patterns"])
            )
        if summary["average_craft"] is not None:
            lines.append(
                f"Previous average craft score: {summary['average_craft']}/100; "
                "raise the bar, do not repeat the weak pages."
            )
        if summary["average_editorial"] is not None:
            lines.append(
                f"Previous average editorial score: {summary['average_editorial']}/100; "
                "keep the prose at least this strong."
            )
        if summary["average_visual"] is not None:
            lines.append(
                f"Previous average visual pass rate: {summary['average_visual']}/100; "
                "the illustration brief must support a higher pass rate."
            )
        return lines

    def record(self, entry: Dict[str, Any]) -> Dict[str, Any]:
        payload = self.load()
        entries = list(payload.get("entries") or [])
        row = dict(entry)
        row.setdefault("recorded_at", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        entries.append(row)
        payload["entries"] = entries[-MAX_ENTRIES:]
        payload["schema"] = "taleforge.production_lessons.v1"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return payload

    def upload(self) -> bool:
        if not (self.repo_id and os.getenv("HF_TOKEN") and self.path.exists()):
            return False
        try:
            from huggingface_hub import HfApi

            HfApi(token=os.getenv("HF_TOKEN")).upload_file(
                path_or_fileobj=str(self.path),
                path_in_repo=self.filename,
                repo_id=self.repo_id,
                repo_type="dataset",
            )
            return True
        except Exception:
            return False

    @staticmethod
    def entry_from_reports(
        book: Dict[str, Any],
        release_report: Optional[Dict[str, Any]] = None,
        job_report: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        release_report = release_report or {}
        job_report = job_report or {}
        quality = book.get("quality") or {}
        craft = book.get("craft") or quality.get("craft") or {}
        review = book.get("review") or {}
        gate = release_report.get("quality_gate") or {}
        visual = release_report.get("visual_review") or {}
        scene_alignment = release_report.get("scene_alignment") or {}
        warning_counts: Counter = Counter()
        error_counts: Counter = Counter()
        warned_pages: set[int] = set()

        def add_warning(item: Any) -> None:
            if isinstance(item, dict) and item.get("code"):
                code = _normalise_code(item.get("code"))
                if code:
                    warning_counts[code] += 1
                    page = item.get("page")
                    if isinstance(page, int) and page > 0:
                        warned_pages.add(page)

        def add_error(item: Any) -> None:
            if isinstance(item, dict) and item.get("code"):
                code = _normalise_code(item.get("code"))
                if code:
                    error_counts[code] += 1
            elif isinstance(item, str) and item.strip():
                error_counts[_normalise_code(item)] += 1

        for item in quality.get("warnings") or []:
            add_warning(item)
        for item in quality.get("findings") or []:
            if isinstance(item, dict) and item.get("severity") == "error":
                add_error(item)
            else:
                add_warning(item)
        for item in quality.get("errors") or []:
            add_error(item)
        for item in craft.get("warnings") or []:
            add_warning(item)
        for item in review.get("warnings") or []:
            add_warning(item)
        for item in review.get("findings") or []:
            if isinstance(item, dict) and item.get("severity") == "error":
                add_error(item)
            else:
                add_warning(item)
        for item in scene_alignment.get("warnings") or []:
            add_warning(item)

        visual_failures: List[Dict[str, Any]] = []
        visual_counts: Counter = Counter()
        for item in visual.get("failures") or []:
            if not isinstance(item, dict):
                continue
            defects = [str(value) for value in (item.get("defects") or []) if value]
            codes = _visual_codes(defects)
            for code in codes:
                visual_counts[code] += 1
            visual_failures.append({
                "page": item.get("page"),
                "severity": item.get("severity"),
                "identity_match": item.get("identity_match"),
                "scene_match": item.get("scene_match"),
                "defects": defects,
                "codes": codes,
            })

        art_failures: List[Dict[str, Any]] = []
        for item in gate.get("details") or []:
            if not isinstance(item, dict) or item.get("passed") is not False:
                continue
            notes = item.get("notes") or []
            codes = _visual_codes([str(note) for note in notes])
            similarity = item.get("reference_similarity")
            if isinstance(similarity, (int, float)) and similarity < 0.65:
                codes.append("reference_drift")
            for code in dict.fromkeys(codes):
                visual_counts[code] += 1
            art_failures.append({
                "file": Path(str(item.get("file", ""))).name,
                "reference_similarity": similarity,
                "notes": notes,
                "codes": list(dict.fromkeys(codes)),
            })

        reviewed = visual.get("reviewed")
        failures = visual.get("failures") or []
        visual_score = visual.get("score")
        if not isinstance(visual_score, (int, float)) and isinstance(reviewed, int) and reviewed > 0:
            visual_score = round(100.0 * max(0, reviewed - len(failures)) / reviewed, 1)

        pages = [page for page in (book.get("pages") or []) if isinstance(page, dict)]
        successful = [
            page for page in pages
            if str(page.get("text", "")).strip()
            and int(page.get("page", 0) or 0) not in warned_pages
        ]
        if not successful:
            successful = [page for page in pages if str(page.get("text", "")).strip()]
        opening_patterns = list(dict.fromkeys(
            _opening_pattern(str(page.get("text", "")))
            for page in successful
            if _opening_pattern(str(page.get("text", "")))
        ))[:12]
        ending_patterns = list(dict.fromkeys(
            _ending_pattern(str(page.get("text", "")))
            for page in successful
            if _ending_pattern(str(page.get("text", "")))
        ))[:12]
        page_turn_patterns = list(dict.fromkeys(
            _page_turn_pattern(str(page.get("text", "")))
            for page in successful
        ))

        return {
            "title": book.get("title") or release_report.get("title"),
            "narrative_form": (
                (book.get("brief") or {}).get("narrative_form")
                or (book.get("idea") or {}).get("narrative_form")
            ),
            "market_gap": (
                (book.get("idea") or {}).get("selected_gap", {}).get("trope")
                if isinstance((book.get("idea") or {}).get("selected_gap"), dict)
                else None
            ),
            "warning_codes": sorted(warning_counts),
            "warning_counts": dict(warning_counts),
            "error_codes": sorted(error_counts),
            "error_counts": dict(error_counts),
            "visual_failure_codes": sorted(visual_counts),
            "visual_failure_counts": dict(visual_counts),
            "visual_failures": visual_failures,
            "art_failures": art_failures,
            "opening_patterns": opening_patterns,
            "ending_patterns": ending_patterns,
            "page_turn_patterns": page_turn_patterns,
            "craft_score": craft.get("score"),
            "editorial_score": review.get("score"),
            "visual_score": visual_score,
            "gate_passed": bool(gate.get("passed")),
            "publication_ready": bool(release_report.get("publication_ready")),
            "timings": job_report.get("timings") or release_report.get("timings") or {},
            "seconds": job_report.get("seconds") or release_report.get("seconds"),
            "status": release_report.get("status") or job_report.get("status"),
        }
