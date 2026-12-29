"""Image engine adapters — plug any generator behind one interface.

Order of preference for a commercial picture book:

| engine | why | license/cost |
|---|---|---|
| **ComfyUI** (local graph) | full control, LoRA stacking, reproducible seeds | open source, your GPU |
| **SDXL / Flux** via A1111/Forge API | mature, huge ecosystem, LoRA/ControlNet | open weights |
| **Replicate / Fal** | no GPU, pay per image, same open models | paid API |
| **OpenAI Images** | best text-free composition compliance | paid API |

Configure with env vars; nothing is called unless a provider is explicitly chosen.

    IMAGE_PROVIDER=a1111
    IMAGE_BASE_URL=http://127.0.0.1:7860
    IMAGE_MODEL=sdxl            # informational for a1111

    IMAGE_PROVIDER=replicate
    IMAGE_API_KEY=r8_...
    IMAGE_MODEL=stability-ai/sdxl

    IMAGE_PROVIDER=openai
    IMAGE_API_KEY=sk-...
    IMAGE_MODEL=gpt-image-1

    IMAGE_PROVIDER=huggingface
    HF_TOKEN=hf_...                       # never commit it
    IMAGE_MODEL=black-forest-labs/FLUX.1-schnell   # or stabilityai/stable-diffusion-xl-base-1.0

    IMAGE_PROVIDER=comfyui
    IMAGE_BASE_URL=http://127.0.0.1:8188
    IMAGE_WORKFLOW=secure_data/comfy_workflow.json
"""
from __future__ import annotations

import base64
import gc
import hashlib
import io
import json
import math
import os
import random
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from PIL import Image, ImageFilter, ImageOps

from app.config import strict_production_enabled
from hf_revision import resolve_hf_revision


def _hf_revision_kwargs(repo_or_path: str, environment_key: str) -> Dict[str, str]:
    """Pin a Hub download to one immutable repo commit; local paths need no revision."""
    if Path(str(repo_or_path)).exists():
        return {}
    return {
        "revision": resolve_hf_revision(
            environment_key,
            repo_id=str(repo_or_path),
            repo_type="model",
        )
    }


