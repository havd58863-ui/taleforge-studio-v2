"""Prepare and train a hero-character SDXL LoRA with Kohya sd-scripts.

The trainer is deliberately split into two layers:

* ``prepare_dataset`` validates 10–20 clean images, crops them to 1024 × 1024,
  creates the Kohya repeats folder and writes one caption file per image.
* ``prepare_training_package`` adds a TOML config, a ready-to-run command and
  a step plan. ``train_character_lora(execute=True)`` invokes
  ``sdxl_train_network.py`` only when sd-scripts is installed.

The pipeline keeps working with only the reference sheet + IP-Adapter when a
character LoRA has not been trained yet.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from PIL import Image, ImageFilter, ImageOps, ImageStat

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
DEFAULT_RESOLUTION = 1024
DEFAULT_REPEATS = 10
DEFAULT_TARGET_STEPS = 1500
DEFAULT_PRETRAINED = "stabilityai/stable-diffusion-xl-base-1.0"
DEFAULT_CAPTION_TEMPLATE = (
    "{token}, {name}, {shot} shot, consistent character reference, "
    "children's picture book illustration, clean face, detailed outfit, "
    "varied natural background, print quality"
)
STYLE_CAPTION_TEMPLATE = (
    "{token}, children's picture book illustration, {shot} composition, "
    "consistent linework, coherent lighting, {name} color script, print quality"
)


@dataclass
class DatasetReport:
    source_images: int
    accepted: int
    rejected: List[Dict[str, Any]] = field(default_factory=list)
    duplicates: int = 0
    shots: Dict[str, int] = field(default_factory=dict)
    dataset_dir: str = ""
    concept_dir: str = ""
    trigger_token: str = ""
    repeats: int = DEFAULT_REPEATS
    resolution: int = DEFAULT_RESOLUTION
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source_images": self.source_images,
            "accepted": self.accepted,
            "rejected": self.rejected,
            "duplicates": self.duplicates,
            "shots": self.shots,
            "dataset_dir": self.dataset_dir,
            "concept_dir": self.concept_dir,
            "trigger_token": self.trigger_token,
            "repeats": self.repeats,
            "resolution": self.resolution,
            "warnings": self.warnings,
        }


def _slug(text: str) -> str:
    value = re.sub(r"[^a-zA-Z0-9]+", "_", str(text or "")).strip("_").lower()
    return value or "hero"


def metadata_path_for(lora_path: str) -> Path:
    path = Path(str(lora_path))
    base = path.with_suffix("") if path.suffix else path
    return base.with_suffix(".metadata.json")


def _content_hash(image: Image.Image) -> str:
    sample = image.convert("L").resize((32, 32), Image.Resampling.LANCZOS)
    return hashlib.sha256(sample.tobytes()).hexdigest()


def _is_blurry(image: Image.Image) -> bool:
    gray = image.convert("L").resize((256, 256), Image.Resampling.LANCZOS)
    edges = gray.filter(ImageFilter.FIND_EDGES)
    return float(ImageStat.Stat(edges).var[0]) < 10.0


def _infer_shot(filename: str, image: Image.Image) -> str:
    name = filename.lower()
    if any(word in name for word in ("close", "portrait", "face", "headshot")):
        return "close-up"
    if any(word in name for word in ("full", "body", "wide", "standing")):
        return "full-body"
    if "medium" in name:
        return "medium"
    if image.width > image.height * 1.2:
        return "wide"
    return "medium"


def compute_total_steps(images: int, repeats: int, epochs: int, batch_size: int = 1) -> int:
    if images <= 0 or repeats <= 0 or epochs <= 0:
        return 0
    return int(images * repeats * epochs // max(1, int(batch_size)))


def plan_epochs(
    images: int,
    repeats: int,
    batch_size: int = 1,
    target_steps: int = DEFAULT_TARGET_STEPS,
) -> int:
    denominator = max(1, int(images) * int(repeats))
    return max(1, int(round(target_steps * max(1, int(batch_size)) / denominator)))


class LoraTrainerService:
    def __init__(self, resolution: int = DEFAULT_RESOLUTION) -> None:
        self.resolution = int(resolution)

    def prepare_dataset(
        self,
        images_dir: str,
        output_dir: str,
        trigger_token: str,
        character_name: str = "Hero",
        repeats: int = DEFAULT_REPEATS,
        min_images: int = 10,
        max_images: int = 20,
        resolution: Optional[int] = None,
        caption_template: str = DEFAULT_CAPTION_TEMPLATE,
    ) -> DatasetReport:
        """Validate, crop and caption a 10–20 image hero dataset."""
        source = Path(images_dir)
        if not source.exists():
            raise FileNotFoundError(f"image folder does not exist: {source}")
        token = str(trigger_token or "").strip()
        if not token:
            raise ValueError("a unique trigger token is required")
        paths = sorted(
            path for path in source.iterdir()
            if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
        )
        if len(paths) < min_images or len(paths) > max_images:
            raise ValueError(
                f"expected {min_images}-{max_images} images, found {len(paths)}; "
                "the target is 15-20 consistent shots"
            )

        size = int(resolution or self.resolution)
        out_root = Path(output_dir)
        concept_dir = out_root / "dataset" / f"{int(repeats)}_{_slug(token)}"
        if concept_dir.exists():
            shutil.rmtree(concept_dir)
        concept_dir.mkdir(parents=True, exist_ok=True)

        seen: Dict[str, str] = {}
        accepted = 0
        duplicates = 0
        rejected: List[Dict[str, Any]] = []
        shots: Dict[str, int] = {}
        for path in paths:
            try:
                with Image.open(path) as opened:
                    image = ImageOps.exif_transpose(opened).convert("RGB")
                    digest = _content_hash(image)
                    if digest in seen:
                        duplicates += 1
                        rejected.append({"image": path.name, "reason": f"duplicate of {seen[digest]}"})
                        continue
                    seen[digest] = path.name
                    if min(image.size) < 512:
                        rejected.append({"image": path.name, "reason": "source smaller than 512 px"})
                        continue
                    if _is_blurry(image):
                        rejected.append({"image": path.name, "reason": "blurry / low edge detail"})
                        continue
                    shot = _infer_shot(path.name, image)
                    fitted = ImageOps.fit(
                        image,
                        (size, size),
                        method=Image.Resampling.LANCZOS,
                        centering=(0.5, 0.5),
                    )
                    accepted += 1
                    image_path = concept_dir / f"{accepted:03d}.png"
                    fitted.save(image_path, format="PNG", optimize=True)
                    caption = caption_template.format(
                        token=token, name=character_name, shot=shot
                    )
                    image_path.with_suffix(".txt").write_text(caption + "\n", encoding="utf-8")
                    shots[shot] = shots.get(shot, 0) + 1
            except (OSError, ValueError) as exc:
                rejected.append({"image": path.name, "reason": f"unreadable image: {exc}"})

        if accepted < min_images:
            raise ValueError(
                f"only {accepted} usable images after validation; need at least {min_images}"
            )
        warnings: List[str] = []
        if len(shots) < 2:
            warnings.append("add close, medium and full-body shots for better identity coverage")
        if accepted < 15:
            warnings.append("15-20 accepted images are recommended for a stable hero LoRA")

        return DatasetReport(
            source_images=len(paths),
            accepted=accepted,
            rejected=rejected,
            duplicates=duplicates,
            shots=shots,
            dataset_dir=str(out_root / "dataset"),
            concept_dir=str(concept_dir),
            trigger_token=token,
            repeats=int(repeats),
            resolution=size,
            warnings=warnings,
        )

    @staticmethod
    def build_kohya_config(
        dataset_dir: str,
        output_dir: str,
        trigger_token: str,
        pretrained_model: str = DEFAULT_PRETRAINED,
        resolution: int = DEFAULT_RESOLUTION,
        network_dim: int = 32,
        learning_rate: float = 1e-4,
        epochs: int = 10,
        batch_size: int = 1,
        total_steps: int = DEFAULT_TARGET_STEPS,
    ) -> str:
        def value(item: Any) -> str:
            if isinstance(item, bool):
                return "true" if item else "false"
            if isinstance(item, (int, float)):
                return str(item)
            return json.dumps(str(item))

        lines = [
            "[general]",
            f"pretrained_model_name_or_path = {value(pretrained_model)}",
            f"output_dir = {value(str(Path(output_dir) / 'training_output'))}",
            f"output_name = {value(_slug(trigger_token))}",
            f"logging_dir = {value(str(Path(output_dir) / 'logs'))}",
            f"resolution = {value(int(resolution))}",
            f"train_batch_size = {value(int(batch_size))}",
            f"max_train_epochs = {value(int(epochs))}",
            "mixed_precision = \"fp16\"",
            "save_precision = \"fp16\"",
            "cache_latents = true",
            "gradient_checkpointing = true",
            "max_data_loader_n_workers = 2",
            "seed = 42",
            "",
            "[dataset]",
            f"train_data_dir = {value(dataset_dir)}",
            f"resolution = {value(int(resolution))}",
            f"batch_size = {value(int(batch_size))}",
            "caption_extension = \".txt\"",
            "",
            "[network]",
            "network_module = \"networks.lora\"",
            f"network_dim = {value(int(network_dim))}",
            f"network_alpha = {value(int(network_dim))}",
            "",
            "[optimizer]",
            "optimizer_type = \"AdamW8bit\"",
            f"learning_rate = {value(float(learning_rate))}",
            "lr_scheduler = \"cosine\"",
            "lr_warmup_steps = 50",
            "",
            "[training]",
            f"max_train_epochs = {value(int(epochs))}",
            f"total_steps = {value(int(total_steps))}",
            f"trigger_token = {value(trigger_token)}",
            "",
        ]
        return "\n".join(lines)

    @staticmethod
    def build_train_command(config_path: str, kohya_script: Optional[str] = None) -> str:
        script = kohya_script or os.getenv("KOHYA_TRAIN_SCRIPT", "sdxl_train_network.py")
        return (
            "accelerate launch --num_cpu_threads_per_process=8 "
            f"{shlex.quote(script)} --config_file {shlex.quote(str(config_path))} --sdpa"
        )

    def prepare_training_package(
        self,
        images_dir: str,
        output_dir: str,
        trigger_token: str,
        character_name: str = "Hero",
        repeats: int = DEFAULT_REPEATS,
        epochs: Optional[int] = None,
        batch_size: int = 1,
        network_dim: int = 32,
        learning_rate: float = 1e-4,
        pretrained_model: str = DEFAULT_PRETRAINED,
        target_steps: int = DEFAULT_TARGET_STEPS,
        kohya_script: Optional[str] = None,
        resolution: Optional[int] = None,
        caption_template: str = DEFAULT_CAPTION_TEMPLATE,
        min_images: int = 10,
        max_images: int = 20,
        lora_kind: str = "character",
    ) -> Dict[str, Any]:
        if not 16 <= int(network_dim) <= 64:
            raise ValueError("network_dim/rank must be between 16 and 64")
        report = self.prepare_dataset(
            images_dir,
            output_dir,
            trigger_token=trigger_token,
            character_name=character_name,
            repeats=repeats,
            resolution=resolution,
            caption_template=caption_template,
            min_images=min_images,
            max_images=max_images,
        )
        chosen_epochs = int(epochs) if epochs is not None else plan_epochs(
            report.accepted, repeats, batch_size, target_steps
        )
        steps = compute_total_steps(report.accepted, repeats, chosen_epochs, batch_size)
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        config = self.build_kohya_config(
            dataset_dir=report.dataset_dir,
            output_dir=str(out),
            trigger_token=trigger_token,
            pretrained_model=pretrained_model,
            resolution=report.resolution,
            network_dim=network_dim,
            learning_rate=learning_rate,
            epochs=chosen_epochs,
            batch_size=batch_size,
            total_steps=steps,
        )
        config_path = out / "train_config.toml"
        config_path.write_text(config, encoding="utf-8")
        command = self.build_train_command(str(config_path), kohya_script=kohya_script)
        command_path = out / "train_command.txt"
        command_path.write_text(command + "\n", encoding="utf-8")
        package = {
            "dataset": report.to_dict(),
            "epochs": chosen_epochs,
            "batch_size": int(batch_size),
            "network_dim": int(network_dim),
            "learning_rate": float(learning_rate),
            "total_steps": steps,
            "config_path": str(config_path),
            "command_path": str(command_path),
            "command": command,
            "training_output": str(out / "training_output"),
            "trigger_token": trigger_token,
            "character_name": character_name,
            "lora_kind": lora_kind,
        }
        (out / "dataset_report.json").write_text(
            json.dumps(package, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return package

    @staticmethod
    def _find_kohya_script(script: Optional[str] = None) -> Optional[str]:
        value = script or os.getenv("KOHYA_TRAIN_SCRIPT", "")
        if value and Path(value).exists():
            return value
        found = shutil.which(value or "sdxl_train_network.py")
        return found

    def train_character_lora(
        self,
        images_dir: str,
        output_dir: str,
        trigger_token: str,
        character_name: str = "Hero",
        lora_dir: Optional[str] = None,
        execute: bool = False,
        kohya_script: Optional[str] = None,
        lora_kind: str = "character",
        **package_kwargs: Any,
    ) -> Dict[str, Any]:
        package = self.prepare_training_package(
            images_dir,
            output_dir,
            trigger_token=trigger_token,
            character_name=character_name,
            kohya_script=kohya_script,
            lora_kind=lora_kind,
            **package_kwargs,
        )
        package["executed"] = False
        if not execute:
            package["reason"] = "prepared only; pass --execute after installing Kohya sd-scripts"
            return package
        script = self._find_kohya_script(kohya_script)
        if not script:
            package["reason"] = (
                "sdxl_train_network.py was not found; the package is ready. "
                "Install Kohya sd-scripts or set KOHYA_TRAIN_SCRIPT."
            )
            return package
        subprocess.run(shlex.split(package["command"]), check=True)
        outputs = sorted(Path(package["training_output"]).glob("*.safetensors"))
        if not outputs:
            raise FileNotFoundError("training finished but no .safetensors file was produced")
        target_dir = Path(lora_dir or os.getenv("LORA_DIR", "secure_data/loras"))
        target_dir.mkdir(parents=True, exist_ok=True)
        lora_stem = _slug(trigger_token)
        if lora_kind == "character" and not lora_stem.endswith("_hero"):
            lora_stem += "_hero"
        target = target_dir / f"{lora_stem}.safetensors"
        shutil.copy2(outputs[0], target)
        metadata = {
            "trigger_words": [trigger_token],
            "recommended_strength": 0.8,
            "strength_model": 0.8,
            "strength_clip": 0.8,
            "kind": lora_kind,
            "character": character_name if lora_kind == "character" else None,
            "style": character_name if lora_kind == "style" else None,
            "base_model": package_kwargs.get("pretrained_model", DEFAULT_PRETRAINED),
            "network_dim": package["network_dim"],
            "steps": package["total_steps"],
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        metadata_path = metadata_path_for(str(target))
        metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        package.update(
            {
                "executed": True,
                "lora_path": str(target),
                "metadata_path": str(metadata_path),
            }
        )
        return package
