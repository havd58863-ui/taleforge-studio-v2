"""Prepare all text and derived editions while the writer model is loaded.

Runs before SDXL so Ollama can be stopped and its VRAM returned to the GPU.
The English artwork is planned deterministically here and reused byte-for-byte
by every edition; no image generation happens in this stage.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.services.book_structure_service import BookStructureService  # noqa: E402
from app.services.edition_service import EDITION_SPECS, EditionService  # noqa: E402
from app.services.llm_client import get_llm  # noqa: E402
from app.services.proofreading_service import ProofreadingService  # noqa: E402
from app.services.scene_plan_service import scene_image_plan  # noqa: E402


def _structure_from_book(book: Dict[str, Any], reading_direction: str, max_spreads: int):
    brief = book.get("brief", {})
    publisher = brief.get("publisher_contract") or {}
    return BookStructureService().build(
        title=book.get("title", "Storybook"),
        story=[page["text"] for page in book["pages"]],
        language=book.get("language", "en"),
        subtitle=brief.get("logline", "")[:120] or "A story about courage",
        author=book.get("author", "TaleForge Studio"),
        beats=[str(page.get("beat", "")) for page in book["pages"]],
        scenes=[str(page.get("scene", page.get("text", ""))) for page in book["pages"]],
        reading_direction=reading_direction,
        max_spreads=max_spreads,
        silent_spread=int(publisher.get("silent_spread", 0) or 0),
        text_positions=publisher.get("text_positions") or None,
    )


def _write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare text, proofreading, and editions")
    parser.add_argument("--manuscript", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--art-dir", required=True)
    parser.add_argument("--max-spreads", type=int, default=13)
    parser.add_argument("--reading-direction", default="ltr", choices=["ltr", "rtl"])
    parser.add_argument("--editions", default=",".join(EDITION_SPECS))
    args = parser.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    book_path = Path(args.manuscript)
    art_dir = Path(args.art_dir)
    timings: Dict[str, float] = {}
    started = time.perf_counter()
    report: Dict[str, Any] = {
        "status": "FAIL",
        "language": "",
        "proofreading": {},
        "editions": {},
        "art_plan": {},
        "timings": timings,
    }

    try:
        book = json.loads(book_path.read_text(encoding="utf-8"))
        language = str(book.get("language", "en") or "en").lower()
        report["language"] = language

        proof_started = time.perf_counter()
        proofreader = ProofreadingService(strict=True)
        repaired, proofreading = proofreader.proofread_and_repair(
            book.get("pages", []), language=language, llm=get_llm(), rounds=2
        )
        timings["proofreading_s"] = round(time.perf_counter() - proof_started, 2)
        report["proofreading"] = proofreading
        _write_json(out / "proofreading.json", proofreading)
        print(
            f"proofreading : {'PASS' if proofreading.get('passed') else 'FAIL'}"
            f" | {proofreading.get('critical', 0)} critical,"
            f" {proofreading.get('errors', 0)} total"
        )
        if not proofreading.get("passed"):
            raise RuntimeError("offline proofreading did not pass")
        if repaired != book.get("pages", []):
            book["pages"] = repaired
            book_path.write_text(
                json.dumps(book, ensure_ascii=False, indent=2), encoding="utf-8"
            )

        structure_started = time.perf_counter()
        structure = _structure_from_book(book, args.reading_direction, args.max_spreads)
        timings["structure_s"] = round(time.perf_counter() - structure_started, 2)
        plan = scene_image_plan(structure, art_dir)
        story_pages = BookStructureService.story_only(structure)
        for source, planned in zip(book.get("pages", []), story_pages):
            index = planned.page - 1
            source["image"] = plan[index] if 0 <= index < len(plan) else None
        book_path.write_text(json.dumps(book, ensure_ascii=False, indent=2), encoding="utf-8")
        report["art_plan"] = {
            "story_pages": len(story_pages),
            "planned_images": sum(1 for item in plan if item),
        }

        editions_started = time.perf_counter()
        selected = [item.strip() for item in args.editions.split(",") if item.strip()]
        service = EditionService(
            llm=get_llm(), proofreader=ProofreadingService(strict=True)
        )
        editions = service.build(book, editions=selected)
        service.write(editions, str(out / "editions"))
        _write_json(out / "editions_report.json", editions)
        timings["editions_s"] = round(time.perf_counter() - editions_started, 2)
        report["editions"] = editions
        print(
            f"editions     : {'PASS' if editions.get('passed') else 'FAIL'}"
            f" | {len(editions.get('editions', []))} built"
            f" | image generation calls: {editions.get('image_generation_calls', 0)}"
        )
        if not editions.get("passed"):
            raise RuntimeError("one or more derived editions failed proofreading or fidelity")

        report["status"] = "PASS"
        return 0
    except Exception as exc:  # noqa: BLE001 - always leave a machine-readable report
        report["error"] = f"{type(exc).__name__}: {exc}"
        print(f"text preparation failed: {report['error']}")
        return 1
    finally:
        timings["total_s"] = round(time.perf_counter() - started, 2)
        _write_json(out / "text_report.json", report)


if __name__ == "__main__":
    raise SystemExit(main())
