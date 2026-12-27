"""Phase 3 — identity lock, real quality gates, and strict placeholder policy."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from app.services.art_pipeline_service import ArtPipelineService
from app.services.character_reference_service import CharacterReferenceService
from app.services.image_engine_service import (
    GenerationResult,
    ImageEngineService,
    _enable_vae_slicing,
)
from app.services.image_prompt_compiler import ImagePromptCompiler
from app.services.placeholder_art_service import PlaceholderArtService
from app.services.quality_service import QualityService
from app.services.scene_alignment_service import SceneAlignmentService

ROOT = Path(__file__).resolve().parents[1]
PALETTE = ["#F4E0C0", "#2F4858", "#D9A441", "#7A4E2D"]


def _write_art(path: Path, size=(1800, 2700), palette=PALETTE, offset: int = 0) -> str:
    image = Image.new("RGB", size, palette[0])
    draw = ImageDraw.Draw(image)
    for i in range(0, size[0], 40):
        draw.line([(i, 0), (i + 300 + offset, size[1])], fill=palette[1], width=8)
        draw.ellipse(
            [i % 1200, 300 + (i + offset) % 900, i % 1200 + 220, 520 + (i + offset) % 900],
            fill=palette[2],
            outline=palette[3],
            width=4,
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path)
    return str(path)


def _book() -> dict:
    return {
        "title": "Luna and the Lantern Forest",
        "brief": {
            "style_bible": {
                "palette": PALETTE,
                "line": "soft ink linework",
                "texture": "watercolour paper",
                "faces": "round, expressive faces",
            }
        },
        "characters": [
            {
                "name": "Luna",
                "role": "young explorer",
                "consistency_token": "[luna_ref: soft oval face, curly brown hair, forest green dress]",
                "hair": "curly brown",
                "outfit": "forest green dress",
            },
            {
                "name": "Pip",
                "role": "lantern spirit companion",
                "consistency_token": "[pip_ref: amber glow, translucent wings]",
                "species": "lantern spirit",
            },
        ],
        "pages": [
            {"page": 1, "scene": "Luna lifts the lantern in the rain.", "beat": "opening"},
            {"page": 2, "scene": "Pip circles the old oak.", "beat": "discovery"},
        ],
    }


# --------------------------------------------------------------- character flow
def test_scene_probe_may_compile_with_pending_human_references_only_for_selected_pages(tmp_path):
    book_path = tmp_path / "book.json"
    book_path.write_text(json.dumps(_book()), encoding="utf-8")
    sheet = Path(_write_art(tmp_path / "reference_sheet.png", size=(640, 800)))
    manifest = tmp_path / "reference_manifest.json"
    manifest.write_text(
        json.dumps({
            "approved": False,
            "approval": {
                "status": "pending_human_review",
                "checks": {
                    "all_characters": True,
                    "close_medium_full": True,
                    "sheet": True,
                },
            },
            "characters": [
                {
                    "name": "Luna",
                    "slug": "luna",
                    "passed": True,
                    "images": {
                        view: [{"path": str(sheet), "passed": True}]
                        for view in ("close", "medium", "full")
                    },
                }
            ],
            "sheet": {
                "path": str(sheet),
                "quality": {"passed": True},
            },
        }),
        encoding="utf-8",
    )
    output = tmp_path / "probe" / "scene_prompts.json"
    art_dir = tmp_path / "probe" / "art"

    base = [
        sys.executable,
        "scripts/generate_scenes.py",
        "--book", str(book_path),
        "--reference-manifest", str(manifest),
        "--out", str(output),
        "--art-dir", str(art_dir),
        "--max-spreads", "13",
    ]
    env = {**os.environ, "STRICT_PRODUCTION": "false"}

    rejected = subprocess.run(
        base,
        cwd=ROOT,
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    assert rejected.returncode == 2
    assert "reference manifest is not approved" in rejected.stdout

    allowed = subprocess.run(
        base + ["--allow-pending-reference-for-probe", "--only-page", "1"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    assert allowed.returncode == 0, allowed.stderr + allowed.stdout
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["reference_manifest"] == str(manifest)
    assert payload["provider"]["available"] is False

    no_page_limit = subprocess.run(
        base + ["--allow-pending-reference-for-probe"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    assert no_page_limit.returncode == 2
    assert "requires --only-page and cannot render covers" in no_page_limit.stdout


def test_generate_scenes_script_passes_characters_tokens_and_seed(tmp_path):
    book_path = tmp_path / "book.json"
    book_path.write_text(json.dumps(_book()), encoding="utf-8")
    out_path = tmp_path / "scene_prompts.json"
    reference = tmp_path / "reference_sheet.png"

    result = subprocess.run(
        [
            sys.executable,
            "scripts/generate_scenes.py",
            "--book", str(book_path),
            "--out", str(out_path),
            "--reference-sheet", str(reference),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={**os.environ, "STRICT_PRODUCTION": "false"},
        timeout=120,
    )
    assert result.returncode == 0, result.stderr + result.stdout

    data = json.loads(out_path.read_text(encoding="utf-8"))
    assert len(data["characters"]) == 2
    first = data["items"][0]
    positive = first["spec"]["positive"]
    assert "luna_ref" in positive
    assert "pip_ref" not in positive, "a Fable/Pip-only scene must not inherit Luna's reference"
    assert "curly brown" in positive and "forest green dress" in positive
    assert first["spec"]["seed"] == 1001
    assert first["spec"]["reference_image_path"] == str(reference)
    assert first["seed"] == 1001

    second = data["items"][1]
    second_positive = second["spec"]["positive"]
    assert "pip_ref" in second_positive
    assert "luna_ref" not in second_positive


class _ReferenceEngine(ImageEngineService):
    def __init__(self) -> None:
        super().__init__()
        self.provider = "fake"
        self.model = "fake-storybook"

    @property
    def available(self) -> bool:
        return True

    @property
    def trigger_words(self):
        return []

    def status(self):
        return {"provider": "fake", "available": True, "model": self.model}

    def generate(
        self,
        prompt,
        output_path,
        seed=None,
        steps=32,
        cfg_scale=5.5,
        reference_image_path=None,
        identity_method=None,
        reference_strength=None,
        ip_adapter_scale=None,
    ):
        width = int(prompt.get("width_px", 1024))
        height = int(prompt.get("height_px", 1536))
        _write_art(Path(output_path), size=(width, height), offset=int(seed or 0) % 97)
        return GenerationResult(
            path=str(output_path),
            provider="fake",
            model=self.model,
            width=width,
            height=height,
            seed=seed,
            elapsed_s=0.0,
            meta={"fake": True},
        )


def test_unavailable_image_provider_is_a_blocked_reference_gate(tmp_path):
    class UnavailableEngine(_ReferenceEngine):
        @property
        def available(self) -> bool:
            return False

    service = CharacterReferenceService(engine=UnavailableEngine(), strict=False)
    manifest = service.generate(
        _book(),
        str(tmp_path / "references"),
        approve=True,
        copy_to_training=True,
    )

    assert manifest["approved"] is False
    assert manifest["approval"]["status"] == "blocked_quality_gate"
    assert manifest["approval"]["approved_by"] is None
    assert manifest["training_copy_requested"] is True


def test_reference_pack_requires_human_approval_and_records_all_views(tmp_path, monkeypatch):
    training_root = tmp_path / "training"
    monkeypatch.setattr(
        "app.services.character_reference_service.TRAINING_ROOT", training_root
    )
    service = CharacterReferenceService(engine=_ReferenceEngine(), strict=False)
    manifest_path = tmp_path / "references" / "reference_manifest.json"
    manifest = service.generate(
        _book(),
        str(manifest_path.parent),
        approve=True,
        copy_to_training=True,
        max_retries=1,
        seed_base=7000,
    )
    assert manifest["approved"] is False
    assert manifest["approval"]["status"] == "pending_human_review"
    assert manifest["approval"]["approved_by"] is None
    assert len(manifest["characters"]) == 2
    for character in manifest["characters"]:
        assert character["passed"] is True
        assert {view: len(entries) for view, entries in character["images"].items()} == {
            "close": 4,
            "medium": 4,
            "full": 4,
        }
    assert Path(manifest["sheet"]["path"]).exists()
    assert manifest["sheet"]["quality"]["passed"] is True
    assert not training_root.exists(), "unreviewed images must not enter the training set"

    approved = service.approve_manifest(
        str(manifest_path),
        approved_by="human-reviewer",
        confirm_visual_review=True,
        copy_to_training=True,
    )
    assert list(training_root.rglob("*.png"))
    assert approved["approved"] is True
    assert approved["approval"]["status"] == "approved"
    assert approved["approval"]["approved_by"] == "human-reviewer"
    assert approved["approval"]["asset_fingerprint"]
    assert approved["approval"]["method"] == "human_review"
    assert Path(manifest_path).exists()


def test_reference_approval_requires_explicit_visual_confirmation(tmp_path):
    manifest_path = tmp_path / "reference_manifest.json"
    manifest_path.write_text(
        json.dumps({"approved": False, "characters": [], "sheet": {}}),
        encoding="utf-8",
    )
    service = CharacterReferenceService(engine=_ReferenceEngine(), strict=False)
    with pytest.raises(ValueError, match="explicit visual review confirmation"):
        service.approve_manifest(
            str(manifest_path), approved_by="human-reviewer"
        )


def test_reference_approval_rejects_missing_reviewer_identity(tmp_path):
    manifest_path = tmp_path / "reference_manifest.json"
    manifest_path.write_text(
        json.dumps({"approved": False, "characters": [], "sheet": {}}),
        encoding="utf-8",
    )
    service = CharacterReferenceService(engine=_ReferenceEngine(), strict=False)
    with pytest.raises(ValueError, match="reviewer identity is required"):
        service.approve_manifest(str(manifest_path), approved_by="  ")


def test_compiler_keeps_all_character_tokens_when_clipping():
    compiler = ImagePromptCompiler()
    compiled = compiler.compile(
        {"title": "Page 3", "summary": "Luna and Pip cross the bridge.", "camera": "wide_shot"},
        {"line": "soft ink", "palette": PALETTE},
        _book()["characters"],
        engine="sdxl",
        width_px=1871,
        height_px=2771,
        reference_image_path="reference_sheet.png",
        seed=1003,
    )
    assert "luna_ref" in compiled.positive and "pip_ref" in compiled.positive
    assert compiled.reference_image_path == "reference_sheet.png"
    assert compiled.seed == 1003
    assert compiled.tokens_estimate <= 80


# ------------------------------------------------------------------ ComfyUI API
class _FakeResponse:
    def __init__(self, payload=None, content: bytes = b"") -> None:
        self._payload = payload or {}
        self.content = content

    def raise_for_status(self) -> None:
        return None

    def json(self):
        return self._payload


def _comfy_workflow(identity_class: str = "IPAdapterFaceID") -> dict:
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": "old_reference.png"}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "NEG old"}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "old positive"}},
        "4": {"class_type": identity_class, "inputs": {"image": ["1", 0], "weight": 0.5}},
        "5": {"class_type": "KSampler", "inputs": {"seed": 1, "steps": 20, "cfg": 7, "width": 512, "height": 512}},
    }


def test_comfyui_uploads_reference_and_patches_loadimage_ksampler(tmp_path, monkeypatch):
    reference = tmp_path / "reference_sheet.png"
    _write_art(reference, size=(512, 512))
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_comfy_workflow()), encoding="utf-8")

    calls = []

    def fake_post(url, **kwargs):
        calls.append(("POST", url, kwargs))
        if url.endswith("/upload/image"):
            assert kwargs["files"]["image"][0] == "reference_sheet.png"
            return _FakeResponse({"name": "uploaded_reference.png"})
        if url.endswith("/prompt"):
            return _FakeResponse({"prompt_id": "prompt-1"})
        raise AssertionError(f"unexpected POST {url}")

    def fake_get(url, **kwargs):
        calls.append(("GET", url, kwargs))
        if "/history/" in url:
            return _FakeResponse({"prompt-1": {"outputs": {"5": {"images": [{"filename": "scene.png"}]}}}})
        if "/view" in url:
            return _FakeResponse(content=b"png-bytes")
        raise AssertionError(f"unexpected GET {url}")

    monkeypatch.setattr("app.services.image_engine_service.requests.post", fake_post)
    monkeypatch.setattr("app.services.image_engine_service.requests.get", fake_get)

    engine = ImageEngineService()
    engine.provider = "comfyui"
    engine.base_url = "http://comfy.local"
    engine.workflow = str(workflow_path)
    engine.timeout = 2

    result = engine._comfyui(
        "positive prompt",
        "negative prompt",
        1871,
        2771,
        32,
        5.5,
        4242,
        reference_image_path=str(reference),
        identity_method="auto",
        reference_strength=0.8,
    )

    assert result["bytes"] == b"png-bytes"
    assert calls[0][1].endswith("/upload/image")
    prompt_call = next(call for call in calls if call[1].endswith("/prompt"))
    payload = prompt_call[2]["json"]["prompt"]
    assert payload["1"]["inputs"]["image"] == "uploaded_reference.png"
    assert payload["4"]["inputs"]["image"] == "uploaded_reference.png"
    assert payload["4"]["inputs"]["weight"] == 0.8
    assert payload["5"]["inputs"]["seed"] == 4242
    assert payload["5"]["inputs"]["width"] == 1871
    assert result["meta"]["identity_method"] == "ipadapter_faceid"


@pytest.mark.parametrize(
    "method,node_class,weight_key",
    [
        ("pulid", "PulidFlux", "weight"),
        ("ipadapter_faceid", "IPAdapterFaceID", "weight"),
        ("controlnet", "ControlNetApplyAdvanced", "strength"),
    ],
)
def test_comfyui_identity_paths_are_supported(method, node_class, weight_key):
    workflow = _comfy_workflow(node_class)
    workflow["4"]["inputs"] = {"image": ["1", 0], **{weight_key: 0.5}}
    patched, meta = ImageEngineService().patch_comfy_workflow(
        workflow,
        positive="POS",
        negative="NEG",
        width=1800,
        height=2700,
        steps=30,
        cfg=5.0,
        seed=777,
        reference_image_name="ref.png",
        identity_method=method,
        reference_strength=0.7,
    )
    assert meta["identity_method"] == method
    assert meta["identity_nodes"] == ["4"]
    assert patched["4"]["inputs"]["image"] == "ref.png"
    assert patched["4"]["inputs"][weight_key] == 0.7
    assert patched["5"]["inputs"]["seed"] == 777


# ------------------------------------------------------------------ quality gate
def test_quality_rejects_low_dpi_wrong_aspect_and_duplicate(tmp_path):
    low = _write_art(tmp_path / "low.png", size=(300, 400))
    wrong_aspect = _write_art(tmp_path / "wrong_aspect.png", size=(2700, 2700))
    duplicate = _write_art(tmp_path / "duplicate.png", size=(1800, 2700))

    low_q = QualityService.evaluate_image(low)
    assert low_q["gate"]["resolution_ok"] is False
    assert low_q["passed"] is False

    aspect_q = QualityService.evaluate_image(wrong_aspect, page_mm=(152.4, 228.6))
    assert aspect_q["gate"]["resolution_ok"] is True
    assert aspect_q["gate"]["aspect_ok"] is False
    assert aspect_q["passed"] is False

    first = QualityService.evaluate_image(duplicate)
    assert first["gate"]["duplicate_ok"] is True
    seen = {first["metrics"]["content_hash"]: duplicate}
    second = QualityService.evaluate_image(duplicate, seen_hashes=seen)
    assert second["gate"]["duplicate_ok"] is False
    assert second["metrics"]["duplicate_of"] == duplicate
    assert second["passed"] is False


def test_quality_measures_reference_similarity_and_accepts_vision_hook(tmp_path):
    reference = _write_art(tmp_path / "reference.png", size=(2048, 2048), offset=0)
    same = _write_art(tmp_path / "same.png", size=(1871, 2771), offset=1)
    different = _write_art(
        tmp_path / "different.png",
        size=(1871, 2771),
        palette=["#101020", "#FF00FF", "#00FF00", "#000000"],
        offset=50,
    )
    aspect = 1871 / 2771

    matching = QualityService.evaluate_image(
        same, reference_image_path=reference, expected_aspect=aspect, reference_required=True
    )
    assert matching["gate"]["reference_ok"] is True
    assert matching["score"]["character_consistency"] > 80

    drifted = QualityService.evaluate_image(
        different, reference_image_path=reference, expected_aspect=aspect, reference_required=True
    )
    assert drifted["gate"]["reference_ok"] is False
    assert drifted["passed"] is False

    judged = QualityService.evaluate_image(
        different,
        reference_image_path=reference,
        expected_aspect=aspect,
        reference_required=True,
        vision_similarity=lambda _image, _reference: 0.99,
    )
    assert judged["gate"]["reference_ok"] is True
    assert judged["metrics"]["reference"]["vision_used"] is True


# --------------------------------------------------------------- strict policy
def test_placeholder_art_is_refused_in_strict_mode_unless_explicit(tmp_path, monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION", "true")
    service = PlaceholderArtService()
    with pytest.raises(RuntimeError, match="STRICT_PRODUCTION refuses PlaceholderArtService"):
        service.make_scene_art("Luna in the forest", (300, 400), str(tmp_path / "blocked.png"))

    allowed = PlaceholderArtService(allow_in_strict=True)
    result = allowed.make_scene_art("Luna in the forest", (300, 400), str(tmp_path / "allowed.png"))
    assert Path(result["path"]).exists()


def test_strict_art_pipeline_refuses_missing_provider(tmp_path):
    class UnavailableEngine(ImageEngineService):
        @property
        def available(self) -> bool:
            return False

    pipeline = ArtPipelineService(engine=UnavailableEngine(), strict=True)
    with pytest.raises(RuntimeError, match="STRICT_PRODUCTION requires a live image provider"):
        pipeline.generate_book_art(_book(), str(tmp_path / "art"), generate_covers=False)

    demo = pipeline.generate_book_art(
        _book(), str(tmp_path / "demo"), generate_covers=False, allow_placeholder=True
    )
    assert demo["generated"] is False
    assert len(demo["items"]) == 2


# ------------------------------------------------------------- reference-first
class _FakeEngine(ImageEngineService):
    def __init__(self) -> None:
        super().__init__()
        self.calls = []
        self.failed_first_scene = False

    @property
    def available(self) -> bool:
        return True

    def status(self) -> dict:
        return {"provider": "fake", "available": True, "model": "fake-model"}

    def generate(self, prompt, output_path, seed=None, **kwargs):
        path = Path(output_path)
        self.calls.append({
            "path": str(path),
            "seed": seed,
            "reference": kwargs.get("reference_image_path"),
        })
        if path.name == "reference_sheet.png":
            _write_art(path, size=(2048, 2048), offset=0)
        elif path.name == "page_001.png" and not self.failed_first_scene:
            self.failed_first_scene = True
            _write_art(path, size=(300, 400), offset=4)
        elif path.name.startswith("page_"):
            _write_art(path, size=(1871, 2771), offset=int(path.stem.split("_")[-1]))
        elif path.name == "cover_wrap.png":
            size = ImageEngineService.cover_wrap_px("US_6_X_9", 32)
            reference = kwargs.get("reference_image_path")
            if reference and Path(reference).exists():
                with Image.open(reference) as source:
                    source.convert("RGB").resize(size, Image.Resampling.LANCZOS).save(path)
            else:
                _write_art(path, size=size, offset=20)
        elif path.name.startswith("cover_"):
            _write_art(path, size=(1838, 2775), offset=20 if "front" in path.name else 21)
        else:
            _write_art(path, size=(1871, 2771), offset=99)
        return GenerationResult(
            path=str(path),
            provider="fake",
            model="fake-model",
            width=1,
            height=1,
            seed=seed,
            elapsed_s=0.0,
            meta={},
        )


def test_pipeline_generates_reference_sheet_first_and_retries_failed_scene(tmp_path):
    engine = _FakeEngine()
    pipeline = ArtPipelineService(engine=engine, strict=True)
    result = pipeline.generate_book_art(
        _book(),
        str(tmp_path / "art"),
        seed_base=1000,
        generate_covers=True,
        max_retries=3,
    )

    assert result["generated"] is True
    assert engine.calls[0]["path"].endswith("reference_sheet.png")
    reference_path = result["reference_sheet"]["path"]
    assert Path(reference_path).exists()

    first_scene = result["items"][0]
    assert len(first_scene["attempts"]) == 2
    assert first_scene["attempts"][0]["passed"] is False
    assert first_scene["attempts"][1]["passed"] is True
    assert first_scene["spec"]["reference_image_path"] == reference_path
    assert first_scene["spec"]["seed"] == 1001

    scene_calls = [call for call in engine.calls if Path(call["path"]).name.startswith("page_")]
    assert scene_calls
    assert all(call["reference"] == reference_path for call in scene_calls)
    assert set(result["covers"]) >= {"wrap", "front", "back"}
    assert result["covers"]["wrap"]["quality"]["metrics"]["effective_dpi"] >= 300
    assert result["covers"]["front"]["derived_from"] == "wrap"


def test_cover_panel_is_300_dpi():
    assert ImageEngineService.cover_panel_px("US_6_X_9", page_count=32, dpi=300) == (1838, 2775)
    assert ImageEngineService.cover_wrap_px("US_6_X_9", page_count=32, dpi=300) == (3697, 2775)


def test_wrap_cover_renders_with_front_and_back_art(tmp_path):
    from app.services.render_service import RenderService

    front = _write_art(tmp_path / "cover_front.png", size=(1800, 2700), offset=30)
    back = _write_art(tmp_path / "cover_back.png", size=(1800, 2700), offset=31)
    result = RenderService(str(tmp_path)).render_wrap_cover_pdf(
        title="Luna and the Lantern Forest",
        subtitle="A story of courage",
        author="TaleForge Studio",
        back_blurb="Luna follows a tiny light through the lantern forest.",
        page_count=32,
        crop_marks=True,
        front_image=front,
        back_image=back,
    )
    assert Path(result["path"]).exists()
    assert Path(result["path"]).stat().st_size > 1000


def test_ip_adapter_uses_vit_h_image_encoder(monkeypatch):
    import types

    calls = {}

    class FakeVae:
        def enable_slicing(self):
            calls["vae_slicing"] = True

    class FakePipe:
        def __init__(self):
            self.vae = FakeVae()

        def load_ip_adapter(self, adapter, **kwargs):
            calls["adapter"] = adapter
            calls["adapter_kwargs"] = kwargs

        def set_ip_adapter_scale(self, scale):
            calls["scale"] = scale

        def register_modules(self, **kwargs):
            calls["registered"] = kwargs

        def to(self, device):
            calls["device"] = device

        def set_progress_bar_config(self, **kwargs):
            calls["progress"] = kwargs

    pipe = FakePipe()

    class FakeSDXLPipeline:
        @staticmethod
        def from_pretrained(*args, **kwargs):
            calls["from_pretrained"] = (args, kwargs)
            return pipe

    class FakeVision:
        @staticmethod
        def from_pretrained(*args, **kwargs):
            calls["vision"] = (args, kwargs)
            return "vit-h-encoder"

    class FakeProcessor:
        def __init__(self):
            calls["processor"] = True

    fake_torch = types.SimpleNamespace(float16=object(), float32=object())
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(
        sys.modules,
        "diffusers",
        types.SimpleNamespace(StableDiffusionXLPipeline=FakeSDXLPipeline),
    )
    monkeypatch.setitem(
        sys.modules,
        "transformers",
        types.SimpleNamespace(
            CLIPVisionModelWithProjection=FakeVision,
            CLIPImageProcessor=FakeProcessor,
        ),
    )

    engine = ImageEngineService()
    engine.model = "stabilityai/stable-diffusion-xl-base-1.0"
    engine.ip_adapter = "h94/IP-Adapter"
    engine.ip_adapter_weights = "ip-adapter-plus_sdxl_vit-h.safetensors"
    engine.ip_adapter_scale = 0.75
    engine.device = "cpu"
    engine.dtype = "float16"
    engine.offload = "none"
    engine.require_gpu = False
    engine.style_lora = ""
    engine.character_lora = ""
    engine._pipe = None

    assert engine._load_diffusers_pipeline() is pipe
    assert calls["adapter"] == "h94/IP-Adapter"
    assert calls["adapter_kwargs"]["subfolder"] == "sdxl_models"
    assert calls["adapter_kwargs"]["weight_name"] == "ip-adapter-plus_sdxl_vit-h.safetensors"
    assert calls["adapter_kwargs"]["image_encoder_folder"] is None
    assert calls["vision"][1]["subfolder"] == "models/image_encoder"
    assert calls["vision"][1]["torch_dtype"] is fake_torch.float16
    assert calls["registered"]["image_encoder"] == "vit-h-encoder"
    assert isinstance(calls["registered"]["feature_extractor"], FakeProcessor)
    assert calls["scale"] == 0.75
    assert calls["device"] == "cpu"
    assert calls["vae_slicing"] is True


def test_scene_reference_prefers_single_character_image(tmp_path):
    full = tmp_path / "full.png"
    close = tmp_path / "close.png"
    full.write_bytes(b"full")
    close.write_bytes(b"close")
    manifest = {
        "approved": True,
        "sheet": {"path": str(tmp_path / "sheet.png")},
        "characters": [
            {
                "images": {
                    "close": [{"path": str(close), "passed": True}],
                    "full": [{"path": str(full), "passed": True}],
                }
            }
        ],
    }
    assert ArtPipelineService._scene_reference_from_manifest(manifest) == str(full)


def test_diffusers_size_uses_the_extended_cap():
    engine = ImageEngineService()
    engine.max_side = 2048
    width, height = engine._diffusers_size(1871, 2771)
    assert max(width, height) == 2048
    assert width >= 512 and height >= 512


def test_ip_adapter_anchor_uses_a_neutral_image_and_zero_scale(tmp_path):
    engine = ImageEngineService()
    engine.ip_adapter = "h94/IP-Adapter"
    engine.ip_adapter_scale = 0.75

    kwargs, scale = engine._ip_adapter_kwargs(None)
    assert kwargs["ip_adapter_image"].size == (224, 224)
    assert scale == 0.0

    reference = tmp_path / "reference.png"
    Image.new("RGB", (32, 32), "red").save(reference)
    kwargs, scale = engine._ip_adapter_kwargs(str(reference))
    assert kwargs["ip_adapter_image"].size == (32, 32)
    assert scale == 0.75


def test_vae_slicing_supports_legacy_and_current_diffusers():
    class LegacyPipeline:
        def __init__(self):
            self.called = False

        def enable_vae_slicing(self):
            self.called = True

    legacy = LegacyPipeline()
    _enable_vae_slicing(legacy)
    assert legacy.called

    class Vae:
        def __init__(self):
            self.called = False

        def enable_slicing(self):
            self.called = True

    class CurrentPipeline:
        def __init__(self):
            self.vae = Vae()

    current = CurrentPipeline()
    _enable_vae_slicing(current)
    assert current.vae.called


def test_scene_alignment_blocks_a_clear_text_scene_contradiction():
    service = SceneAlignmentService()
    bad = service.check_book(
        [{
            "page": 1,
            "text": "Luna sits in the warm kitchen and hears rain on the roof.",
            "scene": "Luna runs through a sunny forest meadow at noon",
        }],
        [{"name": "Luna"}],
    )
    assert bad["passed"] is False
    assert {item["code"] for item in bad["blocking"]} >= {"setting_conflict", "weather_conflict"}

    good = service.check_book(
        [{
            "page": 1,
            "text": "Luna sits in the warm kitchen and hears rain on the roof.",
            "scene": "Luna sits by the kitchen window, rain on the glass, warm lamp light",
        }],
        [{"name": "Luna"}],
    )
    assert good["passed"] is True


def test_spread_prompt_reserves_the_centre_gutter():
    prompt = ImagePromptCompiler().compile(
        {
            "title": "Luna and the lantern",
            "summary": "Luna lifts the lantern in the rain.",
            "negative_space_quadrant": "bottom_left",
        },
        {"palette": PALETTE},
        [{"name": "Luna", "consistency_token": "[luna_ref: green dress]"}],
        spread=True,
    ).to_dict()
    assert prompt["gutter_safe"] is True
    assert "centre gutter clear" in prompt["positive"]
    assert "centre fold" in prompt["negative"]


def test_turbo_lora_switches_sampling_defaults(monkeypatch):
    monkeypatch.setenv("IMAGE_TURBO_LORA", "ByteDance/SDXL-Lightning")
    engine = ImageEngineService()
    assert engine._sampling(None, None) == (8, 1.0)
    assert engine.status()["turbo_lora"] == "ByteDance/SDXL-Lightning"
    monkeypatch.delenv("IMAGE_TURBO_LORA", raising=False)
    normal = ImageEngineService()
    assert normal._sampling(None, None) == (32, 5.5)


def test_generate_with_quality_uses_distinct_retry_seeds_and_softens_exposure(tmp_path, monkeypatch):
    class _RetryEngine(ImageEngineService):
        def __init__(self):
            super().__init__()
            self.provider = "fake"
            self.model = "fake"
            self.calls = []

        @property
        def available(self):
            return True

        def generate(self, prompt, output_path, **kwargs):
            self.calls.append(dict(kwargs))
            path = Path(output_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"candidate")
            return GenerationResult(
                path=str(path),
                provider="fake",
                model="fake",
                width=1,
                height=1,
                seed=kwargs.get("seed"),
                elapsed_s=0.0,
                meta={},
            )

    outcomes = [
        {"passed": False, "gate": {"exposure_ok": False}, "metrics": {}, "notes": ["shadows"]},
        {"passed": False, "gate": {"exposure_ok": False}, "metrics": {}, "notes": ["shadows"]},
        {"passed": True, "gate": {"exposure_ok": True}, "metrics": {"content_hash": "ok"}, "notes": ["passes"]},
    ]
    monkeypatch.setattr(QualityService, "evaluate_image", lambda *args, **kwargs: outcomes.pop(0))

    engine = _RetryEngine()
    output = tmp_path / "references" / "button" / "full_02.png"
    result = engine.generate_with_quality(
        {}, str(output), seed=7000, max_retries=2, ip_adapter_scale=0.75
    )

    assert [call["seed"] for call in engine.calls] == [7000, 7001, 7002]
    assert [call["ip_adapter_scale"] for call in engine.calls] == [0.75, 0.70, 0.65]
    assert [call["cfg_scale"] for call in engine.calls] == [5.5, 5.0, 4.5]
    assert result["result"]["path"] == str(output)
    assert output.exists()
    assert not list(output.parent.glob("*.attempt*.png"))


def test_character_reference_prompt_requests_soft_studio_lighting():
    compiler = ImagePromptCompiler()
    character = {
        "name": "Button",
        "visual_summary": "A floppy-eared rabbit plush with one button eye and a tiny silk bow tie.",
        "consistency_token": "[button_ref: button_eye_rabbit]",
    }
    for view in ("close", "medium", "full"):
        prompt = compiler.compile_character_view(
            character, view=view, width_px=1536, height_px=2048
        )
        assert "soft" in prompt.positive and "diffused" in prompt.positive
        assert "plain seamless light grey background" in prompt.positive
        assert "crushed shadows" in prompt.negative


# -------------------------------------------------------- Diffusers adapter
class _MaskTensor:
    shape = (1, 1, 64, 64)

    def __init__(self):
        self.reshape_args = None
        self.reshaped = object()

    def reshape(self, *shape):
        self.reshape_args = shape
        return self.reshaped


def test_kaggle_full_auto_pins_the_supported_diffusers_mask_api():
    source = (
        ROOT / "kaggle" / "jobs" / "full-auto" / "main.py"
    ).read_text(encoding="utf-8")
    assert '"diffusers==0.43.0"' in source


def _fake_torch(monkeypatch):
    class Generator:
        def __init__(self, device):
            self.device = device

        def manual_seed(self, seed):
            self.seed = seed
            return self

    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(Generator=Generator))


class _CapturingDiffusersPipeline:
    def __init__(self, raises_type_error=False):
        self.calls = []
        self.scales = []
        self.raises_type_error = raises_type_error

    def set_ip_adapter_scale(self, scale):
        self.scales.append(scale)

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        if self.raises_type_error:
            raise TypeError("cross_attention_kwargs is not accepted")
        return SimpleNamespace(images=[Image.new("RGB", (64, 64), "#557799")])


def _diffusers_test_engine(monkeypatch, pipeline, masks):
    _fake_torch(monkeypatch)
    engine = ImageEngineService()
    engine.provider = "diffusers"
    engine.model = "test/model"
    engine.ip_adapter = "test/adapter"
    engine.ip_adapter_scale = 0.72
    engine.device = "cpu"
    engine.max_side = 512
    engine.controlnet = ""
    engine._load_diffusers_pipeline = lambda: pipeline
    reference = object()
    engine._ip_adapter_kwargs = lambda *_args, **_kwargs: (
        {"ip_adapter_image": reference}, 0.72
    )
    engine._ip_adapter_masks = lambda *_args, **_kwargs: masks
    return engine, reference


def test_diffusers_passes_ip_adapter_masks_through_cross_attention_kwargs(monkeypatch):
    masks = _MaskTensor()
    pipeline = _CapturingDiffusersPipeline()
    engine, reference = _diffusers_test_engine(monkeypatch, pipeline, masks)

    result = engine._diffusers(
        "a character in a forest",
        "blurry",
        512,
        512,
        20,
        5.0,
        1234,
        reference_image_path="reference.png",
        shot_spec={"subject_mask": [0.2, 0.1, 0.8, 0.9]},
    )

    assert result["bytes"].startswith(b"\x89PNG")
    assert len(pipeline.calls) == 1
    call = pipeline.calls[0]
    assert call["ip_adapter_image"] is reference
    assert "ip_adapter_masks" not in call
    assert call["cross_attention_kwargs"] == {
        "ip_adapter_masks": [masks.reshaped]
    }
    assert masks.reshape_args == (1, 1, 64, 64)
    assert result["meta"]["ip_adapter_masked"] is True


def test_diffusers_does_not_retry_by_dropping_ip_adapter_after_type_error(monkeypatch):
    masks = _MaskTensor()
    pipeline = _CapturingDiffusersPipeline(raises_type_error=True)
    engine, reference = _diffusers_test_engine(monkeypatch, pipeline, masks)

    with pytest.raises(RuntimeError, match="IP-Adapter reference was retained"):
        engine._diffusers(
            "a character in a forest",
            "blurry",
            512,
            512,
            20,
            5.0,
            1234,
            reference_image_path="reference.png",
            shot_spec={"subject_mask": [0.2, 0.1, 0.8, 0.9]},
        )

    assert len(pipeline.calls) == 1
    assert pipeline.calls[0]["ip_adapter_image"] is reference
    assert pipeline.calls[0]["cross_attention_kwargs"]["ip_adapter_masks"] == [masks.reshaped]
