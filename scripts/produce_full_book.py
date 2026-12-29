"""One-command commercial production from a single idea.

    python scripts/produce_full_book.py --idea-json idea.json
    python scripts/produce_full_book.py --demo --no-llm --no-prepress
    python scripts/produce_full_book.py --demo --art-dir output/art

The command runs the full chain: manuscript -> editorial gate -> art/reference
sheet/covers -> 32-page structure -> CMYK/PDF-X interior -> wrap cover ->
RGB screen PDF -> EPUB 3 Fixed-Layout -> preflight + EPUB validation report.

Without ``--art-dir`` and without ``--no-art`` the command uses the configured
image provider through ``scripts/generate_scenes.py``. ``--demo`` is the explicit
non-production exception and paints deterministic placeholder art.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.services.book_structure_service import (  # noqa: E402
    BACK_MATTER_PAGES,
    FRONT_MATTER_PAGES,
    TRADE_STORY_PAGES,
    BookStructure,
    BookStructureService,
)
from app.services.ebook_service import EbookService  # noqa: E402
from app.services.page_layout_service import KDP_BLEED_MM, PageLayoutService  # noqa: E402
from app.services.placeholder_art_service import PlaceholderArtService  # noqa: E402
from app.services.proofreading_service import (  # noqa: E402
    ProofreadingService, ProofreadingUnavailable,
)
from app.services.publication_gate_service import PublicationGateService  # noqa: E402
from app.services.visual_style_bible_service import VisualStyleBibleService  # noqa: E402


def _run(command: List[str], label: str, env: Optional[Dict[str, str]] = None) -> int:
    print(f"\n[{label}] {' '.join(command)}")
    result = subprocess.run(command, cwd=str(ROOT), env=env, check=False)
    if result.returncode != 0:
        print(f"[{label}] exited with {result.returncode}")
    return result.returncode


def _proofread_manuscript(book_path: Path, out: Path) -> Tuple[int, Dict[str, Any]]:
    """Proofread each declared edition; unsupported or incomplete editions fail closed."""
    from app.services.llm_client import get_llm

    book = json.loads(book_path.read_text(encoding="utf-8"))
    language = str(book.get("language", "en") or "en").lower()
    secondary_language = str(book.get("language_secondary", "") or "").strip().lower()
    service = ProofreadingService(strict=True)
    try:
        service.language_code(language)
        if secondary_language:
            service.language_code(secondary_language)
        llm = get_llm()
        original_pages = book.get("pages", [])
        primary_pages, primary_report = service.proofread_and_repair(
            original_pages, language=language, llm=llm, rounds=2
        )
        book["pages"] = primary_pages
        report: Dict[str, Any] = {
            "primary": primary_report,
            "passed": bool(primary_report.get("passed")),
            "available": bool(primary_report.get("available", True)),
        }

        if secondary_language:
            secondary_pages = [
                {**page, "text": str(page.get("text_secondary", "") or "")}
                for page in book["pages"]
            ]
            if not secondary_pages or not all(page["text"].strip() for page in secondary_pages):
                raise ValueError("the declared secondary edition contains one or more empty pages")
            repaired_secondary, secondary_report = service.proofread_and_repair(
                secondary_pages, language=secondary_language, llm=llm, rounds=2
            )
            for page, repaired in zip(book["pages"], repaired_secondary):
                page["text_secondary"] = repaired["text"]
            report["secondary"] = secondary_report
            report["passed"] = bool(report["passed"] and secondary_report.get("passed"))
            report["available"] = bool(report["available"] and secondary_report.get("available", True))

        if not report["passed"] or not report["available"]:
            raise ValueError("offline proofreading did not pass for every declared edition")
        if book["pages"] != original_pages:
            book_path.write_text(json.dumps(book, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001 - missing checker/repair failure is a hard production failure
        report = {
            "passed": False,
            "available": not isinstance(exc, ProofreadingUnavailable),
            "language": language,
            "language_secondary": secondary_language,
            "error": f"{type(exc).__name__}: {exc}",
        }
        (out / "proofreading.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"proofreading : FAIL ({report['error']})")
        return 1, report

    (out / "proofreading.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    status = "PASS" if report.get("passed") else "FAIL"
    primary_errors = int((report.get("primary") or {}).get("errors", 0))
    secondary_errors = int((report.get("secondary") or {}).get("errors", 0))
    report["errors"] = primary_errors + secondary_errors
    report["critical"] = (
        int((report.get("primary") or {}).get("critical", 0))
        + int((report.get("secondary") or {}).get("critical", 0))
    )
    (out / "proofreading.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"proofreading : {status} | primary {primary_errors}, secondary {secondary_errors} total issues")
    return (0 if report.get("passed") and report.get("available") else 1), report


def _art_stage_timings(folder: Path) -> Dict[str, float]:
    prompts_path = folder / "scene_prompts.json"
    if not prompts_path.exists():
        return {"scenes_s": 0.0, "upscale_s": 0.0}
    try:
        payload = json.loads(prompts_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"scenes_s": 0.0, "upscale_s": 0.0}
    scenes_s = 0.0
    upscale_s = 0.0
    for item in payload.get("items") or []:
        image = item.get("image") or {}
        if not isinstance(image, dict):
            continue
        scenes_s += float(image.get("elapsed_s") or 0)
        meta = image.get("meta") or {}
        upscale_s += float(meta.get("super_resolution_seconds") or 0)
    return {"scenes_s": round(scenes_s, 2), "upscale_s": round(upscale_s, 2)}


def _slug(text: str) -> str:
    keep = [char.lower() if char.isalnum() else "_" for char in text]
    return "".join(keep).strip("_")[:60] or "book"


def _first_existing(folder: Path, names: List[str]) -> Optional[str]:
    for name in names:
        candidate = folder / name
        if candidate.exists():
            return str(candidate)
    return None


def _scene_images(structure: BookStructure, folder: Path) -> List[Optional[str]]:
    images: List[Optional[str]] = []
    for page in structure.pages:
        if page.kind != "story":
            images.append(None)
            continue
        story_index = page.page - FRONT_MATTER_PAGES
        if page.spread == "left":
            images.append(_first_existing(folder, [
                f"wide_{page.page:03d}.png", f"wide_{page.page}.png",
                f"page_{story_index:03d}.png",
            ]))
        elif page.spread == "right":
            images.append(_first_existing(folder, [
                f"wide_{page.page - 1:03d}.png", f"wide_{page.page - 1}.png",
            ]))
        else:
            images.append(_first_existing(folder, [
                f"page_{story_index:03d}.png", f"p{story_index:02d}.png",
                f"p{page.page:02d}.png",
            ]))
    return images


def _cover_art(folder: Path, side: str) -> Optional[str]:
    if side == "wrap":
        return _first_existing(folder, ["cover_wrap.png", "cover-wrap.png"])
    return _first_existing(folder, [
        f"cover_{side}.png", f"cover-{side}.png", f"{side}_cover.png",
    ])


def _art_manifest(
    folder: Path,
    reference: Optional[str],
    covers: Dict[str, Optional[str]],
    images: List[Optional[str]],
    provider: Optional[Dict[str, Any]] = None,
    placeholder: bool = False,
    reference_manifest: Optional[str] = None,
    scene_alignment: Optional[Dict[str, Any]] = None,
    story_page_mask: Optional[List[bool]] = None,
) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    style_path = folder / "visual_style_bible.json"
    plan_path = folder / "visual_story_plan.json"
    consistency_path = folder / "character_consistency.json"
    style_payload = {}
    if style_path.exists():
        try:
            style_payload = json.loads(style_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            style_payload = {}
    plan_payload = {}
    if plan_path.exists():
        try:
            plan_payload = json.loads(plan_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            plan_payload = {}
    shot_plan = {
        "path": str(plan_path) if plan_path.exists() else "",
        "passed": bool(plan_payload.get("passed")),
        "distribution": plan_payload.get("distribution") or {},
        "close_up_budget": plan_payload.get("close_up_budget"),
        "portrait_risks": [
            item.get("page") for item in plan_payload.get("pages") or []
            if item.get("shot_type") in ("wide", "medium_full", "medium")
            and (
                not item.get("environment_visible")
                or item.get("subject_area_ratio", 0)
                > {"wide": 0.24, "medium_full": 0.44, "medium": 0.55}.get(
                    item.get("shot_type"), 0.24
                )
            )
        ],
    }
    required_story_pages = (
        list(story_page_mask)
        if story_page_mask is not None
        else [True] * len(images)
    )
    if len(required_story_pages) != len(images):
        raise ValueError("story page mask must align with the physical book page list")
    expected_story_pages = sum(1 for required in required_story_pages if required)
    generated_story_pages = sum(
        1
        for required, image_path in zip(required_story_pages, images)
        if required and image_path and Path(image_path).is_file()
    )
    story_images = [
        str(image_path) if required and image_path and Path(image_path).is_file() else None
        for required, image_path in zip(required_story_pages, images)
        if required
    ]
    missing_story_pages = expected_story_pages - generated_story_pages
    covers_complete = all(
        covers.get(side) and Path(str(covers[side])).is_file()
        for side in ("front", "back")
    )
    payload = {
        "reference_sheet": reference,
        "reference_manifest": reference_manifest,
        "covers": covers,
        "covers_complete": covers_complete,
        "images": [str(path) if path else None for path in images],
        "expected_story_pages": expected_story_pages,
        "generated_story_pages": generated_story_pages,
        "story_images": story_images,
        "scene_alignment_path": (
            str(folder / "scene_alignment.json")
            if (folder / "scene_alignment.json").is_file() else ""
        ),
        "missing": missing_story_pages,
        "provider": provider or {},
        "placeholder": bool(placeholder),
        "scene_alignment": scene_alignment or {},
        "visual_style_bible": {
            "path": str(style_path) if style_path.exists() else "",
            "fingerprint": style_payload.get("fingerprint"),
            "passed": bool(style_payload and not VisualStyleBibleService.validate(style_payload)),
        },
        "shot_plan": shot_plan,
        "character_consistency": {
            "path": str(consistency_path) if consistency_path.exists() else "",
        },
    }
    (folder / "art_manifest.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _placeholder_art(
    structure: BookStructure,
    folder: Path,
    title: str,
    trim_size: str,
    reading_direction: str,
) -> Tuple[List[Optional[str]], Optional[str], Dict[str, Optional[str]]]:
    folder.mkdir(parents=True, exist_ok=True)
    service = PlaceholderArtService(allow_in_strict=True)
    wide_layout = PageLayoutService.build_spread_canvas_layout(
        trim_size=trim_size, bleed_mm=KDP_BLEED_MM
    )
    cover_spec = PageLayoutService.build_cover_layout(
        trim_size=trim_size,
        page_count=structure.page_count,
        barcode_side="left" if reading_direction == "rtl" else "right",
    )
    cover_h = cover_spec.wrap_height_mm
    cover_front_px = (
        int(round((cover_spec.front.width_mm + cover_spec.bleed_mm) / 25.4 * 300)),
        int(round(cover_h / 25.4 * 300)),
    )
    cover_back_px = (
        int(round((cover_spec.back.width_mm + cover_spec.bleed_mm) / 25.4 * 300)),
        int(round(cover_h / 25.4 * 300)),
    )

    reference = folder / "reference_sheet.png"
    service.make_scene_art(
        "Character and style reference sheet for the picture book",
        (2048, 2048),
        str(reference),
        seed_text=f"{title}-reference",
    )
    covers: Dict[str, Optional[str]] = {}
    for side, size in (("front", cover_front_px), ("back", cover_back_px)):
        path = folder / f"cover_{side}.png"
        service.make_scene_art(
            f"{title} {side} cover illustration",
            size,
            str(path),
            seed_text=f"{title}-{side}",
        )
        covers[side] = str(path)

    images: List[Optional[str]] = []
    last_wide: Optional[str] = None
    for page in structure.pages:
        if page.kind != "story":
            images.append(None)
            continue
        if page.spread == "left":
            path = folder / f"wide_{page.page:03d}.png"
            service.make_scene_art(
                page.scene or page.text,
                wide_layout.page_px,
                str(path),
                seed_text=f"{title}-{page.page}-wide",
            )
            last_wide = str(path)
            images.append(last_wide)
        elif page.spread == "right":
            images.append(last_wide)
        else:
            story_index = page.page - FRONT_MATTER_PAGES
            left = page.page % 2 == 0 if reading_direction == "ltr" else page.page % 2 == 1
            page_layout = PageLayoutService.build_interior_layout(
                trim_size=trim_size,
                side="left" if left else "right",
                page_type="full_bleed",
                bleed_mm=KDP_BLEED_MM,
            )
            path = folder / f"page_{story_index:03d}.png"
            service.make_scene_art(
                page.scene or page.text,
                page_layout.page_px,
                str(path),
                seed_text=f"{title}-{page.page}",
            )
            images.append(str(path))
    _art_manifest(
        folder,
        str(reference),
        covers,
        images,
        provider={"provider": "placeholder", "available": False},
        placeholder=True,
        story_page_mask=[page.kind == "story" for page in structure.pages],
    )
    return images, str(reference), covers


def _provider_art(
    book_path: Path,
    folder: Path,
    trim_size: str,
    engine: str,
    reading_direction: str,
    max_spreads: int,
    reference_manifest: Optional[Path] = None,
) -> Tuple[List[Optional[str]], Optional[str], Dict[str, Optional[str]]]:
    command = [
        sys.executable, "scripts/generate_scenes.py",
        "--book", str(book_path),
        "--generate", "--covers",
        "--engine", engine,
        "--trim", trim_size,
        "--max-spreads", str(max_spreads),
        "--reading-direction", reading_direction,
        "--art-dir", str(folder),
        "--out", str(folder / "scene_prompts.json"),
    ]
    if reference_manifest is not None:
        command += ["--reference-manifest", str(reference_manifest)]
    code = _run(command, "art")
    if code != 0:
        raise RuntimeError("image generation failed; use --art-dir or --demo for a draft")
    structure = _structure_from_book(book_path, reading_direction, max_spreads)
    images = _scene_images(structure, folder)
    prompts_path = folder / "scene_prompts.json"
    prompts = json.loads(prompts_path.read_text(encoding="utf-8")) if prompts_path.exists() else {}
    reference = (prompts.get("reference_sheet") or {}).get("path")
    reference = reference or _first_existing(folder, ["reference_sheet.png", "reference-sheet.png"])
    covers = {
        "front": _cover_art(folder, "front"),
        "back": _cover_art(folder, "back"),
        "wrap": _cover_art(folder, "wrap"),
    }
    _art_manifest(
        folder,
        reference,
        covers,
        images,
        provider=prompts.get("provider") or {},
        placeholder=False,
        reference_manifest=str(reference_manifest) if reference_manifest else None,
        scene_alignment=prompts.get("scene_alignment") or {},
        story_page_mask=[page.kind == "story" for page in structure.pages],
    )
    return images, reference, covers


def _structure_from_book(
    book_path: Path, reading_direction: str, max_spreads: int = 2
) -> BookStructure:
    book = json.loads(book_path.read_text(encoding="utf-8"))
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


def _find_artifact(pack: Path, suffix: str) -> Optional[Path]:
    matches = sorted(pack.glob(f"*{suffix}"))
    return matches[0] if matches else None


def _write_release_report(out: Path, report: Dict[str, Any]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    payload = {key: value for key, value in report.items() if not key.startswith("_")}
    payload.setdefault("status", "FAIL")
    payload.setdefault("publication_ready", False)
    payload.setdefault("failures", [])
    (out / "release_report.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _fail(report: Dict[str, Any], stage: str, message: str) -> int:
    report["status"] = "FAIL"
    report["publication_ready"] = False
    report["stage"] = stage
    report["error"] = message
    report.setdefault("failures", []).append(message)
    return 1


def _run_main(report: Dict[str, Any]) -> int:
    parser = argparse.ArgumentParser(description="One-command commercial book production")
    parser.add_argument("--idea-json", help="idea JSON with title, premise, setting, characters")
    parser.add_argument("--market-dir", default=None,
                        help="real market CSV/JSON folder (default: KAGGLE_DATASET_PATH)")
    parser.add_argument("--manuscript", help="approved manuscript JSON; skips the writer")
    parser.add_argument("--demo", action="store_true",
                        help="explicit non-production run: offline writer + placeholder art")
    parser.add_argument("--no-llm", action="store_true", help="force the offline writer scaffold")
    parser.add_argument("--art-dir", help="reuse an existing art folder")
    parser.add_argument("--generate-references", action="store_true",
                        help="generate the character reference pack before scene art")
    parser.add_argument("--approve-references", action="store_true",
                        help="approve the reference pack only when every measured check passes")
    parser.add_argument("--references-dir", help="reuse an existing approved reference pack")
    parser.add_argument("--reference-retries", type=int, default=2)
    parser.add_argument("--reference-seed", type=int, default=7000)
    parser.add_argument("--no-art", action="store_true", help="skip illustrations for a fast dry run")
    parser.add_argument("--engine", default="sdxl", choices=["sdxl", "flux", "midjourney", "dalle3", "generic"])
    parser.add_argument("--trim", default="US_8_5_X_8_5")
    parser.add_argument("--reading-direction", default="ltr", choices=["ltr", "rtl"])
    parser.add_argument("--max-spreads", type=int, default=2)
    parser.add_argument("--isbn", default=os.getenv("ISBN", ""))
    parser.add_argument("--barcode-mode", default=os.getenv("BARCODE_MODE", "kdp_blank"),
                        choices=["kdp_blank", "embedded"])
    parser.add_argument("--no-prepress", action="store_true",
                        help="draft only: skip CMYK/PDF-X normalization")
    parser.add_argument("--skip-preflight", action="store_true")
    parser.add_argument("--visual-review", default=None,
                        help="visual_review.json from scripts/visual_review.py")
    parser.add_argument("--editions", default="de,es,de-en,es-en",
                        help="comma-separated derived editions; empty or --skip-editions disables")
    parser.add_argument("--skip-editions", action="store_true")
    parser.add_argument("--skip-proofreading", action="store_true",
                        help="reuse proofreading.json produced by the text stage")
    parser.add_argument("--editions-report", default="",
                        help="reuse editions_report.json produced by the text stage")
    parser.add_argument("--out", default="output/full_book")
    args = parser.parse_args()

    if args.barcode_mode == "embedded" and not args.isbn:
        parser.error("--barcode-mode embedded requires --isbn or ISBN")
    if args.demo:
        args.no_llm = True

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    report["_out"] = str(out)
    report["demo"] = bool(args.demo)
    timings: Dict[str, float] = {}
    report["timings"] = timings
    total_started = time.perf_counter()
    pack = out / "pack"
    art_dir = Path(args.art_dir) if args.art_dir else out / "art"
    book_path = out / "manuscript.json"

    env = dict(os.environ)
    if args.demo:
        env["STRICT_PRODUCTION"] = "false"
        env["APP_ENV"] = "development"

    write_started = time.perf_counter()
    if args.manuscript:
        source = Path(args.manuscript).resolve()
        if source != book_path.resolve():
            shutil.copy2(source, book_path)
        print(f"manuscript reused: {args.manuscript}")
    else:
        write_command = [
            sys.executable, "scripts/write_book.py",
            "--out", str(book_path),
        ]
        write_command += ["--max-spreads", str(args.max_spreads)]
        if args.idea_json:
            write_command += ["--idea-json", args.idea_json]
        else:
            write_command += ["--demo"]
        if args.market_dir:
            write_command += ["--market-dir", args.market_dir]
        if args.demo and "--demo" not in write_command:
            write_command += ["--demo"]
        if args.no_llm:
            write_command += ["--no-llm"]
        if _run(write_command, "manuscript", env) != 0:
            return _fail(report, "manuscript", "writer failed")
    timings["write_s"] = round(time.perf_counter() - write_started, 2)

    proofreading_report: Dict[str, Any] = {}
    if not args.demo:
        proof_started = time.perf_counter()
        if args.skip_proofreading:
            proof_path = out / "proofreading.json"
            if not proof_path.exists():
                print(f"REFUSED: proofreading report missing: {proof_path}")
                return _fail(report, "proofreading", "proofreading report missing")
            proofreading_report = json.loads(proof_path.read_text(encoding="utf-8"))
            proof_code = 0 if proofreading_report.get("passed") else 1
        else:
            proof_code, proofreading_report = _proofread_manuscript(book_path, out)
        timings["proofreading_s"] = round(time.perf_counter() - proof_started, 2)
        if proof_code != 0:
            print("REFUSED: offline proofreading did not pass.")
            return _fail(report, "proofreading", "offline proofreading did not pass")

    structure_started = time.perf_counter()
    structure = _structure_from_book(book_path, args.reading_direction, args.max_spreads)
    timings["structure_s"] = round(time.perf_counter() - structure_started, 2)
    expected_pages = TRADE_STORY_PAGES + FRONT_MATTER_PAGES + BACK_MATTER_PAGES
    if len(structure.pages) != expected_pages:
        print(f"unexpected structure: {len(structure.pages)} pages (expected {expected_pages})")
        return _fail(report, "structure", f"unexpected structure: {len(structure.pages)} pages")

    reference_manifest: Optional[Path] = None
    reference_started = time.perf_counter()
    if args.references_dir:
        candidate = Path(args.references_dir)
        reference_manifest = (
            candidate / "reference_manifest.json" if candidate.is_dir() else candidate
        )
        if not reference_manifest.exists():
            print(f"reference manifest not found: {reference_manifest}")
            return _fail(report, "references", "reference manifest not found")
    elif args.generate_references or (not args.art_dir and not args.demo and not args.no_art):
        reference_dir = out / "references"
        reference_command = [
            sys.executable, "scripts/generate_references.py",
            "--book", str(book_path),
            "--out", str(reference_dir),
            "--seed", str(args.reference_seed),
            "--max-retries", str(args.reference_retries),
        ]
        if args.approve_references:
            reference_command.append("--approve")
        if _run(reference_command, "references", env) != 0:
            return _fail(report, "references", "reference generation failed")
        reference_manifest = reference_dir / "reference_manifest.json"
    timings["references_s"] = round(time.perf_counter() - reference_started, 2)

    images: List[Optional[str]]
    reference: Optional[str] = None
    covers: Dict[str, Optional[str]] = {}
    art_started = time.perf_counter()
    if args.no_art:
        images = [None] * len(structure.pages)
        _art_manifest(
            art_dir, None, covers, images,
            story_page_mask=[page.kind == "story" for page in structure.pages],
        )
    elif args.art_dir:
        images = _scene_images(structure, art_dir)
        reference = _first_existing(art_dir, ["reference_sheet.png", "reference-sheet.png"])
        if reference_manifest is not None:
            manifest = json.loads(reference_manifest.read_text(encoding="utf-8"))
            reference = (manifest.get("sheet") or {}).get("path") or reference
        covers = {"front": _cover_art(art_dir, "front"), "back": _cover_art(art_dir, "back")}
        _art_manifest(
            art_dir,
            reference,
            covers,
            images,
            provider={"provider": "external", "available": True},
            placeholder=False,
            reference_manifest=str(reference_manifest) if reference_manifest else None,
            story_page_mask=[page.kind == "story" for page in structure.pages],
        )
    elif args.demo:
        images, reference, covers = _placeholder_art(
            structure, art_dir, structure.title, args.trim, args.reading_direction
        )
    else:
        images, reference, covers = _provider_art(
            book_path, art_dir, args.trim, args.engine, args.reading_direction,
            args.max_spreads, reference_manifest=reference_manifest,
        )
    timings["art_s"] = round(time.perf_counter() - art_started, 2)
    timings.update(_art_stage_timings(art_dir))

    editions_report: Dict[str, Any] = {}
    if args.editions_report:
        report_path = Path(args.editions_report)
        if not report_path.exists():
            print(f"REFUSED: editions report missing: {report_path}")
            return _fail(report, "editions", "editions report missing")
        editions_report = json.loads(report_path.read_text(encoding="utf-8"))
        if not editions_report.get("passed"):
            print("REFUSED: derived editions did not pass.")
            return _fail(report, "editions", "derived editions did not pass")
    if not args.demo and not args.skip_editions and args.editions.strip() and not editions_report:
        from app.services.edition_service import EditionService
        from app.services.llm_client import get_llm
        from app.services.proofreading_service import ProofreadingService

        editions_started = time.perf_counter()
        book = json.loads(book_path.read_text(encoding="utf-8"))
        story_planned = BookStructureService.story_only(structure)
        for source, planned in zip(book.get("pages", []), story_planned):
            source["image"] = images[planned.page - 1] if 0 <= planned.page - 1 < len(images) else None
        book_path.write_text(json.dumps(book, ensure_ascii=False, indent=2), encoding="utf-8")
        service = EditionService(
            llm=get_llm(), proofreader=ProofreadingService(strict=True)
        )
        selected = [item.strip() for item in args.editions.split(",") if item.strip()]
        try:
            editions_report = service.build(book, editions=selected)
            service.write(editions_report, str(out / "editions"))
        except Exception as exc:  # noqa: BLE001 - derived editions are a production gate
            print(f"editions failed: {type(exc).__name__}: {exc}")
            return _fail(report, "editions", f"editions failed: {type(exc).__name__}: {exc}")
        (out / "editions_report.json").write_text(
            json.dumps(editions_report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        timings["editions_s"] = round(time.perf_counter() - editions_started, 2)
        if not editions_report.get("passed"):
            print("REFUSED: one or more derived editions failed proofreading or fidelity.")
            return _fail(report, "editions", "one or more derived editions failed")

    produce_command = [
        sys.executable, "scripts/produce_book.py",
        "--book", str(book_path),
        "--out", str(pack),
        "--trim", args.trim,
        "--reading-direction", args.reading_direction,
        "--max-spreads", str(args.max_spreads),
        "--barcode-mode", args.barcode_mode,
    ]
    if not args.no_art:
        produce_command += ["--scenes", str(art_dir)]
    if args.barcode_mode == "embedded":
        produce_command += ["--embed-barcode", "--isbn", args.isbn]
    if args.no_prepress:
        produce_command += ["--no-prepress"]
    pack_started = time.perf_counter()
    if _run(produce_command, "production", env) != 0:
        return _fail(report, "pack", "pack production failed")
    timings["pack_s"] = round(time.perf_counter() - pack_started, 2)

    slug = _slug(structure.title)
    interior = pack / f"{slug}_interior.pdf"
    screen = pack / f"{slug}_digital.pdf"
    epub = pack / f"{slug}_digital.epub"
    cover = pack / "cover_wrap.pdf"
    missing = [str(path) for path in (interior, screen, epub, cover) if not path.exists()]
    if missing:
        print("missing artifacts: " + ", ".join(missing))
        return _fail(report, "pack", "missing artifacts: " + ", ".join(missing))

    report.update({
        "title": structure.title,
        "demo": args.demo,
        "trim_size": args.trim,
        "reading_direction": args.reading_direction,
        "page_count": structure.page_count,
        "spread_pairs": structure.spread_pairs,
        "reference_sheet": reference,
        "covers": covers,
        "art": {
            "folder": str(art_dir),
            "images": sum(1 for image in images if image),
            "missing": sum(1 for image in images if not image),
            "reference_manifest": str(reference_manifest) if reference_manifest else None,
        },
        "artifacts": {
            "manuscript": str(book_path),
            "interior_pdf": str(interior),
            "cover_pdf": str(cover),
            "screen_pdf": str(screen),
            "epub": str(epub),
            "editions_report": str(out / "editions_report.json") if editions_report else "",
        },
        "editions": editions_report,
        "scene_alignment": (
            json.loads((art_dir / "scene_alignment.json").read_text(encoding="utf-8"))
            if (art_dir / "scene_alignment.json").exists() else {}
        ),
        "preflight": {},
        "epub_validation": {},
    })

    failures: List[str] = []
    if not args.demo:
        visual_review_path = Path(args.visual_review) if args.visual_review else out / "visual_review.json"
        if not visual_review_path.exists():
            visual_review_command = [
                sys.executable, "scripts/visual_review.py",
                "--book", str(book_path),
                "--art-dir", str(art_dir),
                "--out", str(visual_review_path),
                "--scene-manifest", str(art_dir / "scene_prompts.json"),
            ]
            if _run(visual_review_command, "image-first visual review", env) != 0:
                return _fail(report, "visual_review", "image-first visual review did not pass")
        if not visual_review_path.exists():
            return _fail(report, "visual_review", "visual review report is missing")
        try:
            visual_review_data = json.loads(visual_review_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return _fail(report, "visual_review", f"visual review report is unreadable: {exc}")
        if visual_review_data.get("passed") is not True:
            return _fail(report, "visual_review", "visual review found defects; repair flagged pages first")
        args.visual_review = str(visual_review_path)

    if not args.skip_preflight:
        preflight_started = time.perf_counter()
        preflight_base = [
            sys.executable, "scripts/preflight.py",
            "--trim", args.trim,
            "--reading-direction", args.reading_direction,
            "--barcode-mode", args.barcode_mode,
        ]
        if not args.no_prepress:
            preflight_base.append("--require-pdfx")
        interior_code = _run(
            preflight_base + ["--pdf", str(interior), "--kind", "interior"],
            "preflight interior", env,
        )
        cover_code = _run(
            preflight_base + [
                "--pdf", str(cover), "--kind", "cover",
                "--page-count", str(structure.page_count),
            ],
            "preflight cover", env,
        )
        report["preflight"] = {"interior": interior_code, "cover": cover_code}
        timings["preflight_s"] = round(time.perf_counter() - preflight_started, 2)
        if interior_code != 0:
            failures.append("interior preflight")
        if cover_code != 0:
            failures.append("cover preflight")

    epub_started = time.perf_counter()
    epub_report = EbookService.validate_epub_fxl(
        str(epub),
        require_images=not args.no_art,
        require_fonts=True,
        require_cover=True,
        require_epubcheck=not args.demo,
    )
    report["epub_validation"] = epub_report
    timings["epub_s"] = round(time.perf_counter() - epub_started, 2)
    (out / "epub_validation.json").write_text(
        json.dumps(epub_report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if not epub_report.get("passed"):
        failures.append("EPUB validation")

    gate_started = time.perf_counter()
    quality_gate = PublicationGateService(
        trim_size=args.trim, page_count=structure.page_count
    ).evaluate(
        art_dir=str(art_dir),
        reference_sheet=reference,
        reference_manifest=str(reference_manifest) if reference_manifest else None,
        art_manifest=str(art_dir / "art_manifest.json"),
        demo=args.demo,
        preflight=report["preflight"],
        epub_report=epub_report,
        visual_review=args.visual_review,
        proofreading_report=proofreading_report,
        proofreading_required=not args.demo,
    )
    report["quality_gate"] = quality_gate
    timings["gate_s"] = round(time.perf_counter() - gate_started, 2)
    report["publication_ready"] = bool(quality_gate["publication_ready"])
    (out / "quality_gate.json").write_text(
        json.dumps(quality_gate, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if not args.demo and not quality_gate["passed"]:
        failures.append("publication quality gate")

    report["status"] = "PASS" if not failures else "FAIL"
    report["failures"] = failures
    timings["total_s"] = round(time.perf_counter() - total_started, 2)
    report["timings"] = timings
    _write_release_report(out, report)
    report["_finalized"] = True

    print("\n=== commercial pack ===")
    for name, path in report["artifacts"].items():
        print(f"{name:14s}: {path}")
    print(f"reference     : {reference or 'not generated'}")
    print(f"covers        : front={bool(covers.get('front'))} back={bool(covers.get('back'))}")
    print(f"preflight     : {report['preflight']}")
    print(f"EPUB FXL      : {'PASS' if epub_report.get('passed') else 'FAIL'} "
          f"({epub_report.get('spine') and len(epub_report['spine'])} spine items)")
    print(f"quality gate  : {'PASS' if quality_gate['passed'] else 'FAIL'} "
          f"| publication ready: {quality_gate['publication_ready']}")
    print(f"report        : {out / 'release_report.json'}")
    print(f"verdict       : {report['status']}")
    return 0 if not failures else 1


def main() -> int:
    report: Dict[str, Any] = {
        "status": "FAIL",
        "publication_ready": False,
        "failures": [],
        "timings": {},
    }
    try:
        return _run_main(report)
    except Exception as exc:  # noqa: BLE001 - a partial report is mandatory
        report["error"] = f"{type(exc).__name__}: {exc}"
        print(f"production crashed: {report['error']}")
        return 1
    finally:
        out = report.get("_out")
        if out and not report.get("_finalized"):
            report["status"] = "FAIL"
            report["publication_ready"] = False
            report.setdefault("failures", [])
            _write_release_report(Path(out), report)


if __name__ == "__main__":
    raise SystemExit(main())