def _lora_load_kwargs(
    repo_or_path: str,
    environment_key: str,
    *,
    weight_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Pin remote LoRA weights to one immutable Hub revision when applicable."""
    kwargs: Dict[str, Any] = _hf_revision_kwargs(repo_or_path, environment_key)
    if weight_name:
        kwargs["weight_name"] = weight_name
    return kwargs


class QualityGateError(RuntimeError):
    """Raised when every generated candidate fails the measured quality gate."""

    def __init__(self, message: str, attempts: Optional[List[Dict[str, Any]]] = None) -> None:
        super().__init__(message)
        self.attempts = attempts or []


def _enable_vae_slicing(pipe: Any) -> None:
    """Diffusers moved VAE slicing from the pipeline to the VAE."""
    if hasattr(pipe, "enable_vae_slicing"):
        pipe.enable_vae_slicing()
    elif hasattr(pipe, "vae") and hasattr(pipe.vae, "enable_slicing"):
        pipe.vae.enable_slicing()


class ModelPolicyError(RuntimeError):
    """Raised when a checkpoint/model is not allowed for commercial storybook art."""

    def __init__(self, message: str, decision: Optional["PolicyDecision"] = None) -> None:
        super().__init__(message)
        self.decision = decision


@dataclass
class PolicyDecision:
    allowed: bool
    model: str
    category: str
    reasons: List[str] = field(default_factory=list)
    loras: List[str] = field(default_factory=list)
    photoreal: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "allowed": self.allowed,
            "model": self.model,
            "category": self.category,
            "reasons": self.reasons,
            "loras": self.loras,
            "photoreal": self.photoreal,
        }


class SDXLStorybookPolicy:
    """Commercial-use guard for SDXL picture-book checkpoints.

    SDXL 1.0 Base, OpenRAIL/OpenRAIL++ checkpoints and custom illustration
    checkpoints are accepted. FLUX dev checkpoints, SDXL-Turbo, non-commercial
    licences and photoreal checkpoints are rejected in strict production.
    """

    RESTRICTED_TOKENS = (
        "flux.1-dev", "flux.1 dev", "flux-1-dev", "flux.2-dev", "flux.2 dev",
        "flux2-dev", "flux2 dev", "sdxl-turbo", "sdxl turbo", "sdxl_turbo",
        "sd-turbo", "sd turbo", "sd_turbo", "non-commercial", "noncommercial",
        "non commercial", "research-only", "research only", "cc-by-nc", "cc by-nc",
    )
    PHOTOREAL_TOKENS = (
        "juggernaut", "realvis", "realistic vision", "realisticvision",
        "epicrealism", "epic realism", "photoreal", "photo-real", "photorealistic",
        "fotoreal", "realistic-xl", "realisticxl",
    )
    SDXL_TOKENS = ("sdxl", "sd_xl", "sd-xl", "stable-diffusion-xl", "stable diffusion xl")
    COMMERCIAL_TOKENS = (
        "openrail++", "openrail", "creativeml", "creative ml",
        "sdxl 1.0 base", "stable diffusion xl base", "stable-diffusion-xl-base",
        "sd_xl_base", "sdxl-base",
    )
    ILLUSTRATION_TOKENS = (
        "illustration", "illustrated", "storybook", "story-book", "children",
        "picturebook", "picture-book", "watercolor", "watercolour", "painterly",
        "comic", "lineart", "line-art",
    )

    @staticmethod
    def _text(value: Any) -> str:
        return str(value or "").strip().lower()

    @classmethod
    def _matches(cls, text: str, tokens: tuple) -> List[str]:
        return [token for token in tokens if token in text]

    def assess(self, model: str, allow_photoreal: bool = False) -> PolicyDecision:
        name = self._text(model)
        if not name:
            return PolicyDecision(
                allowed=False,
                model="",
                category="missing",
                reasons=["no checkpoint/model declared; strict production needs an explicit SDXL checkpoint"],
            )
        restricted = self._matches(name, self.RESTRICTED_TOKENS)
        photoreal = self._matches(name, self.PHOTOREAL_TOKENS)
        sdxl = self._matches(name, self.SDXL_TOKENS)
        commercial = self._matches(name, self.COMMERCIAL_TOKENS)
        illustration = self._matches(name, self.ILLUSTRATION_TOKENS)
        if restricted:
            return PolicyDecision(
                allowed=False,
                model=str(model),
                category="restricted-license",
                reasons=[f"restricted/non-commercial model marker: {', '.join(restricted)}"],
            )
        if photoreal and not allow_photoreal:
            return PolicyDecision(
                allowed=False,
                model=str(model),
                category="photoreal",
                photoreal=True,
                reasons=[
                    "photoreal checkpoint is blocked for illustrated children's books; "
                    "pass --allow-photoreal-checkpoint to override"
                ],
            )
        if photoreal:
            return PolicyDecision(
                allowed=True,
                model=str(model),
                category="photoreal-opt-in",
                photoreal=True,
                reasons=["photoreal checkpoint explicitly allowed by the caller"],
            )
        if not (sdxl or commercial or illustration):
            return PolicyDecision(
                allowed=False,
                model=str(model),
                category="unknown-license",
                reasons=[
                    "not an approved SDXL illustration checkpoint; use SDXL 1.0 Base, "
                    "an OpenRAIL/OpenRAIL++ model, or a commercial storybook checkpoint"
                ],
            )
        if commercial:
            category = "commercial-openrail"
        elif sdxl:
            category = "sdxl-base"
        else:
            category = "illustration-custom"
        return PolicyDecision(
            allowed=True,
            model=str(model),
            category=category,
            photoreal=bool(photoreal),
            reasons=["commercial storybook checkpoint accepted"],
        )

    def assess_workflow(
        self, workflow: Dict[str, Any], allow_photoreal: bool = False
    ) -> PolicyDecision:
        checkpoints: List[str] = []
        loras: List[str] = []
        for node in (workflow or {}).values():
            if not isinstance(node, dict):
                continue
            kind = str(node.get("class_type", "")).lower()
            inputs = node.get("inputs", {})
            if not isinstance(inputs, dict):
                continue
            if kind == "checkpointloadersimple":
                value = inputs.get("ckpt_name")
                if value:
                    checkpoints.append(str(value))
            elif kind == "unetloader":
                value = inputs.get("unet_name")
                if value:
                    checkpoints.append(str(value))
            elif kind in ("loraloader", "loraloadermodelonly"):
                value = inputs.get("lora_name")
                if value:
                    loras.append(str(value))
        if not checkpoints:
            decision = self.assess("", allow_photoreal=allow_photoreal)
            decision.loras = loras
            return decision
        decisions = [self.assess(checkpoint, allow_photoreal=allow_photoreal) for checkpoint in checkpoints]
        bad = [decision for decision in decisions if not decision.allowed]
        if bad:
            decision = bad[0]
            decision.loras = loras
            return decision
        decision = decisions[0]
        decision.loras = loras
        return decision

    def enforce(
        self,
        model: Optional[str] = None,
        workflow: Optional[Dict[str, Any]] = None,
        allow_photoreal: bool = False,
        strict: Optional[bool] = None,
    ) -> PolicyDecision:
        decision = (
            self.assess_workflow(workflow, allow_photoreal=allow_photoreal)
            if workflow is not None
            else self.assess(model or "", allow_photoreal=allow_photoreal)
        )
        if (strict_production_enabled() if strict is None else strict) and not decision.allowed:
            raise ModelPolicyError(
                f"SDXL commercial policy rejected {decision.model or 'the configured model'}: "
                + "; ".join(decision.reasons),
                decision=decision,
            )
        return decision

    def validate(self, model: Optional[str] = None, **kwargs: Any) -> PolicyDecision:
        """Alias used by callers that want an explicit policy check."""
        return self.enforce(model=model, **kwargs)

    def is_allowed(self, model: str, allow_photoreal: bool = False) -> bool:
        return self.assess(model, allow_photoreal=allow_photoreal).allowed

    def check_model(self, model: str, allow_photoreal: bool = False) -> PolicyDecision:
        return self.assess(model, allow_photoreal=allow_photoreal)

    def validate_model(self, model: str, allow_photoreal: bool = False) -> PolicyDecision:
        return self.enforce(model, allow_photoreal=allow_photoreal)


CommercialPolicyError = ModelPolicyError


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def lora_metadata_path(lora: str) -> Path:
    path = Path(str(lora))
    if path.suffix.lower() == ".json":
        return path
    base = path.with_suffix("") if path.suffix else path
    return base.with_suffix(".metadata.json")


def load_lora_metadata(lora: str, lora_dir: Optional[str] = None) -> Dict[str, Any]:
    """Read ``<lora_base>.metadata.json`` if it exists; never fail a render for it."""
    candidates: List[Path] = [
        lora_metadata_path(lora),
        Path(str(lora) + ".metadata.json"),
    ]
    if lora_dir:
        path = Path(lora)
        candidates.append(Path(lora_dir) / lora_metadata_path(path.name).name)
        candidates.append(Path(lora_dir) / (path.name + ".metadata.json"))
    for candidate in candidates:
        if candidate.exists():
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except (OSError, ValueError):
                return {}
    return {}


def normalize_trigger_words(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        parts = re.split(r"[,;]", value)
    elif isinstance(value, (list, tuple, set)):
        parts = [str(item) for item in value]
    else:
        parts = [str(value)]
    words: List[str] = []
    for part in parts:
        word = str(part).strip()
        if word and word not in words:
            words.append(word)
    return words


def find_character_lora(character_name: str, lora_dir: Optional[str] = None) -> Optional[str]:
    if not character_name or not lora_dir:
        return None
    folder = Path(lora_dir)
    if not folder.exists():
        return None
    slug = re.sub(r"[^a-z0-9]+", "_", character_name.lower()).strip("_")
    candidates = sorted(folder.glob("*.safetensors"))
    for path in candidates:
        name = path.stem.lower()
        if slug and slug in name:
            return str(path)
    for path in candidates:
        meta = load_lora_metadata(str(path), lora_dir=str(folder))
        if slug == re.sub(r"[^a-z0-9]+", "_", str(meta.get("character", "")).lower()).strip("_"):
            return str(path)
        if any(slug == re.sub(r"[^a-z0-9]+", "_", word.lower()).strip("_")
               for word in normalize_trigger_words(meta.get("trigger_words"))):
            return str(path)
    return None


@dataclass
class GenerationResult:
    path: str
    provider: str
    model: str
    width: int
    height: int
    seed: Optional[int]
    elapsed_s: float
    meta: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "path": self.path,
            "provider": self.provider,
            "model": self.model,
            "width": self.width,
            "height": self.height,
            "seed": self.seed,
            "elapsed_s": round(self.elapsed_s, 2),
            "meta": self.meta,
        }


class ImageEngineService:
    def __init__(self) -> None:
        self.provider = os.getenv("IMAGE_PROVIDER", "").strip().lower()
        self.base_url = os.getenv("IMAGE_BASE_URL", "").strip().rstrip("/")
        self.api_key = os.getenv("IMAGE_API_KEY", "").strip() or os.getenv("HF_TOKEN", "").strip()
        self.model = os.getenv("IMAGE_MODEL", "").strip()
        self.workflow = os.getenv("IMAGE_WORKFLOW", "").strip()
        self.timeout = float(os.getenv("IMAGE_TIMEOUT", "600"))
        self.identity_method = os.getenv("IMAGE_IDENTITY_METHOD", "auto").strip().lower() or "auto"
        self.identity_node = os.getenv("IMAGE_IDENTITY_NODE", "").strip()
        self.reference_strength = float(os.getenv("IMAGE_REFERENCE_STRENGTH", "0.75"))
        self.reference_size = int(os.getenv("IMAGE_REFERENCE_SIZE", "2048"))
        self.strict = strict_production_enabled()
        self.allow_photoreal = _env_bool("IMAGE_ALLOW_PHOTOREAL", False)
        self.checkpoint = os.getenv("IMAGE_CHECKPOINT", "").strip()
        self.lora_dir = os.getenv("LORA_DIR", "").strip()
        self.style_lora = os.getenv("IMAGE_STYLE_LORA", "").strip()
        self.character_lora = os.getenv("IMAGE_CHARACTER_LORA", "").strip()
        self.turbo_lora = os.getenv("IMAGE_TURBO_LORA", "").strip()
        self.turbo_weight_name = os.getenv("IMAGE_TURBO_WEIGHT_NAME", "").strip()
        self.turbo_steps = int(os.getenv("IMAGE_TURBO_STEPS", "8") or "8")
        self.turbo_cfg = float(os.getenv("IMAGE_TURBO_CFG", "1.0") or "1.0")
        self.style_lora_strength = float(os.getenv("IMAGE_STYLE_LORA_STRENGTH", "0.8"))
        self.character_lora_strength = float(os.getenv("IMAGE_CHARACTER_LORA_STRENGTH", "0.8"))
        self.ip_adapter = os.getenv("IMAGE_IP_ADAPTER", "").strip()
        self.ip_adapter_weights = os.getenv("IMAGE_IP_ADAPTER_WEIGHTS", "").strip()
        self.ip_adapter_scale = float(os.getenv("IMAGE_IP_ADAPTER_SCALE", "0.75"))
        self.controlnet = os.getenv("IMAGE_CONTROLNET", "").strip()
        self.controlnet_type = os.getenv("IMAGE_CONTROLNET_TYPE", "canny").strip().lower()
        self.controlnet_weight = float(os.getenv("IMAGE_CONTROLNET_WEIGHT", "0.55"))
        self.controlnet_start = float(os.getenv("IMAGE_CONTROLNET_START", "0.0"))
        self.controlnet_end = float(os.getenv("IMAGE_CONTROLNET_END", "0.75"))
        self.negative_space_quadrant = os.getenv("IMAGE_NEGATIVE_SPACE_QUADRANT", "").strip()
        self.visual_review = _env_bool("IMAGE_VISUAL_REVIEW", False)
        self.device = os.getenv("IMAGE_DEVICE", "auto").strip().lower()
        self.dtype = os.getenv("IMAGE_DTYPE", "float16").strip().lower()
        self.max_side = int(os.getenv("IMAGE_MAX_SIDE", "2048"))
        self.offload = os.getenv("IMAGE_OFFLOAD", "model").strip().lower()
        self.require_gpu = _env_bool("IMAGE_REQUIRE_GPU", False)
        self.superres = _env_bool("IMAGE_SUPERRES", self.provider == "diffusers")
        self.superres_model = os.getenv("IMAGE_SUPERRES_MODEL", "anime").strip() or "anime"
        self.superres_tile = int(os.getenv("IMAGE_SUPERRES_TILE", "512"))
        self.superres_overlap = int(os.getenv("IMAGE_SUPERRES_OVERLAP", "64"))
        self._pipe: Optional[Any] = None
        self.style_metadata: Dict[str, Any] = (
            load_lora_metadata(self.style_lora, self.lora_dir) if self.style_lora else {}
        )
        self.character_metadata: Dict[str, Any] = (
            load_lora_metadata(self.character_lora, self.lora_dir) if self.character_lora else {}
        )
        if not os.getenv("IMAGE_STYLE_LORA_STRENGTH") and self.style_metadata.get("recommended_strength"):
            self.style_lora_strength = float(self.style_metadata["recommended_strength"])
        if not os.getenv("IMAGE_CHARACTER_LORA_STRENGTH") and self.character_metadata.get("recommended_strength"):
            self.character_lora_strength = float(self.character_metadata["recommended_strength"])

    @property
    def available(self) -> bool:
        if self.provider == "a1111":
            return bool(self.base_url)
        if self.provider == "comfyui":
            return bool(self.base_url and self.workflow)
        if self.provider == "huggingface":
            return bool(self.api_key and self.model)
        if self.provider == "diffusers":
            return bool(self.model)
        if self.provider in ("replicate", "openai", "fal"):
            return bool(self.api_key)
        return False

    @property
    def trigger_words(self) -> List[str]:
        words: List[str] = []
        for metadata in (self.style_metadata, self.character_metadata):
            for word in normalize_trigger_words(metadata.get("trigger_words")):
                if word not in words:
                    words.append(word)
        return words

    def configure_loras(
        self,
        style_lora: Optional[str] = None,
        style_lora_strength: Optional[float] = None,
        character_lora: Optional[str] = None,
        character_lora_strength: Optional[float] = None,
        character_name: Optional[str] = None,
        lora_dir: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Resolve LoRA paths/metadata and recommended strengths without failing."""
        self.lora_dir = lora_dir or self.lora_dir
        if character_lora is None and character_name:
            character_lora = find_character_lora(character_name, self.lora_dir)
        if style_lora is not None:
            self.style_lora = str(style_lora)
        if character_lora is not None:
            self.character_lora = str(character_lora)
        self.style_metadata = load_lora_metadata(self.style_lora, self.lora_dir) if self.style_lora else {}
        self.character_metadata = (
            load_lora_metadata(self.character_lora, self.lora_dir) if self.character_lora else {}
        )
        self.style_lora_strength = float(
            style_lora_strength
            if style_lora_strength is not None
            else self.style_metadata.get("recommended_strength", 0.8)
        )
        self.character_lora_strength = float(
            character_lora_strength
            if character_lora_strength is not None
            else self.character_metadata.get("recommended_strength", 0.8)
        )
        return {
            "style_lora": self.style_lora or None,
            "style_lora_strength": self.style_lora_strength,
            "turbo_lora": self.turbo_lora or None,
            "turbo_steps": self.turbo_steps if self.turbo_lora else None,
            "turbo_cfg": self.turbo_cfg if self.turbo_lora else None,
            "character_lora": self.character_lora or None,
            "character_lora_strength": self.character_lora_strength,
            "trigger_words": self.trigger_words,
        }

    def validate_commercial_policy(
        self,
        model: Optional[str] = None,
        workflow: Optional[Dict[str, Any]] = None,
        allow_photoreal: Optional[bool] = None,
        strict: Optional[bool] = None,
    ) -> PolicyDecision:
        if (
            workflow is None
            and model is None
            and self.provider == "comfyui"
            and self.workflow
            and Path(self.workflow).exists()
        ):
            try:
                workflow = json.loads(Path(self.workflow).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                workflow = None
        return SDXLStorybookPolicy().enforce(
            model=model or self.checkpoint or self.model,
            workflow=workflow,
            allow_photoreal=self.allow_photoreal if allow_photoreal is None else allow_photoreal,
            strict=self.strict if strict is None else strict,
        )

    def policy_decision(self) -> PolicyDecision:
        if self.checkpoint:
            return self.validate_commercial_policy(model=self.checkpoint)
        return self.validate_commercial_policy()

    def check_policy(self, model: Optional[str] = None, **kwargs: Any) -> PolicyDecision:
        return self.validate_commercial_policy(model=model, **kwargs)

    def status(self) -> Dict[str, Any]:
        return {
            "provider": self.provider or None,
            "model": self.model or None,
            "checkpoint": self.checkpoint or None,
            "base_url": self.base_url or None,
            "has_api_key": bool(self.api_key),
            "workflow": self.workflow or None,
            "identity_method": self.identity_method,
            "identity_node": self.identity_node or None,
            "reference_strength": self.reference_strength,
            "reference_size": self.reference_size,
            "strict": self.strict,
            "allow_photoreal": self.allow_photoreal,
            "style_lora": self.style_lora or None,
            "style_lora_strength": self.style_lora_strength,
            "turbo_lora": self.turbo_lora or None,
            "turbo_steps": self.turbo_steps if self.turbo_lora else None,
            "turbo_cfg": self.turbo_cfg if self.turbo_lora else None,
            "character_lora": self.character_lora or None,
            "character_lora_strength": self.character_lora_strength,
            "ip_adapter": self.ip_adapter or None,
            "ip_adapter_weights": self.ip_adapter_weights or None,
            "ip_adapter_scale": self.ip_adapter_scale,
            "controlnet": self.controlnet or None,
            "controlnet_type": self.controlnet_type,
            "controlnet_weight": self.controlnet_weight,
            "visual_review": self.visual_review,
            "device": self.device,
            "dtype": self.dtype,
            "max_side": self.max_side,
            "offload": self.offload,
            "require_gpu": self.require_gpu,
            "superres": self.superres,
            "superres_model": self.superres_model,
            "superres_tile": self.superres_tile,
            "superres_overlap": self.superres_overlap,
            "trigger_words": self.trigger_words,
            "available": self.available,
            "hint": "Set IMAGE_PROVIDER (+ IMAGE_BASE_URL / IMAGE_API_KEY / IMAGE_MODEL). "
                    "ComfyUI reference workflows need LoadImage + PuLID/IP-Adapter/ControlNet nodes. "
                    "Without a provider the pipeline compiles prompts but never silently invents art.",
        }

    # ------------------------------------------------------------------ public
    def _sampling(self, steps: Optional[int], cfg_scale: Optional[float]) -> tuple[int, float]:
        if self.turbo_lora:
            return (
                self.turbo_steps if steps is None else max(1, int(steps)),
                self.turbo_cfg if cfg_scale is None else float(cfg_scale),
            )
        return (
            32 if steps is None else max(1, int(steps)),
            5.5 if cfg_scale is None else float(cfg_scale),
        )

    def generate(
        self,
        prompt: Dict[str, Any],
        output_path: str,
        seed: Optional[int] = None,
        steps: Optional[int] = None,
        cfg_scale: Optional[float] = None,
        reference_image_path: Optional[str] = None,
        identity_method: Optional[str] = None,
        reference_strength: Optional[float] = None,
        ip_adapter_scale: Optional[float] = None,
    ) -> GenerationResult:
        if not self.available:
            raise RuntimeError(
                "No image provider configured (IMAGE_PROVIDER). "
                "Prompts can still be compiled and stored for a manual or offline run."
            )
        if self.strict:
            self.policy_decision()
        steps, cfg_scale = self._sampling(steps, cfg_scale)
        started = time.time()
        width = int(prompt.get("width_px", 1024))
        height = int(prompt.get("height_px", 1536))
        positive = str(prompt.get("positive", ""))
        negative = str(prompt.get("negative", ""))
        missing_triggers = [
            word for word in self.trigger_words
            if word and word.lower() not in positive.lower()
        ]
        if missing_triggers:
            positive = f"{positive}, lora triggers: {', '.join(missing_triggers)}"
        reference_image_path = reference_image_path or prompt.get("reference_image_path")
        negative_space_quadrant = str(
            prompt.get("negative_space_quadrant") or self.negative_space_quadrant or ""
        )
        identity_method = identity_method or prompt.get("identity_method") or self.identity_method
        reference_strength = float(
            reference_strength
            if reference_strength is not None
            else prompt.get("reference_strength") or self.reference_strength
        )
        ip_adapter_scale = float(
            ip_adapter_scale
            if ip_adapter_scale is not None
            else prompt.get("ip_adapter_scale") or self.ip_adapter_scale
        )

        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)

        if self.provider == "a1111":
            data = self._a1111(positive, negative, width, height, steps, cfg_scale, seed)
        elif self.provider == "comfyui":
            data = self._comfyui(
                positive, negative, width, height, steps, cfg_scale, seed,
                reference_image_path=reference_image_path,
                identity_method=identity_method,
                reference_strength=ip_adapter_scale,
            )
        elif self.provider == "replicate":
            data = self._replicate(positive, negative, width, height, steps, cfg_scale, seed)
        elif self.provider == "openai":
            data = self._openai(positive, width, height)
        elif self.provider == "fal":
            data = self._fal(positive, negative, width, height, steps, seed)
        elif self.provider == "huggingface":
            data = self._huggingface(positive, negative, width, height, steps, cfg_scale, seed)
        elif self.provider == "diffusers":
            data = self._diffusers(
                positive, negative, width, height, steps, cfg_scale, seed,
                reference_image_path=reference_image_path,
                negative_space_quadrant=negative_space_quadrant,
                ip_adapter_scale=ip_adapter_scale,
                shot_spec=prompt.get("shot_spec") if isinstance(prompt, dict) else None,
            )
        else:  # pragma: no cover
            raise RuntimeError(f"unsupported IMAGE_PROVIDER '{self.provider}'")

        meta = dict(data.get("meta", {}))
        meta.update(self._finalize_generated_image(data["bytes"], output, width, height))
        if reference_image_path:
            meta.setdefault("reference_image", str(reference_image_path))
            meta.setdefault("identity_method", identity_method)
            meta.setdefault("reference_strength", reference_strength)
            meta.setdefault("ip_adapter_scale", ip_adapter_scale)
        return GenerationResult(
            path=str(output),
            provider=self.provider,
            model=data.get("model", self.model),
            width=width,
            height=height,
            seed=data.get("seed", seed),
            elapsed_s=time.time() - started,
            meta=meta,
        )

    def _finalize_generated_image(
        self,
        raw: bytes,
        output: Path,
        width: int,
        height: int,
    ) -> Dict[str, Any]:
        """Move from the model's native window to the exact print pixel size."""
        with Image.open(io.BytesIO(raw)) as probe:
            source_size = probe.size
        target_size = (int(width), int(height))
        if source_size == target_size:
            output.write_bytes(raw)
            return {"native_size": list(source_size), "output_size": list(target_size)}

        native = output.with_name(f"{output.stem}.native.png")
        native.write_bytes(raw)
        sr_started = time.perf_counter()
        try:
            if self.superres and (
                source_size[0] < target_size[0] or source_size[1] < target_size[1]
            ):
                from app.services.super_resolution_service import SuperResolutionService

                self.unload()
                service = SuperResolutionService(
                    model=self.superres_model,
                    tile=self.superres_tile,
                    overlap=self.superres_overlap,
                )
                try:
                    info = service.upscale(native, target_size[0], target_size[1], output)
                finally:
                    service.unload()
                return {
                    "native_size": list(source_size),
                    "output_size": list(target_size),
                    "super_resolution": info,
                    "super_resolution_seconds": round(time.perf_counter() - sr_started, 3),
                }

            with Image.open(native) as handle:
                image = handle.convert("RGB")
            resized = image.resize(target_size, Image.Resampling.LANCZOS)
            if source_size[0] < target_size[0] or source_size[1] < target_size[1]:
                resized = resized.filter(
                    ImageFilter.UnsharpMask(radius=1.0, percent=80, threshold=2)
                )
            resized.save(output, format="PNG", dpi=(300, 300))
            return {
                "native_size": list(source_size),
                "output_size": list(target_size),
                "super_resolution": {"backend": "lanczos"},
                "super_resolution_seconds": round(time.perf_counter() - sr_started, 3),
            }
        finally:
            native.unlink(missing_ok=True)

    def generate_reference_sheet(
        self,
        prompt: Dict[str, Any],
        output_path: str,
        seed: Optional[int] = None,
    ) -> GenerationResult:
        """First mandatory art step: the identity/style anchor for every later scene."""
        return self.generate(prompt, output_path, seed=seed)

    def generate_cover_art(
        self,
        prompt: Dict[str, Any],
        output_path: str,
        trim_size: str = "US_8_5_X_8_5",
        page_count: int = 32,
        paper: str = "white",
        dpi: int = 300,
        seed: Optional[int] = None,
        reference_image_path: Optional[str] = None,
        identity_method: Optional[str] = None,
        reference_strength: Optional[float] = None,
    ) -> GenerationResult:
        width, height = self.cover_panel_px(trim_size, page_count, paper, dpi)
        sized = {**prompt, "width_px": width, "height_px": height}
        return self.generate(
            sized,
            output_path,
            seed=seed,
            reference_image_path=reference_image_path,
            identity_method=identity_method,
            reference_strength=reference_strength,
        )

    def generate_with_quality(
        self,
        prompt: Dict[str, Any],
        output_path: str,
        seed: Optional[int] = None,
        steps: Optional[int] = None,
        cfg_scale: Optional[float] = None,
        reference_image_path: Optional[str] = None,
        identity_method: Optional[str] = None,
        reference_strength: Optional[float] = None,
        ip_adapter_scale: Optional[float] = None,
        page_mm: tuple = (152.4, 228.6),
        target_dpi: int = 300,
        expected_aspect: Optional[float] = None,
        seen_hashes: Optional[Dict[str, str]] = None,
        max_retries: int = 3,
        min_reference_similarity: float = 0.55,
        vision_similarity=None,
    ) -> Dict[str, Any]:
        """Generate a fixed candidate set, reject failed gates, and select the best pass."""
        from app.services.quality_service import QualityService

        steps, cfg_scale = self._sampling(steps, cfg_scale)
        base_seed = seed if seed is not None else random.SystemRandom().randrange(1, 2**31 - 1)
        base_adapter = ip_adapter_scale
        if base_adapter is None:
            prompt_adapter = prompt.get("ip_adapter_scale")
            base_adapter = prompt_adapter if prompt_adapter is not None else self.ip_adapter_scale
        attempt_cfg = cfg_scale
        attempt_adapter = base_adapter
        attempts: List[Dict[str, Any]] = []
        passing_candidates = []
        batch_seen_hashes = dict(seen_hashes or {})
        total_attempts = max(1, int(max_retries) + 1)

        final_path = Path(output_path)
        suffix = final_path.suffix or ".png"
        prompt_fingerprint = hashlib.sha256(
            json.dumps(prompt, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()[:10]
        if final_path.is_file():
            rejected_dir = final_path.parent / ".rejected" / final_path.stem
            rejected_dir.mkdir(parents=True, exist_ok=True)
            stale_path = rejected_dir / (
                f"stale_seed_{int(base_seed)}_{prompt_fingerprint}{suffix}"
            )
            if stale_path.exists():
                stale_path.unlink()
            shutil.move(str(final_path), str(stale_path))

        candidate_dir = (
            final_path.parent
            / ".candidates"
            / final_path.stem
            / f"seed_{int(base_seed)}_{prompt_fingerprint}"
        )
        if candidate_dir.exists():
            shutil.rmtree(candidate_dir)
        candidate_dir.mkdir(parents=True, exist_ok=True)

        for attempt in range(total_attempts):
            attempt_seed = int(base_seed) + attempt
            candidate_path = candidate_dir / (
                f"candidate_{attempt + 1:02d}_seed_{attempt_seed}{suffix}"
            )
            generate_kwargs = {
                "seed": attempt_seed,
                "steps": steps,
                "cfg_scale": attempt_cfg,
                "reference_image_path": reference_image_path,
                "identity_method": identity_method,
                "reference_strength": reference_strength,
            }
            if attempt_adapter is not None:
                generate_kwargs["ip_adapter_scale"] = attempt_adapter
            result = self.generate(prompt, str(candidate_path), **generate_kwargs)
            quality = QualityService.evaluate_image(
                result.path,
                page_mm=page_mm,
                target_dpi=target_dpi,
                reference_image_path=reference_image_path,
                expected_aspect=expected_aspect,
                seen_hashes=batch_seen_hashes,
                reference_required=bool(reference_image_path),
                min_reference_similarity=min_reference_similarity,
                vision_similarity=vision_similarity,
            )
            score = (quality.get("score") or {}).get("overall", 0)
            try:
                score_value = float(score)
            except (TypeError, ValueError, OverflowError):
                score_value = 0.0
            metrics = quality.get("metrics") or {}
            try:
                effective_dpi = float(metrics.get("effective_dpi") or 0)
                sharpness = float(metrics.get("sharpness") or 0)
            except (TypeError, ValueError, OverflowError):
                effective_dpi, sharpness = 0.0, 0.0
            record = {
                "attempt": attempt + 1,
                "seed": attempt_seed,
                "path": str(candidate_path),
                "provider": result.provider,
                "model": result.model,
                "prompt_sha256": prompt_fingerprint,
                "reference_image_path": str(reference_image_path or ""),
                "identity_method": identity_method or "auto",
                "reference_strength": reference_strength,
                "ip_adapter_scale": attempt_adapter,
                "steps": steps,
                "cfg_scale": attempt_cfg,
                "passed": bool(quality.get("passed")),
                "score": score_value,
                "gate": quality.get("gate") or {},
                "notes": quality.get("notes") or [],
                "quality": quality,
                "result": result.to_dict(),
                "selected": False,
            }
            attempts.append(record)
            content_hash = (quality.get("metrics") or {}).get("content_hash")
            if content_hash:
                batch_seen_hashes[str(content_hash)] = str(candidate_path)
            if quality.get("passed") is True:
                passing_candidates.append(
                    (
                        (score_value, effective_dpi, sharpness),
                        attempt,
                        result,
                        quality,
                        candidate_path,
                    )
                )
            if not (quality.get("gate") or {}).get("exposure_ok", True):
                attempt_cfg = max(1.0, round(attempt_cfg - 0.5, 2))
                if attempt_adapter is not None:
                    attempt_adapter = max(0.35, round(attempt_adapter - 0.05, 2))

        if not passing_candidates:
            raise QualityGateError(
                f"all {total_attempts} image candidates failed the measured quality gate: {output_path}",
                attempts,
            )

        _, selected_attempt, selected_result, selected_quality, selected_path = max(
            passing_candidates, key=lambda candidate: candidate[0]
        )
        selected_quality = dict(selected_quality)
        selected_quality["metrics"] = dict(selected_quality.get("metrics") or {})
        final_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(selected_path, final_path)
        result_data = selected_result.to_dict()
        result_data["path"] = str(final_path)
        result_meta = dict(result_data.get("meta") or {})
        result_meta.update({
            "candidate_path": str(selected_path),
            "candidate_count": total_attempts,
            "selected_candidate": str(selected_path),
        })
        result_data["meta"] = result_meta
        selected_quality["file"] = str(final_path)
        selected_quality.setdefault("metrics", {})["selected_candidate_path"] = str(selected_path)
        attempts[selected_attempt]["selected"] = True
        if seen_hashes is not None:
            content_hash = (selected_quality.get("metrics") or {}).get("content_hash")
            if content_hash:
                seen_hashes[content_hash] = str(final_path)

        return {
            "result": result_data,
            "quality": selected_quality,
            "attempts": attempts,
            "retries_used": selected_attempt,
            "candidate_count": total_attempts,
            "selected_candidate": str(selected_path),
        }

    def unload(self) -> None:
        """Release the diffusers pipeline before the visual-review model starts."""
        self._pipe = None
        gc.collect()
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.synchronize()
                torch.cuda.empty_cache()
                torch.cuda.ipc_collect()
        except Exception:
            pass

    @staticmethod
    def cover_wrap_px(
        trim_size: str = "US_8_5_X_8_5",
        page_count: int = 32,
        paper: str = "white",
        dpi: int = 300,
        reading_direction: str = "ltr",
    ) -> tuple:
        from app.services.page_layout_service import PageLayoutService

        spec = PageLayoutService.build_cover_layout(
            trim_size=trim_size, page_count=page_count, paper=paper, dpi=dpi,
            reading_direction=reading_direction,
        )
        return spec.page_px

    @staticmethod
    def cover_panel_px(
        trim_size: str = "US_8_5_X_8_5",
        page_count: int = 32,
        paper: str = "white",
        dpi: int = 300,
        reading_direction: str = "ltr",
    ) -> tuple:
        """Legacy front/back panel size, kept for callers that crop a wrap."""
        from app.services.page_layout_service import PageLayoutService

        spec = PageLayoutService.build_cover_layout(
            trim_size=trim_size, page_count=page_count, paper=paper, dpi=dpi,
            reading_direction=reading_direction,
        )
        scale = dpi / 25.4
        return (
            math.ceil((spec.front.width_mm + spec.bleed_mm) * scale),
            math.ceil((spec.front.height_mm + 2 * spec.bleed_mm) * scale),
        )

    # --------------------------------------------------------------- backends
    def _a1111(self, positive, negative, width, height, steps, cfg, seed) -> Dict[str, Any]:
        payload = {
            "prompt": positive,
            "negative_prompt": negative,
            "width": width,
            "height": height,
            "steps": steps,
            "cfg_scale": cfg,
            "sampler_name": os.getenv("IMAGE_SAMPLER", "DPM++ 2M Karras"),
            "seed": seed if seed is not None else -1,
        }
        response = requests.post(f"{self.base_url}/sdapi/v1/txt2img", json=payload, timeout=self.timeout)
        response.raise_for_status()
        body = response.json()
        image = base64.b64decode(body["images"][0])
        info = json.loads(body.get("info", "{}")) if body.get("info") else {}
        return {"bytes": image, "seed": info.get("seed", seed), "meta": {"sampler": payload["sampler_name"]}}

    def _comfyui(
        self,
        positive,
        negative,
        width,
        height,
        steps,
        cfg,
        seed,
        reference_image_path=None,
        identity_method="auto",
        reference_strength=0.75,
    ) -> Dict[str, Any]:
        """Patch a saved ComfyUI API workflow, including identity reference nodes."""
        workflow = json.loads(Path(self.workflow).read_text(encoding="utf-8"))
        uploaded = None
        if reference_image_path:
            uploaded = self._upload_comfy_image(reference_image_path)
        patched, meta = self.patch_comfy_workflow(
            workflow,
            positive=positive,
            negative=negative,
            width=width,
            height=height,
            steps=steps,
            cfg=cfg,
            seed=seed,
            reference_image_name=uploaded,
            identity_method=identity_method,
            reference_strength=reference_strength,
            checkpoint=self.checkpoint or None,
            style_lora=self.style_lora or None,
            style_lora_strength=self.style_lora_strength,
            character_lora=self.character_lora or None,
            character_lora_strength=self.character_lora_strength,
        )

        queued = requests.post(f"{self.base_url}/prompt", json={"prompt": patched}, timeout=60)
        queued.raise_for_status()
        prompt_id = queued.json()["prompt_id"]

        deadline = time.time() + self.timeout
        while time.time() < deadline:
            history = requests.get(f"{self.base_url}/history/{prompt_id}", timeout=30).json()
            if prompt_id in history:
                outputs = history[prompt_id].get("outputs", {})
                for node in outputs.values():
                    for image in node.get("images", []):
                        params = {
                            "filename": image["filename"],
                            "subfolder": image.get("subfolder", ""),
                            "type": image.get("type", "output"),
                        }
                        raw = requests.get(f"{self.base_url}/view", params=params, timeout=60)
                        raw.raise_for_status()
                        return {
                            "bytes": raw.content,
                            "seed": seed,
                            "meta": {**meta, "prompt_id": prompt_id},
                        }
                break
            time.sleep(2)
        raise TimeoutError("ComfyUI did not return an image before the timeout")

    def _upload_comfy_image(self, image_path: str) -> str:
        path = Path(image_path)
        if not path.exists():
            raise FileNotFoundError(path)
        with path.open("rb") as handle:
            response = requests.post(
                f"{self.base_url}/upload/image",
                files={"image": (path.name, handle, "image/png")},
                data={"type": "input", "overwrite": "true"},
                timeout=60,
            )
        response.raise_for_status()
        body = response.json()
        return str(body.get("name") or body.get("filename") or path.name)

    @staticmethod
    def _bypass_comfy_node(patched: Dict[str, Any], node_id: str) -> None:
        """Remove a LoraLoader and reconnect its downstream MODEL/CLIP links."""
        node = patched.get(node_id)
        if not isinstance(node, dict):
            return
        inputs = node.get("inputs", {})
        replacements: Dict[Any, Any] = {}
        for slot, key in ((0, "model"), (1, "clip")):
            link = inputs.get(key)
            if isinstance(link, list) and len(link) == 2:
                replacements[slot] = link
        for other in patched.values():
            if not isinstance(other, dict):
                continue
            other_inputs = other.get("inputs", {})
            if not isinstance(other_inputs, dict):
                continue
            for key, value in list(other_inputs.items()):
                if (
                    isinstance(value, list)
                    and len(value) == 2
                    and str(value[0]) == str(node_id)
                    and value[1] in replacements
                ):
                    other_inputs[key] = replacements[value[1]]
        patched.pop(node_id, None)

    def patch_comfy_workflow(
        self,
        workflow: Dict[str, Any],
        positive: str,
        negative: str,
        width: int,
        height: int,
        steps: int,
        cfg: float,
        seed: Optional[int],
        reference_image_name: Optional[str] = None,
        identity_method: str = "auto",
        reference_strength: float = 0.75,
        checkpoint: Optional[str] = None,
        style_lora: Optional[str] = None,
        style_lora_strength: float = 0.8,
        character_lora: Optional[str] = None,
        character_lora_strength: float = 0.8,
    ) -> tuple:
        """Patch prompts, size, seed, checkpoint, LoRA chain, LoadImage and identity.

        Returns ``(patched_workflow, meta)`` so the exact payload can be inspected
        in tests and logged in production.
        """
        style_lora = style_lora if style_lora is not None else (self.style_lora or None)
        character_lora = character_lora if character_lora is not None else (self.character_lora or None)
        patched = json.loads(json.dumps(workflow))
        nodes = {
            str(node_id): node
            for node_id, node in patched.items()
            if isinstance(node, dict)
        }

        def class_type(node: Dict[str, Any]) -> str:
            return str(node.get("class_type", "")).lower()

        classes = {node_id: class_type(node) for node_id, node in nodes.items()}

        checkpoint_nodes = [
            node_id for node_id, kind in classes.items()
            if kind in ("checkpointloadersimple", "unetloader")
        ]
        if checkpoint:
            for node_id in checkpoint_nodes:
                inputs = nodes[node_id].setdefault("inputs", {})
                key = "ckpt_name" if classes[node_id] == "checkpointloadersimple" else "unet_name"
                inputs[key] = checkpoint

        lora_specs = []
        if style_lora:
            lora_specs.append((str(style_lora), float(style_lora_strength)))
        if character_lora:
            lora_specs.append((str(character_lora), float(character_lora_strength)))
        lora_nodes = sorted(
            (node_id for node_id, kind in classes.items()
             if kind in ("loraloader", "loraloadermodelonly")),
            key=lambda item: (0, int(item)) if str(item).isdigit() else (1, str(item)),
        )
        if lora_specs and len(lora_nodes) < len(lora_specs):
            raise RuntimeError(
                "ComfyUI workflow needs one LoraLoader node per LoRA "
                f"({len(lora_specs)} requested, {len(lora_nodes)} found)."
            )
        for node_id, (lora_name, strength) in zip(lora_nodes, lora_specs):
            inputs = nodes[node_id].setdefault("inputs", {})
            inputs["lora_name"] = lora_name
            inputs["strength_model"] = strength
            inputs["strength_clip"] = strength
        for node_id in lora_nodes[len(lora_specs):]:
            self._bypass_comfy_node(patched, node_id)

        method = (identity_method or "auto").lower()
        if method == "auto":
            if any("pulid" in value for value in classes.values()):
                method = "pulid"
            elif any("ipadapter" in value or "faceid" in value for value in classes.values()):
                method = "ipadapter_faceid"
            elif any("controlnet" in value for value in classes.values()):
                method = "controlnet"
            elif self.identity_node and self.identity_node in classes:
                method = "custom"
            else:
                method = "prompt_only"

        load_nodes = [
            node_id for node_id, node in nodes.items()
            if class_type(node) == "loadimage"
        ]
        if reference_image_name:
            for node_id in load_nodes:
                nodes[node_id].setdefault("inputs", {})["image"] = reference_image_name

        identity_nodes: List[str] = []
        if reference_image_name and method != "prompt_only":
            image_keys = ("image", "reference_image", "pulid_image", "face_image", "ref_image")
            for node_id, node in nodes.items():
                kind = classes[node_id]
                inputs = node.get("inputs", {})
                has_image_input = isinstance(inputs, dict) and any(key in inputs for key in image_keys)
                candidate = (
                    (self.identity_node and node_id == self.identity_node)
                    or (method == "pulid" and "pulid" in kind)
                    or (method == "ipadapter_faceid" and ("ipadapter" in kind or "faceid" in kind))
                    or (method == "controlnet" and "controlnet" in kind)
                )
                if candidate and has_image_input:
                    identity_nodes.append(node_id)
            if not identity_nodes:
                raise RuntimeError(
                    f"ComfyUI workflow has no {method} identity node. Add PuLID, "
                    "IP-Adapter FaceID Plus v2 or ControlNet, or set IMAGE_IDENTITY_METHOD=prompt_only."
                )
            for node_id in identity_nodes:
                kind = classes[node_id]
                inputs = nodes[node_id].setdefault("inputs", {})
                image_key = next(
                    (key for key in ("image", "reference_image", "pulid_image", "face_image", "ref_image")
                     if key in inputs),
                    "image",
                )
                # IPAdapterAdvanced consumes an IMAGE link; LoadImage already got the upload.
                if not (kind == "ipadapteradvanced" and isinstance(inputs.get(image_key), list)):
                    inputs[image_key] = reference_image_name
                for weight_key in ("weight", "strength", "strength_model", "pulid_weight"):
                    if weight_key in inputs:
                        inputs[weight_key] = reference_strength

        ksampler_nodes: List[str] = []
        for node_id, node in nodes.items():
            inputs = node.get("inputs", {})
            if not isinstance(inputs, dict):
                continue
            kind = classes[node_id]
            if "text" in inputs and isinstance(inputs["text"], str):
                if "negative" in kind or inputs["text"].startswith("NEG"):
                    inputs["text"] = negative
                else:
                    inputs["text"] = positive
            if "width" in inputs and isinstance(inputs["width"], int):
                inputs["width"] = width
            if "height" in inputs and isinstance(inputs["height"], int):
                inputs["height"] = height
            if "steps" in inputs and isinstance(inputs["steps"], int):
                inputs["steps"] = steps
            if "cfg" in inputs and isinstance(inputs["cfg"], (int, float)):
                inputs["cfg"] = cfg
            if "ksampler" in kind or "sampler" in kind:
                ksampler_nodes.append(node_id)
                if "seed" in inputs:
                    inputs["seed"] = seed if seed is not None else inputs["seed"]
                elif "noise_seed" in inputs:
                    inputs["noise_seed"] = seed if seed is not None else inputs["noise_seed"]
                else:
                    inputs["seed"] = seed if seed is not None else 0

        meta = {
            "identity_method": method,
            "identity_nodes": identity_nodes,
            "load_image_nodes": load_nodes,
            "ksampler_nodes": ksampler_nodes,
            "reference_image": reference_image_name,
            "reference_strength": reference_strength,
            "seed": seed,
            "checkpoint": checkpoint,
            "loras": [
                {"name": name, "strength_model": strength, "strength_clip": strength}
                for name, strength in lora_specs
            ],
        }
        return patched, meta

    # ----------------------------------------------------------- diffusers GPU
    def _diffusers_device(self) -> str:
        if self.device in ("cuda", "cpu"):
            return self.device
        try:
            import torch
            return "cuda" if torch.cuda.is_available() else "cpu"
        except Exception:
            return "cpu"

    def _diffusers_size(self, width: int, height: int) -> tuple:
        """Generate inside SDXL's reliable window, then upscale to the print size."""
        ratio = width / max(1, height)
        cap = max(512, min(self.max_side, 2048))
        if ratio >= 1:
            gen_w = cap
            gen_h = int(round(gen_w / ratio))
        else:
            gen_h = cap
            gen_w = int(round(gen_h * ratio))
        gen_w = max(512, (gen_w // 64) * 64)
        gen_h = max(512, (gen_h // 64) * 64)
        return gen_w, gen_h

    @staticmethod
    def _ip_adapter_paths(adapter: str) -> tuple[str, str]:
        """Return the weight subfolder and the matching ViT-H encoder subfolder."""
        root = Path(adapter)
        if root.exists() and (root / "sdxl_models").is_dir():
            return "sdxl_models", "models/image_encoder"
        if root.exists():
            return "", "image_encoder"
        return "sdxl_models", "models/image_encoder"

    def _load_diffusers_pipeline(self):
        if self._pipe is not None:
            return self._pipe
        try:
            import torch
            if self.controlnet:
                from diffusers import ControlNetModel, StableDiffusionXLControlNetPipeline
            else:
                from diffusers import StableDiffusionXLPipeline
        except Exception as exc:  # noqa: BLE001 - actionable production error
            raise RuntimeError(
                "IMAGE_PROVIDER=diffusers needs torch, diffusers, transformers and accelerate"
            ) from exc

        device = self._diffusers_device()
        if device == "cpu" and self.require_gpu:
            raise RuntimeError("diffusers production requires CUDA, but no GPU is visible")
        dtype = torch.float16 if self.dtype in ("float16", "fp16", "half") else torch.float32
        load_kwargs: Dict[str, Any] = {"torch_dtype": dtype, "use_safetensors": True}
        if dtype == torch.float16:
            load_kwargs["variant"] = "fp16"
        load_kwargs.update(_hf_revision_kwargs(self.model, "HF_IMAGE_MODEL_REVISION"))
        if self.controlnet:
            controlnet = ControlNetModel.from_pretrained(
                self.controlnet,
                torch_dtype=dtype,
                **_hf_revision_kwargs(self.controlnet, "HF_CONTROLNET_REVISION"),
            )
            pipe = StableDiffusionXLControlNetPipeline.from_pretrained(
                self.model, controlnet=controlnet, **load_kwargs
            )
        else:
            pipe = StableDiffusionXLPipeline.from_pretrained(self.model, **load_kwargs)

        if self.ip_adapter:
            try:
                from transformers import CLIPImageProcessor, CLIPVisionModelWithProjection
            except Exception as exc:  # noqa: BLE001 - actionable production error
                raise RuntimeError(
                    "IP-Adapter needs transformers with CLIPVisionModelWithProjection"
                ) from exc
            adapter_subfolder, encoder_subfolder = self._ip_adapter_paths(self.ip_adapter)
            adapter_kwargs: Dict[str, Any] = {"image_encoder_folder": None}
            if adapter_subfolder:
                adapter_kwargs["subfolder"] = adapter_subfolder
            if self.ip_adapter_weights:
                adapter_kwargs["weight_name"] = self.ip_adapter_weights
            adapter_revision_kwargs = _hf_revision_kwargs(
                self.ip_adapter, "HF_IP_ADAPTER_REVISION"
            )
            adapter_kwargs.update(adapter_revision_kwargs)
            pipe.load_ip_adapter(self.ip_adapter, **adapter_kwargs)
            image_encoder = CLIPVisionModelWithProjection.from_pretrained(
                self.ip_adapter,
                subfolder=encoder_subfolder,
                torch_dtype=dtype,
                revision=adapter_revision_kwargs.get("revision"),
            )
            pipe.register_modules(
                image_encoder=image_encoder,
                feature_extractor=CLIPImageProcessor(),
            )
            pipe.set_ip_adapter_scale(self.ip_adapter_scale)
        for lora, revision_key in (
            (self.style_lora, "HF_STYLE_LORA_REVISION"),
            (self.character_lora, "HF_CHARACTER_LORA_REVISION"),
        ):
            if not lora:
                continue
            # Resolve revisions outside the optional-load handler: strict production
            # must fail closed rather than silently continue with a mutable LoRA ref.
            lora_kwargs = _lora_load_kwargs(lora, revision_key)
            try:
                pipe.load_lora_weights(lora, **lora_kwargs)
            except Exception as exc:  # noqa: BLE001 - a missing optional LoRA must not stop the sheet path
                print(f"diffusers LoRA skipped: {lora} ({type(exc).__name__}: {exc})", flush=True)
        if self.turbo_lora:
            turbo_kwargs = _lora_load_kwargs(
                self.turbo_lora,
                "HF_TURBO_LORA_REVISION",
                weight_name=self.turbo_weight_name or None,
            )
            try:
                pipe.load_lora_weights(self.turbo_lora, **turbo_kwargs)
                print(
                    f"diffusers turbo LoRA loaded: {self.turbo_lora} "
                    f"({self.turbo_steps} steps, cfg {self.turbo_cfg})",
                    flush=True,
                )
            except Exception as exc:  # noqa: BLE001 - a bad turbo LoRA must fail visibly
                raise RuntimeError(
                    f"IMAGE_TURBO_LORA could not be loaded: {type(exc).__name__}: {exc}"
                ) from exc

        if self.offload == "model" and device == "cuda":
            pipe.enable_model_cpu_offload()
        elif self.offload == "sequential" and device == "cuda":
            pipe.enable_sequential_cpu_offload()
        else:
            pipe.to(device)
        _enable_vae_slicing(pipe)
        pipe.set_progress_bar_config(disable=True)
        self._pipe = pipe
        return pipe

    @staticmethod
    def _apply_negative_space(image: Image.Image, quadrant: str) -> Image.Image:
        """Soften the reserved text area without painting a white box.

        A flat white rectangle leaks into ControlNet and produces the exact
        pasted-panel look the publication gate rejects. A blurred local copy of
        the same artwork keeps the page continuous while lowering detail.
        """
        if quadrant not in ("bottom_left", "bottom_right", "top_left", "top_right",
                            "top", "bottom", "left", "right"):
            return image
        width, height = image.size
        if quadrant in ("left", "right"):
            box_w, box_h = int(width * 0.42), int(height * 0.72)
        elif quadrant in ("top", "bottom"):
            box_w, box_h = int(width * 0.86), int(height * 0.28)
        else:
            box_w, box_h = int(width * 0.46), int(height * 0.28)
        left = 0 if quadrant in ("left", "bottom_left", "top_left") else width - box_w
        top = 0 if quadrant in ("top", "top_left", "top_right") else height - box_h
        box = (left, top, left + box_w, top + box_h)
        softened = image.crop(box).filter(ImageFilter.GaussianBlur(radius=max(2, min(box_w, box_h) // 12)))
        image.paste(softened, box)
        return image

    def _control_image(
        self,
        reference_image_path: Optional[str],
        width: int,
        height: int,
        quadrant: str = "",
        shot_spec: Optional[Dict[str, Any]] = None,
    ) -> Optional[Image.Image]:
        """Build a shot-specific spatial guide, never a character portrait.

        The old guide drew the same horizon, path and two trees for every page.
        That is why close-ups looked like portraits against a landscape and
        every spread repeated the same composition. This guide follows the shot
        plan: no horizon for close-ups, room geometry for interiors, and a tiny
        subject only when the shot is genuinely wide.
        """
        from PIL import ImageDraw

        width = max(64, int(width))
        height = max(64, int(height))
        spec = shot_spec or {}
        shot_type = str(spec.get("shot_type") or "wide")
        setting = str(spec.get("setting") or "").lower()
        interior = setting.startswith("interior") or shot_type == "close_up"
        box = spec.get("subject_mask")
        if not isinstance(box, list) or len(box) != 4:
            box = {
                "extreme_wide": (0.42, 0.58, 0.58, 0.82),
                "wide": (0.34, 0.46, 0.66, 0.86),
                "medium_full": (0.30, 0.30, 0.70, 0.90),
                "medium": (0.26, 0.20, 0.74, 0.86),
                "close_up": (0.18, 0.05, 0.82, 0.72),
            }.get(shot_type, (0.34, 0.46, 0.66, 0.86))
        x0, y0, x1, y1 = [max(0.0, min(1.0, float(value))) for value in box]
        if x1 <= x0 or y1 <= y0:
            x0, y0, x1, y1 = 0.34, 0.46, 0.66, 0.86

        canvas = Image.new("L", (width, height), 238)
        draw = ImageDraw.Draw(canvas)
        if shot_type == "close_up":
            # Soft depth bands, no landscape: face/shoulders fill the planned box.
            draw.rectangle((0, 0, width, int(height * 0.55)), fill=232)
            draw.rectangle((0, int(height * 0.55), width, height), fill=206)
            draw.ellipse(
                (width * 0.08, height * 0.10, width * 0.92, height * 0.92),
                fill=196,
            )
            draw.ellipse(
                (width * 0.20, height * 0.14, width * 0.80, height * 0.72),
                fill=150,
            )
        else:
            horizon = int(height * (0.58 if shot_type in ("wide", "extreme_wide") else 0.68))
            if interior:
                # Simple room box: back wall, floor, window of light.
                draw.rectangle((0, 0, width, horizon), fill=230)
                draw.rectangle((0, horizon, width, height), fill=190)
                draw.line((0, horizon, width, horizon), fill=90, width=max(2, width // 300))
                draw.rectangle(
                    (width * 0.66, height * 0.14, width * 0.88, height * 0.52),
                    outline=110, width=max(2, width // 260),
                )
                draw.line((width * 0.66, height * 0.14, width * 0.88, height * 0.52), fill=150, width=2)
                draw.line((width * 0.88, height * 0.14, width * 0.66, height * 0.52), fill=150, width=2)
            else:
                draw.rectangle((0, 0, width, horizon), fill=236)
                draw.rectangle((0, horizon, width, height), fill=180)
                draw.line((0, horizon, width, horizon), fill=75, width=max(2, width // 320))
                draw.polygon(
                    [(0, horizon), (width * 0.20, horizon - height * 0.10),
                     (width * 0.40, horizon - height * 0.03), (width * 0.55, horizon)],
                    fill=214,
                )
                draw.polygon(
                    [(width * 0.52, horizon), (width * 0.74, horizon - height * 0.08),
                     (width * 0.92, horizon - height * 0.02), (width, horizon)],
                    fill=206,
                )
                if shot_type != "extreme_wide":
                    for fx, top in ((0.08, 0.30), (0.92, 0.26)):
                        trunk = max(2, width // 220)
                        draw.line((width * fx, horizon, width * fx, height * top), fill=60, width=trunk)
                draw.line(
                    (width * 0.12, height * 0.94, width * 0.48, horizon + height * 0.04),
                    fill=120, width=max(2, width // 260),
                )
                draw.line(
                    (width * 0.52, horizon + height * 0.04, width * 0.88, height * 0.94),
                    fill=120, width=max(2, width // 260),
                )
            cx = (x0 + x1) * 0.5 * width
            head_r = max(width * 0.018, (x1 - x0) * width * (0.16 if shot_type in ("wide", "extreme_wide") else 0.22))
            head_top = y0 * height + head_r * 0.4
            body_top = head_top + head_r * 1.4
            body_bottom = y1 * height
            body_half = max(head_r * 0.75, (x1 - x0) * width * 0.24)
            draw.ellipse((cx - head_r, head_top, cx + head_r, head_top + 2 * head_r),
                         outline=35, width=max(2, width // 300))
            draw.rounded_rectangle((cx - body_half, body_top, cx + body_half, body_bottom),
                                   radius=max(4, int(body_half * 0.45)), outline=35,
                                   width=max(2, width // 280))
            draw.ellipse((cx - body_half * 1.5, body_bottom - height * 0.010,
                          cx + body_half * 1.5, body_bottom + height * 0.010), fill=125)

        zone = quadrant or str(spec.get("negative_space_zone", "") or "")
        reserve = {
            "top": (0, 0, width, int(height * 0.22)),
            "bottom": (0, int(height * 0.78), width, height),
            "left": (0, 0, int(width * 0.34), height),
            "right": (int(width * 0.66), 0, width, height),
            "top_left": (0, 0, int(width * 0.36), int(height * 0.28)),
            "top_right": (int(width * 0.64), 0, width, int(height * 0.28)),
            "bottom_left": (0, int(height * 0.72), int(width * 0.36), height),
            "bottom_right": (int(width * 0.64), int(height * 0.72), width, height),
        }.get(zone)
        if reserve:
            draw.rectangle(reserve, fill=255)
        return ImageOps.autocontrast(canvas).convert("RGB")

    def _ip_adapter_kwargs(
        self, reference_image_path: Optional[str], scale: Optional[float] = None
    ) -> tuple[Dict[str, Any], Optional[float]]:
        if not self.ip_adapter:
            return {}, None
        effective = self.ip_adapter_scale if scale is None else float(scale)
        if reference_image_path:
            with Image.open(reference_image_path) as handle:
                return {"ip_adapter_image": handle.convert("RGB")}, effective
        return {"ip_adapter_image": Image.new("RGB", (224, 224), (127, 127, 127))}, 0.0

    @staticmethod
    def _subject_mask(box: List[float], width: int, height: int) -> Image.Image:
        """Build a soft rectangular IP-Adapter mask from a normalised shot box."""
        x0, y0, x1, y1 = [float(value) for value in box]
        mask = Image.new("L", (width, height), 0)
        from PIL import ImageDraw

        draw = ImageDraw.Draw(mask)
        draw.rectangle(
            (
                int(x0 * width), int(y0 * height),
                int(x1 * width), int(y1 * height),
            ),
            fill=255,
        )
        return mask.filter(ImageFilter.GaussianBlur(radius=max(1, width // 160)))

    def _ip_adapter_masks(
        self,
        shot_spec: Optional[Dict[str, Any]],
        width: int,
        height: int,
    ) -> Optional[Any]:
        if not shot_spec or not self.ip_adapter:
            return None
        box = shot_spec.get("subject_mask")
        if not isinstance(box, list) or len(box) != 4:
            return None
        try:
            from diffusers.image_processor import IPAdapterMaskProcessor
        except Exception:
            return None
        mask = self._subject_mask(box, width, height)
        try:
            processor = IPAdapterMaskProcessor()
            return processor.preprocess([mask])
        except Exception:
            return None

    def _diffusers(
        self,
        positive: str,
        negative: str,
        width: int,
        height: int,
        steps: int,
        cfg: float,
        seed: Optional[int],
        reference_image_path: Optional[str] = None,
        negative_space_quadrant: str = "",
        ip_adapter_scale: Optional[float] = None,
        shot_spec: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        try:
            import torch
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError("IMAGE_PROVIDER=diffusers needs torch") from exc
        if reference_image_path and not self.ip_adapter:
            raise RuntimeError(
                "diffusers identity reference requires IMAGE_IP_ADAPTER and IMAGE_IP_ADAPTER_WEIGHTS"
            )

        pipe = self._load_diffusers_pipeline()
        gen_w, gen_h = self._diffusers_size(width, height)
        device = self._diffusers_device()
        generator = torch.Generator(device=device).manual_seed(int(seed or 0))
        kwargs: Dict[str, Any] = {
            "prompt": positive,
            "negative_prompt": negative,
            "width": gen_w,
            "height": gen_h,
            "num_inference_steps": int(steps),
            "guidance_scale": float(cfg),
            "generator": generator,
        }
        adapter_kwargs, adapter_scale = self._ip_adapter_kwargs(
            reference_image_path, ip_adapter_scale
        )
        kwargs.update(adapter_kwargs)
        masks = self._ip_adapter_masks(shot_spec, gen_w, gen_h)
        if masks is not None:
            kwargs["ip_adapter_masks"] = masks
        if adapter_scale is not None:
            pipe.set_ip_adapter_scale(adapter_scale)
        if self.controlnet:
            control_image = self._control_image(
                reference_image_path, gen_w, gen_h, negative_space_quadrant, shot_spec
            )
            if control_image is None:
                control_image = Image.new("RGB", (gen_w, gen_h), "white")
            kwargs["image"] = control_image
            kwargs["controlnet_conditioning_scale"] = self.controlnet_weight
            kwargs["control_guidance_start"] = self.controlnet_start
            kwargs["control_guidance_end"] = self.controlnet_end

        try:
            image = pipe(**kwargs).images[0]
        except TypeError:
            kwargs.pop("ip_adapter_image", None)
            kwargs.pop("ip_adapter_masks", None)
            image = pipe(**kwargs).images[0]

        buffer = io.BytesIO()
        image.save(buffer, format="PNG", dpi=(300, 300))
        return {
            "bytes": buffer.getvalue(),
            "seed": seed,
            "meta": {
                "generated_width": gen_w,
                "generated_height": gen_h,
                "ip_adapter": self.ip_adapter_weights or self.ip_adapter or None,
                "ip_adapter_scale": adapter_scale if adapter_scale is not None else self.ip_adapter_scale,
                "ip_adapter_masked": bool(masks is not None),
                "shot_type": (shot_spec or {}).get("shot_type"),
                "subject_mask": (shot_spec or {}).get("subject_mask"),
                "controlnet": self.controlnet or None,
                "controlnet_type": self.controlnet_type if self.controlnet else None,
                "turbo_lora": self.turbo_lora or None,
                "steps": int(steps),
                "cfg_scale": float(cfg),
                "device": device,
            },
        }

    def _replicate(self, positive, negative, width, height, steps, cfg, seed) -> Dict[str, Any]:
        response = requests.post(
            "https://api.replicate.com/v1/predictions",
            headers={"Authorization": f"Token {self.api_key}", "Content-Type": "application/json"},
            json={
                "version": self.model,
                "input": {
                    "prompt": positive,
                    "negative_prompt": negative,
                    "width": width,
                    "height": height,
                    "num_inference_steps": steps,
                    "guidance_scale": cfg,
                    "seed": seed,
                },
            },
            timeout=60,
        )
        response.raise_for_status()
        prediction = response.json()
        deadline = time.time() + self.timeout
        while time.time() < deadline:
            current = requests.get(
                prediction["urls"]["get"],
                headers={"Authorization": f"Token {self.api_key}"},
                timeout=30,
            ).json()
            if current["status"] == "succeeded":
                url = current["output"][0] if isinstance(current["output"], list) else current["output"]
                image = requests.get(url, timeout=120).content
                return {"bytes": image, "seed": seed, "meta": {"id": current.get("id")}}
            if current["status"] in ("failed", "canceled"):
                raise RuntimeError(f"replicate failed: {current.get('error')}")
            time.sleep(3)
        raise TimeoutError("replicate prediction timed out")

    def _fal(self, positive, negative, width, height, steps, seed) -> Dict[str, Any]:
        response = requests.post(
            f"https://fal.run/{self.model}",
            headers={"Authorization": f"Key {self.api_key}", "Content-Type": "application/json"},
            json={
                "prompt": positive,
                "negative_prompt": negative,
                "image_size": {"width": width, "height": height},
                "num_inference_steps": steps,
                "seed": seed,
            },
            timeout=self.timeout,
        )
        response.raise_for_status()
        body = response.json()
        url = body["images"][0]["url"]
        return {"bytes": requests.get(url, timeout=120).content, "seed": body.get("seed", seed), "meta": {}}

    def _huggingface(self, positive, negative, width, height, steps, cfg, seed) -> Dict[str, Any]:
        """Hugging Face Inference Providers (router first, legacy api-inference as fallback)."""
        payload = {
            "inputs": positive,
            "parameters": {
                "negative_prompt": negative,
                "width": width,
                "height": height,
                "num_inference_steps": steps,
                "guidance_scale": cfg,
                "seed": seed,
            },
        }
        headers = {"Authorization": f"Bearer {self.api_key}", "Accept": "image/png"}
        urls = [
            f"https://router.huggingface.co/hf-inference/models/{self.model}",
            f"https://api-inference.huggingface.co/models/{self.model}",
        ]
        last_error = None
        for url in urls:
            try:
                response = requests.post(url, headers=headers, json=payload, timeout=self.timeout)
                content_type = response.headers.get("content-type", "")
                if response.status_code == 200 and not content_type.startswith("application/json"):
                    return {"bytes": response.content, "seed": seed,
                            "meta": {"endpoint": url.split("/models/")[0], "model": self.model}}
                if response.status_code in (401, 403):
                    raise RuntimeError("Hugging Face rejected the token (check HF_TOKEN and model access)")
                last_error = f"{response.status_code}: {response.text[:200]}"
            except Exception as exc:  # try the next endpoint
                last_error = str(exc)
        raise RuntimeError(f"huggingface image generation failed ({last_error})")

    def _openai(self, positive, width, height) -> Dict[str, Any]:
        size = self._openai_size(width, height)
        response = requests.post(
            "https://api.openai.com/v1/images/generations",
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            json={"model": self.model or "gpt-image-1", "prompt": positive, "size": size, "n": 1},
            timeout=self.timeout,
        )
        response.raise_for_status()
        body = response.json()
        item = body["data"][0]
        if item.get("b64_json"):
            payload = base64.b64decode(item["b64_json"])
        else:
            payload = requests.get(item["url"], timeout=120).content
        return {"bytes": payload, "seed": None, "meta": {"size": size}}

    @staticmethod
    def _openai_size(width: int, height: int) -> str:
        ratio = width / max(1, height)
        if ratio < 0.85:
            return "1024x1536"
        if ratio > 1.15:
            return "1536x1024"
        return "1024x1024"
