"""Phase 7 — commercial SDXL policy, LoRA chaining, and hero LoRA training."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from app.services.image_engine_service import (
    ImageEngineService,
    ModelPolicyError,
    SDXLStorybookPolicy,
)
from app.services.image_prompt_compiler import ImagePromptCompiler
from app.services.lora_trainer_service import (
    LoraTrainerService,
    compute_total_steps,
    plan_epochs,
)

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "assets" / "workflows" / "sdxl_storybook_api.json"


class _FakeResponse:
    def __init__(self, payload=None, content: bytes = b"") -> None:
        self._payload = payload or {}
        self.content = content

    def raise_for_status(self) -> None:
        return None

    def json(self):
        return self._payload


def _write_hero_images(folder: Path, count: int = 15) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    shots = ("close", "medium", "full")
    for index in range(count):
        image = Image.new("RGB", (1200, 900), (30 + index * 4, 80, 120))
        draw = ImageDraw.Draw(image)
        for x in range(0, 1200, 30):
            draw.line([(x, 0), (x + 180, 900)], fill=(200 - index * 2, 120 + index * 3, 80), width=6)
        draw.ellipse(
            [300 + index, 200 + index, 700 + index, 600 + index],
            fill=(240, 200, 100),
            outline=(20, 20, 20),
            width=8,
        )
        image.save(folder / f"{shots[index % 3]}_{index:02d}.png")


def _book() -> dict:
    return {
        "title": "Luna and the Lantern Forest",
        "brief": {
            "style_bible": {
                "palette": ["#7AAE72", "#D9E7AD", "#F5D58C", "#2E4A3A"],
                "line": "soft ink linework",
                "texture": "watercolour paper",
                "faces": "round, expressive faces",
            }
        },
        "characters": [
            {
                "name": "Luna",
                "role": "young explorer",
                "consistency_token": "[luna_ref: soft oval face, curly brown hair]",
                "hair": "curly brown",
            }
        ],
        "pages": [
            {"page": 1, "scene": "Luna lifts the lantern in the rain.", "beat": "opening"},
            {"page": 2, "scene": "Pip circles the old oak.", "beat": "discovery"},
        ],
    }


def _write_lora(path: Path, metadata: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fake-safetensors")
    path.with_suffix(".metadata.json").write_text(
        json.dumps(metadata), encoding="utf-8"
    )


def test_strict_policy_rejects_restricted_and_photoreal_models():
    policy = SDXLStorybookPolicy()
    assert policy.assess("sd_xl_base_1.0.safetensors").allowed
    assert policy.assess("storybook-sdxl-v1.safetensors").allowed

    for model in ("SDXL-Turbo", "FLUX.1-dev", "FLUX.2-dev", "Juggernaut-XL", "RealVisXL_V5"):
        with pytest.raises(ModelPolicyError):
            policy.enforce(model, strict=True)

    decision = policy.enforce("Juggernaut-XL", strict=True, allow_photoreal=True)
    assert decision.allowed
    assert decision.category == "photoreal-opt-in"


def test_comfyui_template_has_sdxl_ipadapter_controlnet_and_lora_chain():
    workflow = json.loads(WORKFLOW.read_text(encoding="utf-8"))
    classes = {node["class_type"] for node in workflow.values()}
    assert "CheckpointLoaderSimple" in classes
    assert "IPAdapterAdvanced" in classes
    assert "ControlNetApplyAdvanced" in classes
    assert [node["class_type"] for node in workflow.values()].count("LoraLoader") == 2
    assert workflow["11"]["inputs"]["model"] == ["10", 0]
    assert workflow["11"]["inputs"]["clip"] == ["10", 1]
    assert workflow["4"]["inputs"]["clip"] == ["11", 1]


def test_lora_chain_and_metadata_trigger_words(tmp_path):
    style = tmp_path / "style_storybook.safetensors"
    character = tmp_path / "luna_hero.safetensors"
    _write_lora(style, {"trigger_words": ["storybook_style"], "recommended_strength": 0.78})
    _write_lora(character, {"trigger_words": ["luna_hero"], "recommended_strength": 0.82})

    engine = ImageEngineService()
    engine.configure_loras(style_lora=str(style), character_lora=str(character))
    assert engine.style_lora_strength == pytest.approx(0.78)
    assert engine.character_lora_strength == pytest.approx(0.82)
    assert engine.trigger_words == ["storybook_style", "luna_hero"]

    workflow = json.loads(WORKFLOW.read_text(encoding="utf-8"))
    patched, meta = engine.patch_comfy_workflow(
        workflow,
        positive="POS",
        negative="NEG",
        width=1024,
        height=1536,
        steps=32,
        cfg=5.5,
        seed=42,
    )
    assert patched["10"]["inputs"]["lora_name"] == str(style)
    assert patched["11"]["inputs"]["lora_name"] == str(character)
    assert patched["11"]["inputs"]["model"] == ["10", 0]
    assert patched["4"]["inputs"]["clip"] == ["11", 1]
    assert [item["name"] for item in meta["loras"]] == [str(style), str(character)]

    compiled = ImagePromptCompiler().compile(
        {"title": "Page 1", "summary": "Luna lifts the lantern."},
        {"line": "soft ink"},
        _book()["characters"],
        trigger_words=engine.trigger_words,
    )
    assert "storybook_style" in compiled.positive
    assert "luna_hero" in compiled.positive
    assert compiled.trigger_words == ["storybook_style", "luna_hero"]


def test_character_lora_can_be_bypassed_when_not_trained(tmp_path):
    style = tmp_path / "style_storybook.safetensors"
    _write_lora(style, {"trigger_words": ["storybook_style"]})
    engine = ImageEngineService()
    engine.configure_loras(style_lora=str(style), character_lora="")
    workflow = json.loads(WORKFLOW.read_text(encoding="utf-8"))
    patched, meta = engine.patch_comfy_workflow(
        workflow, "POS", "NEG", 1024, 1536, 32, 5.5, 42
    )
    assert "11" not in patched
    assert patched["4"]["inputs"]["clip"] == ["10", 1]
    assert len(meta["loras"]) == 1


def test_prepare_dataset_and_kohya_steps(tmp_path):
    images = tmp_path / "images"
    _write_hero_images(images, count=15)
    service = LoraTrainerService()
    report = service.prepare_dataset(
        str(images),
        str(tmp_path / "package"),
        trigger_token="luna_hero",
        character_name="Luna",
        repeats=10,
    )
    assert report.accepted == 15
    assert report.duplicates == 0
    assert set(report.shots) >= {"close-up", "medium"}
    files = list(Path(report.concept_dir).glob("*.png"))
    assert len(files) == 15
    for path in files:
        assert Image.open(path).size == (1024, 1024)
        assert "luna_hero" in path.with_suffix(".txt").read_text(encoding="utf-8")

    assert compute_total_steps(15, 10, 10, 1) == 1500
    assert plan_epochs(15, 10, batch_size=1, target_steps=1500) == 10

    package = service.prepare_training_package(
        str(images),
        str(tmp_path / "package"),
        trigger_token="luna_hero",
        character_name="Luna",
        repeats=10,
    )
    assert package["total_steps"] == 1500
    config = Path(package["config_path"]).read_text(encoding="utf-8")
    assert "AdamW8bit" in config
    assert "network_dim = 32" in config
    assert "total_steps = 1500" in config
    assert "sdxl_train_network.py" in package["command"]


def test_trainer_cli_prepare_only(tmp_path):
    images = tmp_path / "images"
    _write_hero_images(images, count=15)
    result = subprocess.run(
        [
            sys.executable, "scripts/train_character_lora.py",
            "--images", str(images),
            "--character", "Luna",
            "--out", str(tmp_path / "package"),
            "--prepare-only",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert (tmp_path / "package" / "train_config.toml").exists()
    assert (tmp_path / "package" / "train_command.txt").exists()
    assert "sdxl_train_network.py" in result.stdout


def test_generate_scenes_passes_character_lora_and_triggers(tmp_path):
    book_path = tmp_path / "book.json"
    book_path.write_text(json.dumps(_book()), encoding="utf-8")
    style = tmp_path / "style_storybook.safetensors"
    character = tmp_path / "luna_hero.safetensors"
    _write_lora(style, {"trigger_words": ["storybook_style"]})
    _write_lora(character, {"trigger_words": ["luna_hero"]})
    out = tmp_path / "prompts.json"
    result = subprocess.run(
        [
            sys.executable, "scripts/generate_scenes.py",
            "--book", str(book_path),
            "--out", str(out),
            "--style-lora", str(style),
            "--character-lora", str(character),
            "--lora-dir", str(tmp_path),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={**os.environ, "STRICT_PRODUCTION": "false"},
        timeout=120,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["loras"]["style_lora"] == str(style)
    assert data["loras"]["character_lora"] == str(character)
    assert "storybook_style" in data["items"][0]["spec"]["positive"]
    assert "luna_hero" in data["items"][0]["spec"]["positive"]


def test_comfyui_template_execution_keeps_reference_links(tmp_path, monkeypatch):
    reference = tmp_path / "reference_sheet.png"
    Image.new("RGB", (64, 64), "white").save(reference)
    calls = []

    def fake_post(url, **kwargs):
        calls.append(("POST", url, kwargs))
        if url.endswith("/upload/image"):
            return _FakeResponse({"name": "uploaded.png"})
        if url.endswith("/prompt"):
            return _FakeResponse({"prompt_id": "p7"})
        raise AssertionError(url)

    def fake_get(url, **kwargs):
        calls.append(("GET", url, kwargs))
        if "/history/" in url:
            return _FakeResponse({"p7": {"outputs": {"9": {"images": [{"filename": "out.png"}]}}}})
        if "/view" in url:
            return _FakeResponse(content=b"png")
        raise AssertionError(url)

    monkeypatch.setattr("app.services.image_engine_service.requests.post", fake_post)
    monkeypatch.setattr("app.services.image_engine_service.requests.get", fake_get)
    engine = ImageEngineService()
    engine.provider = "comfyui"
    engine.base_url = "http://comfy.local"
    engine.workflow = str(WORKFLOW)
    engine.style_lora = "style.safetensors"
    engine.character_lora = "luna_hero.safetensors"
    engine.timeout = 2
    result = engine._comfyui(
        "POS", "NEG", 1024, 1536, 32, 5.5, 42,
        reference_image_path=str(reference), identity_method="auto",
    )
    assert result["bytes"] == b"png"
    payload = next(call[2]["json"]["prompt"] for call in calls if call[1].endswith("/prompt"))
    assert payload["20"]["inputs"]["image"] == "uploaded.png"
    assert payload["23"]["inputs"]["image"] == ["20", 0]
    assert payload["25"]["inputs"]["image"] == ["20", 0]
    assert payload["10"]["inputs"]["lora_name"] == "style.safetensors"
    assert payload["11"]["inputs"]["lora_name"] == "luna_hero.safetensors"
    assert payload["7"]["inputs"]["seed"] == 42
