"""Stage 3 — compile scene prompts and optionally render a consistent art set.

    python scripts/generate_scenes.py --book output/book.json --engine sdxl
    python scripts/generate_scenes.py --book output/book.json --generate
    python scripts/generate_scenes.py --book output/book.json --generate --covers

The real run generates the character/style reference sheet first, then the 24
story scenes and the front/back covers. Every scene is measured by QualityService
and regenerated (max 3 retries) when it fails DPI, aspect, contrast, sharpness,
reference-similarity or duplicate checks. Without IMAGE_PROVIDER, prompts are
still written; strict production refuses a silent placeholder run.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app  # noqa: E402
from app.services.art_pipeline_service import ArtPipelineService  # noqa: E402
from app.services.book_structure_service import (  # noqa: E402
    TRADE_STORY_PAGES,
    BookStructureService,
)
from app.services.image_engine_service import (  # noqa: E402
    ImageEngineService,
    ModelPolicyError,
    QualityGateError,
)


def _attach_structure(book: dict, max_spreads: int = 2, reading_direction: str = "") -> None:
    """Give the art pipeline the same physical spread plan as the renderer."""
    pages = list(book.get("pages", []))
    if len(pages) != TRADE_STORY_PAGES:
        return
    publisher = book.get("brief", {}).get("publisher_contract") or {}
    structure = BookStructureService().build(
        title=book.get("title", "Storybook"),
        story=[str(page.get("text", "")) for page in pages],
        language=book.get("language", "en"),
        subtitle=book.get("brief", {}).get("logline", "")[:120],
        beats=[str(page.get("beat", "")) for page in pages],
        scenes=[str(page.get("scene", "")) for page in pages],
        reading_direction=reading_direction or book.get("reading_direction", "ltr"),
        max_spreads=max_spreads,
        silent_spread=int(publisher.get("silent_spread", 0) or 0),
        text_positions=publisher.get("text_positions") or None,
    )
    for source, planned in zip(pages, BookStructureService.story_only(structure)):
        source["spread"] = planned.spread
        source["spread_text"] = planned.spread_text
        source["reading_direction"] = planned.reading_direction
        source["physical_page"] = planned.page
        source["source_pages"] = planned.source_pages
    book["structure"] = structure.to_dict()


def main() -> int:
    parser = argparse.ArgumentParser(description="Compile scene prompts / render scenes")
    parser.add_argument("--book", default="output/book.json")
    parser.add_argument("--engine", default="sdxl", choices=["sdxl", "flux", "midjourney", "dalle3", "generic"])
    parser.add_argument("--trim", default="US_6_X_9")
    parser.add_argument("--max-spreads", type=int, default=2)
    parser.add_argument("--reading-direction", default="", choices=["", "ltr", "rtl"])
    parser.add_argument("--generate", action="store_true")
    parser.add_argument("--covers", action="store_true", help="also render front/back cover art")
    parser.add_argument("--reference-sheet", default=None, help="reuse an existing character/style sheet")
    parser.add_argument("--reference-manifest", default=None,
                        help="approved character reference_manifest.json (uses its clean sheet)")
    parser.add_argument(
        "--allow-pending-reference-for-probe",
        action="store_true",
        help="allow only a quality-passing pending-human-review pack for selected probe pages; never approves it",
    )
    parser.add_argument("--seed", type=int, default=1000, help="base seed for scenes (reference uses seed-1)")
    parser.add_argument("--identity-method", default="auto",
                        choices=["auto", "pulid", "ipadapter_faceid", "controlnet", "prompt_only"])
    parser.add_argument("--max-retries", type=int, default=3)
    parser.add_argument("--allow-placeholder", action="store_true",
                        help="allow a non-production run without an image provider")
    parser.add_argument("--demo", action="store_true", help="explicit demo exception")
    parser.add_argument("--out", default="output/scene_prompts.json")
    parser.add_argument("--art-dir", default="output/scenes")
    parser.add_argument("--checkpoint", default=None,
                        help="ComfyUI SDXL checkpoint (ckpt_name) to inject into the workflow")
    parser.add_argument("--allow-photoreal-checkpoint", action="store_true",
                        help="explicitly allow a photoreal SDXL checkpoint (off by default)")
    parser.add_argument("--style-lora", default=None, help="storybook style LoRA path/name")
    parser.add_argument("--style-lora-strength", type=float, default=None,
                        help="style LoRA strength (default: metadata or 0.8)")
    parser.add_argument("--turbo-lora", default=None,
                        help="optional SDXL-Lightning LoRA (for example ByteDance/SDXL-Lightning)")
    parser.add_argument("--turbo-steps", type=int, default=8,
                        help="sampling steps when --turbo-lora is set (default: 8)")
    parser.add_argument("--turbo-cfg", type=float, default=1.0,
                        help="CFG when --turbo-lora is set (default: 1.0)")
    parser.add_argument("--character-lora", default=None,
                        help="hero character LoRA path/name; auto-detected from LORA_DIR when omitted")
    parser.add_argument("--only-page", action="append", type=int, default=[],
                        help="regenerate only this story page (repeatable; covers are skipped)")
    parser.add_argument("--character-lora-strength", type=float, default=None,
                        help="character LoRA strength (default: metadata or 0.8)")
    parser.add_argument("--lora-dir", default=None, help="folder containing LoRA .safetensors files")
    parser.add_argument("--repair-plan", default=None,
                        help="JSON from a visual review: directed per-page shot/prompt repairs")
    args = parser.parse_args()

    create_app()
    book = json.loads(Path(args.book).read_text(encoding="utf-8"))
    _attach_structure(book, args.max_spreads, args.reading_direction)

    reference_manifest = None
    if args.reference_manifest:
        manifest_path = Path(args.reference_manifest)
        reference_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        sheet = (reference_manifest.get("sheet") or {}).get("path")
        if not sheet:
            print("reference manifest has no sheet path")
            return 2
        if not reference_manifest.get("approved"):
            approval = reference_manifest.get("approval") or {}
            checks = approval.get("checks") or {}
            quality_ready = (
                approval.get("status") == "pending_human_review"
                and bool(checks)
                and all(value is True for value in checks.values())
            )
            bounded_probe = (
                args.allow_pending_reference_for_probe
                and bool(args.only_page)
                and not args.covers
            )
            if not (quality_ready and bounded_probe):
                print(
                    "reference manifest is not approved; pending human review is allowed "
                    "only for selected probe pages and never for covers or publication"
                    if args.allow_pending_reference_for_probe
                    else "reference manifest is not approved"
                )
                return 2
        args.reference_sheet = sheet
    elif args.allow_pending_reference_for_probe:
        print("--allow-pending-reference-for-probe requires --reference-manifest")
        return 2

    if args.allow_pending_reference_for_probe and (not args.only_page or args.covers):
        print(
            "--allow-pending-reference-for-probe requires --only-page and cannot render covers"
        )
        return 2

    repair_plan = None
    if args.repair_plan:
        from app.services.scene_quality_service import SceneQualityService

        repair_plan = SceneQualityService.load(args.repair_plan)
    engine = ImageEngineService()
    if args.turbo_lora:
        engine.turbo_lora = args.turbo_lora
        engine.turbo_steps = max(1, int(args.turbo_steps))
        engine.turbo_cfg = float(args.turbo_cfg)
    if args.checkpoint:
        engine.checkpoint = args.checkpoint
        engine.model = args.checkpoint
    engine.allow_photoreal = bool(args.allow_photoreal_checkpoint or engine.allow_photoreal)
    characters = book.get("characters") or book.get("idea", {}).get("characters") or []
    hero_name = str(characters[0].get("name", "")) if characters else ""
    hero_id = str(characters[0].get("id", "")) if characters else ""
    lora_config = engine.configure_loras(
        style_lora=args.style_lora,
        style_lora_strength=args.style_lora_strength,
        character_lora=args.character_lora,
        character_lora_strength=args.character_lora_strength,
        character_name=hero_name or hero_id,
        lora_dir=args.lora_dir,
    )
    if not engine.character_lora and hero_id and hero_id != hero_name:
        lora_config = engine.configure_loras(
            character_lora_strength=args.character_lora_strength,
            character_name=hero_id,
            lora_dir=args.lora_dir,
        )
    try:
        policy = engine.policy_decision()
    except ModelPolicyError as exc:
        print(f"SDXL policy refused: {exc}")
        return 2
    pipeline = ArtPipelineService(engine=engine)
    allow_placeholder = args.allow_placeholder or args.demo
    compiled: dict = {}

    if args.generate:
        try:
            result = pipeline.generate_book_art(
                book,
                args.art_dir,
                engine_name=args.engine,
                trim_size=args.trim,
                seed_base=args.seed,
                reference_sheet_path=args.reference_sheet,
                generate_covers=args.covers,
                max_retries=args.max_retries,
                allow_placeholder=allow_placeholder,
                identity_method=args.identity_method,
                only_pages=args.only_page or None,
                reference_manifest_path=args.reference_manifest,
                repair_plan=repair_plan,
            )
        except (RuntimeError, QualityGateError) as exc:
            print(f"art refused: {exc}")
            return 2
        items = result["items"]
        reference = result.get("reference_sheet")
        covers = result.get("covers")
        scene_alignment = result.get("scene_alignment") or {}
    else:
        compiled = pipeline.compile_scene_prompts(
            book,
            engine_name=args.engine,
            trim_size=args.trim,
            reference_sheet_path=args.reference_sheet,
            seed_base=args.seed,
            identity_method=args.identity_method,
            reference_manifest=reference_manifest,
            output_dir=args.art_dir,
            repair_plan=repair_plan,
        )
        items = compiled["items"]
        reference = {"path": args.reference_sheet} if args.reference_sheet else None
        covers = None
        result = {
            "generated": False,
            "provider": pipeline.engine.status(),
            "characters": compiled["characters"],
            "color_script": compiled.get("color_script"),
        }
        scene_alignment = compiled.get("scene_alignment") or {}

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    color_script = result.get("color_script") or {}
    if color_script:
        (out.parent / "color_script.json").write_text(
            json.dumps(color_script, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    out.write_text(
        json.dumps(
            {
                "engine": args.engine,
                "color_script": color_script,
                "page_px": (
                    items[0]["spec"]["width_px"] if items else None,
                    items[0]["spec"]["height_px"] if items else None,
                ),
                "characters": result.get("characters", []),
                "reference_sheet": reference,
                "reference_manifest": result.get("reference_manifest") or reference_manifest,
                "covers": covers,
                "scene_alignment": scene_alignment,
                "visual_style_bible": result.get("visual_style_bible") or compiled.get("visual_style_bible") or {},
                "shot_plan": result.get("shot_plan") or compiled.get("shot_plan") or {},
                "character_consistency": result.get("character_consistency") or compiled.get("character_consistency") or {},
                "repair_plan": repair_plan or {},
                "items": items,
                "provider": result.get("provider", pipeline.engine.status()),
                "policy": policy.to_dict(),
                "loras": lora_config,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    art_dir = Path(args.art_dir)
    art_dir.mkdir(parents=True, exist_ok=True)
    artifacts = {
        "visual_story_plan.json": result.get("shot_plan") or compiled.get("shot_plan") or {},
        "scene_alignment.json": scene_alignment,
        "visual_style_bible.json": result.get("visual_style_bible") or compiled.get("visual_style_bible") or {},
        "character_consistency.json": result.get("character_consistency") or compiled.get("character_consistency") or {},
    }
    for name, payload in artifacts.items():
        if payload:
            (art_dir / name).write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )

    print(f"characters     : {len(result.get('characters', []))}")
    print(f"pages compiled : {len(items)}")
    if result.get("failed_pages"):
        print(f"failed pages   : {result['failed_pages']}")
    if result.get("failed_covers"):
        print(f"failed covers  : {result['failed_covers']}")
    print(f"engine         : {args.engine}")
    print(f"provider ready : {pipeline.engine.available} ({pipeline.engine.provider or 'none'})")
    print(f"policy         : {policy.category} ({'allowed' if policy.allowed else 'warn-only'})")
    print(f"loras          : style={lora_config.get('style_lora') or 'none'} "
          f"character={lora_config.get('character_lora') or 'none'}")
    print(f"triggers       : {', '.join(lora_config.get('trigger_words') or []) or 'none'}")
    if reference:
        print(f"reference sheet: {reference.get('path')}")
    if covers:
        print("cover art      : front + back")
    print(f"saved          : {out}")
    if not pipeline.engine.available:
        print("note           : prompts saved; set IMAGE_PROVIDER to render the reference sheet and scenes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
