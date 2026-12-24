"""Prepare or run a Kohya SDXL hero-character LoRA.

    python scripts/train_character_lora.py --images secure_data/characters/luna \
      --character Luna --prepare-only
    python scripts/train_character_lora.py --images secure_data/characters/luna \
      --character Luna --execute

Without sd-scripts, the prepare-only path writes the 1024px dataset, caption
files, TOML config and exact ``sdxl_train_network.py`` command.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.lora_trainer_service import (  # noqa: E402
    DEFAULT_CAPTION_TEMPLATE,
    DEFAULT_PRETRAINED,
    DEFAULT_REPEATS,
    DEFAULT_TARGET_STEPS,
    STYLE_CAPTION_TEMPLATE,
    LoraTrainerService,
    _slug,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare/train a hero character SDXL LoRA")
    parser.add_argument("--images", required=True, help="folder with 10-20 clean hero images")
    parser.add_argument("--out", default="output/lora_training", help="dataset/config output folder")
    parser.add_argument("--character", default="Hero", help="hero name used for captions/metadata")
    parser.add_argument("--trigger", default=None, help="unique trigger token (default: <hero>_hero)")
    parser.add_argument("--style", action="store_true", help="train a drawing/color style LoRA instead of a character")
    parser.add_argument("--min-images", type=int, default=10)
    parser.add_argument("--max-images", type=int, default=20)
    parser.add_argument("--repeats", type=int, default=DEFAULT_REPEATS)
    parser.add_argument("--epochs", type=int, default=None, help="default: plan toward ~1500 steps")
    parser.add_argument("--batch-size", type=int, default=1, choices=[1, 2])
    parser.add_argument("--network-dim", type=int, default=32, help="LoRA rank 16-64")
    parser.add_argument("--learning-rate", type=float, default=1e-4)
    parser.add_argument("--pretrained-model", default=DEFAULT_PRETRAINED)
    parser.add_argument("--target-steps", type=int, default=DEFAULT_TARGET_STEPS)
    parser.add_argument("--lora-dir", default=None, help="final LoRA folder (default: LORA_DIR)")
    parser.add_argument("--kohya-script", default=None, help="path/name of sdxl_train_network.py")
    parser.add_argument("--prepare-only", action="store_true", help="write package, do not train")
    parser.add_argument("--dry-run", action="store_true", help="same as --prepare-only")
    parser.add_argument("--execute", action="store_true", help="run training when sd-scripts exists")
    args = parser.parse_args()

    if args.execute and (args.prepare_only or args.dry_run):
        parser.error("--execute cannot be combined with --prepare-only/--dry-run")

    style = bool(args.style)
    if style and args.character == "Hero":
        args.character = "TaleForge Style"
    trigger = args.trigger or (
        "taleforge_style_v1" if style else f"{_slug(args.character)}_hero"
    )
    service = LoraTrainerService()
    package = service.train_character_lora(
        images_dir=args.images,
        output_dir=args.out,
        trigger_token=trigger,
        character_name=args.character,
        lora_dir=args.lora_dir,
        execute=args.execute,
        kohya_script=args.kohya_script,
        repeats=args.repeats,
        epochs=args.epochs,
        batch_size=args.batch_size,
        network_dim=args.network_dim,
        learning_rate=args.learning_rate,
        pretrained_model=args.pretrained_model,
        target_steps=args.target_steps,
        lora_kind="style" if style else "character",
        caption_template=STYLE_CAPTION_TEMPLATE if style else DEFAULT_CAPTION_TEMPLATE,
        min_images=args.min_images,
        max_images=args.max_images,
    )

    print(f"dataset       : {package['dataset']['concept_dir']}")
    print(f"accepted      : {package['dataset']['accepted']} "
          f"(duplicates {package['dataset']['duplicates']}, rejected {len(package['dataset']['rejected'])})")
    print(f"resolution    : {package['dataset']['resolution']} x {package['dataset']['resolution']}")
    print(f"steps         : {package['total_steps']} "
          f"({package['dataset']['accepted']} images x {package['dataset']['repeats']} repeats "
          f"x {package['epochs']} epochs / batch {package['batch_size']})")
    print(f"config        : {package['config_path']}")
    print(f"command       : {package['command']}")
    print(f"executed      : {package['executed']}")
    if package.get("reason"):
        print(f"note          : {package['reason']}")
    if package.get("lora_path"):
        print(f"lora          : {package['lora_path']}")
        print(f"metadata      : {package['metadata_path']}")
    print("package       :")
    print(json.dumps(package, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
