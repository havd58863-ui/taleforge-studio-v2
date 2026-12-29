"""JSON API for the production pipeline."""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from flask import Blueprint, current_app, jsonify, request

from app.extensions import db, redis_healthy
from app.models import Product, Story
from app.services.amazon_kdp_service import AmazonKDPService
from app.services.bilingual_service import BilingualService
from app.services.coloring_service import ColoringService
from app.services.ebook_service import EbookService, EbookValidationError
from app.services.etsy_service import EtsyService
from app.services.export_service import ExportService
from app.services.idea_service import IdeaService
from app.services.image_fit_service import ImageFitService
from app.services.kaggle_service import KaggleService
from app.services.metadata_service import MetadataService
from app.services.page_layout_service import KDP_BLEED_MM, PageLayoutService
from app.services.multilingual_story_service import MultilingualStoryService
from app.services.print_bundle_service import PrintBundleService
from app.services.prompt_service import PromptService
from app.services.text_layout_service import TextLayoutService, TextStyle
from app.services.editorial_review_service import EditorialReviewService
from app.services.image_engine_service import ImageEngineService
from app.services.image_prompt_compiler import ImagePromptCompiler
from app.services.llm_client import get_llm
from app.services import language_policy
from app.services.market_research_service import MarketResearchService
from app.services.print_image_service import PrintImageService
from app.services.series_service import SeriesService
from app.services.story_director_service import StoryDirectorService
from app.services.story_writer_service import StoryWriterService
from app.services.quality_service import QualityService
from app.services.render_service import RenderService
from app.services.story_service import StoryIdea, StoryService
from app.services.vector_service import VectorService, seed_story_documents

api_bp = Blueprint("api", __name__)


def _payload() -> dict:
    return request.get_json(force=True, silent=True) or {}


def _out_dir() -> Path:
    path = Path(current_app.config["OUTPUT_DIR"])
    path.mkdir(parents=True, exist_ok=True)
    return path


_API_PATH_ROOTS = {
    "output": "OUTPUT_DIR",
    "studio": "STUDIO_DIR",
    "private": "PRIVATE_DATA_DIR",
    "generated": "GENERATED_DIR",
    "references": "REFERENCE_DIR",
}


def _resolve_api_path(
    value: Any,
    root_name: str,
    field: str,
    *,
    must_exist: bool,
    directory: bool = False,
) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, (str, Path)):
        raise ValueError(f"invalid_{field}")
    root_key = _API_PATH_ROOTS.get(root_name)
    root_value = current_app.config.get(root_key) if root_key else None
    if not root_value:
        raise ValueError(f"invalid_{field}_root")
    try:
        raw_path = Path(str(value)).expanduser()
        if ".." in raw_path.parts:
            raise ValueError(f"invalid_{field}")
        root = Path(root_value).expanduser().resolve()
        candidate = (raw_path if raw_path.is_absolute() else root / raw_path).resolve()
        candidate.relative_to(root)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError(f"invalid_{field}") from exc
    if candidate == root:
        raise ValueError(f"invalid_{field}")
    if must_exist:
        if not candidate.is_file():
            raise ValueError(f"{field}_not_found")
    elif directory:
        if candidate.exists() and not candidate.is_dir():
            raise ValueError(f"invalid_{field}")
        try:
            candidate.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ValueError(f"invalid_{field}") from exc
    else:
        if candidate.exists() and not candidate.is_file():
            raise ValueError(f"invalid_{field}")
        try:
            candidate.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ValueError(f"invalid_{field}") from exc
    return str(candidate)


def _safe_api_path(
    payload: dict,
    field: str,
    *,
    root_field: str,
    default_root: str = "output",
    must_exist: bool,
    default: Any = None,
    directory: bool = False,
) -> str | None:
    return _resolve_api_path(
        payload.get(field, default),
        str(payload.get(root_field, default_root)),
        field,
        must_exist=must_exist,
        directory=directory,
    )


def _safe_api_path_list(
    payload: dict,
    field: str,
    *,
    root_field: str,
    default_root: str = "output",
) -> list | None:
    values = payload.get(field)
    if values is None:
        return None
    if not isinstance(values, list):
        raise ValueError(f"invalid_{field}")
    root_name = str(payload.get(root_field, default_root))
    resolved = []
    for index, value in enumerate(values):
        if value is None:
            resolved.append(None)
            continue
        if isinstance(value, dict):
            path_value = next(
                (value[key] for key in ("path", "image", "file") if value.get(key)),
                None,
            )
            if path_value is None:
                raise ValueError(f"invalid_{field}_{index}")
            resolved.append(
                _resolve_api_path(
                    path_value, root_name, f"{field}_{index}", must_exist=True
                )
            )
        else:
            resolved.append(
                _resolve_api_path(value, root_name, f"{field}_{index}", must_exist=True)
            )
    return resolved


# ---------- health ----------
@api_bp.route("/health")
def health():
    return jsonify(
        {
            "status": "ok",
            "service": current_app.config["APP_NAME"],
            "env": current_app.config["APP_ENV"],
            "redis": redis_healthy(),
        }
    )


# ---------- ideas ----------
@api_bp.route("/ideas", methods=["GET"])
def ideas():
    service = IdeaService()
    return jsonify({"items": service.ranked_candidates()})


# ---------- stories ----------
@api_bp.route("/stories", methods=["GET"])
def stories():
    items = [s.to_dict() for s in Story.query.order_by(Story.created_at.desc()).all()]
    return jsonify({"items": items})


@api_bp.route("/stories", methods=["POST"])
def create_story():
    payload = _payload()
    if not payload.get("title"):
        return jsonify({"error": "title_required"}), 400
    story = StoryService().create_story(
        StoryIdea(
            title=payload["title"],
            premise=payload.get("premise", ""),
            genre=payload.get("genre", "fantasy"),
            setting=payload.get("setting", ""),
            age_min=int(payload.get("age_min", 4)),
            age_max=int(payload.get("age_max", 8)),
            language=payload.get("language", "en"),
        )
    )
    return jsonify(story.to_dict()), 201


@api_bp.route("/stories/<int:story_id>", methods=["GET"])
def story_detail(story_id: int):
    story = db.session.get(Story, story_id)
    if story is None:
        return jsonify({"error": "not_found"}), 404
    return jsonify(
        {
            "story": story.to_dict(),
            "characters": [c.to_dict() for c in story.characters],
            "scenes": [s.to_dict() for s in story.scenes],
        }
    )


@api_bp.route("/stories/<int:story_id>/scenes", methods=["POST"])
def add_scene(story_id: int):
    payload = _payload()
    if not payload.get("summary"):
        return jsonify({"error": "summary_required"}), 400
    service = StoryService()
    story = db.session.get(Story, story_id)
    if story is None:
        return jsonify({"error": "story_not_found"}), 404
    scene = service.add_scene(
        story_id,
        payload.get("title", f"Scene {len(story.scenes) + 1}"),
        payload["summary"],
        payload.get("page_type"),
        payload.get("camera_angle"),
    )
    return jsonify(scene.to_dict()), 201


# ---------- prompts ----------
@api_bp.route("/prompt", methods=["POST"])
def prompt_preview():
    payload = _payload()
    if not payload.get("summary"):
        return jsonify({"error": "summary_required"}), 400
    recipe = PromptService().build_prompt(
        payload.get("title", "Untitled Scene"),
        payload["summary"],
        payload.get("page_size", "US_8_5_X_8_5"),
        payload.get("character_tokens"),
    )
    return jsonify(recipe.to_dict())


# ---------- page layout ----------
@api_bp.route("/layout", methods=["POST", "GET"])
def layout():
    payload = _payload() if request.method == "POST" else request.args.to_dict()
    trim_size = payload.get("trim_size", "US_8_5_X_8_5")
    bleed = float(payload.get("bleed_mm", KDP_BLEED_MM))
    dpi = int(payload.get("dpi", 300))

    page_types = payload.get("page_types")
    if isinstance(page_types, str):
        page_types = [p.strip() for p in page_types.split(",") if p.strip()]
    if not page_types:
        return jsonify(PageLayoutService.build_layout(trim_size=trim_size, bleed_mm=bleed, dpi=dpi).to_dict())
    return jsonify(PageLayoutService.build_book_plan(trim_size=trim_size, page_types=page_types, bleed_mm=bleed, dpi=dpi))


@api_bp.route("/layout/trim-sizes", methods=["GET"])
def trim_sizes():
    return jsonify(
        {name: {"width_mm": w, "height_mm": h} for name, (w, h) in PageLayoutService.available_trim_sizes().items()}
    )


@api_bp.route("/layout/cover", methods=["POST"])
def cover_layout():
    payload = _payload()
    spec = PageLayoutService.build_cover_layout(
        trim_size=payload.get("trim_size", "US_8_5_X_8_5"),
        page_count=int(payload.get("page_count", 32)),
        paper=payload.get("paper", "white"),
        bleed_mm=float(payload.get("bleed_mm", KDP_BLEED_MM)),
        dpi=int(payload.get("dpi", 300)),
    )
    return jsonify(spec.to_dict())


@api_bp.route("/text/fit", methods=["POST"])
def text_fit():
    """Preview how a paragraph sets into a block (fonts, hyphenation, widows)."""
    payload = _payload()
    text = payload.get("text", "")
    if not text:
        return jsonify({"error": "text_required"}), 400
    result = TextLayoutService().layout(
        text,
        float(payload.get("width_mm", 128)),
        float(payload.get("height_mm", 70)),
        TextStyle(
            font_size=float(payload.get("font_size", 15)),
            alignment=payload.get("alignment", "justify"),
            language=payload.get("language", "en"),
            hyphenate=bool(payload.get("hyphenate", True)),
        ),
    )
    return jsonify(result.to_dict())



# ---------- creative toolchain ----------
@api_bp.route("/tools/status")
def tools_status():
    from app.services.fonts import get_font_book

    return jsonify(
        {
            "llm": get_llm().status(),
            "image_engine": ImageEngineService().status(),
            "print": PrintImageService().status(),
            "fonts": get_font_book().describe(),
            "kaggle": KaggleService().status(),
        }
    )


@api_bp.route("/market/summary")
def market_summary():
    return jsonify(MarketResearchService().summary())


@api_bp.route("/market/analyze", methods=["POST"])
def market_analyze():
    idea = _payload()
    if not idea.get("title"):
        return jsonify({"error": "title_required"}), 400
    return jsonify(MarketResearchService().analyze_idea(idea))


@api_bp.route("/series/assess", methods=["POST"])
def series_assess():
    payload = _payload()
    idea = payload.get("idea", payload)
    if not idea.get("title"):
        return jsonify({"error": "title_required"}), 400
    market = MarketResearchService().analyze_idea(idea) if payload.get("with_market", True) else None
    return jsonify(SeriesService().assess(idea, payload.get("characters"), market).to_dict())


@api_bp.route("/story/brief", methods=["POST"])
def story_brief():
    payload = _payload()
    idea = payload.get("idea", payload)
    if not idea.get("title"):
        return jsonify({"error": "title_required"}), 400
    director = StoryDirectorService()
    brief = director.build_brief(
        idea,
        age_min=int(payload.get("age_min", idea.get("age_min", 4))),
        age_max=int(payload.get("age_max", idea.get("age_max", 8))),
        page_count=payload.get("page_count"),
        refrain=payload.get("refrain"),
        format_hint=payload.get("format_hint", "single"),
    )
    return jsonify({"brief": brief.to_dict(), "problems": director.validate_brief(brief)})


@api_bp.route("/story/write", methods=["POST"])
def story_write():
    payload = _payload()
    idea = payload.get("idea", payload)
    if not idea.get("title"):
        return jsonify({"error": "title_required"}), 400

    director = StoryDirectorService()
    brief = director.build_brief(
        idea,
        age_min=int(payload.get("age_min", idea.get("age_min", 4))),
        age_max=int(payload.get("age_max", idea.get("age_max", 8))),
        page_count=payload.get("page_count"),
        refrain=payload.get("refrain"),
    )
    written = StoryWriterService().write(
        brief, idea, payload.get("characters"), use_llm=bool(payload.get("use_llm", True))
    )
    review = EditorialReviewService().review(
        written["pages"], brief, use_llm=bool(payload.get("use_llm_review", False))
    )
    return jsonify({**written, "review": review.to_dict()})


@api_bp.route("/story/review", methods=["POST"])
def story_review():
    payload = _payload()
    pages = payload.get("pages")
    if not pages:
        return jsonify({"error": "pages_required"}), 400
    idea = payload.get("idea", {"title": payload.get("title", "Untitled")})
    brief = StoryDirectorService().build_brief(
        idea,
        age_min=int(payload.get("age_min", 4)),
        age_max=int(payload.get("age_max", 8)),
        page_count=payload.get("page_count"),
    )
    report = EditorialReviewService().review(pages, brief, use_llm=bool(payload.get("use_llm", False)))
    return jsonify(report.to_dict())


@api_bp.route("/prompts/compile", methods=["POST"])
def prompts_compile():
    payload = _payload()
    scene = payload.get("scene")
    if not scene:
        return jsonify({"error": "scene_required"}), 400
    try:
        reference_image_path = _safe_api_path(
            payload, "reference_image_path", root_field="reference_root",
            default_root="references", must_exist=True,
        )
        compiled = ImagePromptCompiler().compile(
            scene,
            payload.get("style_bible"),
            payload.get("characters"),
            engine=payload.get("engine", "sdxl"),
            width_px=int(payload.get("width_px", 2625)),
            height_px=int(payload.get("height_px", 2625)),
            reference_image_path=reference_image_path,
            seed=payload.get("seed"),
            identity_method=payload.get("identity_method", "auto"),
            reference_strength=float(payload.get("reference_strength", 0.75)),
        )
    except ValueError:
        return jsonify({"error": "invalid_reference_image_path"}), 400
    return jsonify(compiled.to_dict())


@api_bp.route("/images/generate", methods=["POST"])
def images_generate():
    payload = _payload()
    prompt = payload.get("prompt")
    if not prompt:
        return jsonify({"error": "prompt_required"}), 400
    try:
        output_path = _safe_api_path(
            payload, "output_path", root_field="output_root", must_exist=False,
            default=str(_out_dir() / "scene.png"),
        ) or str(_out_dir() / "scene.png")
        reference_image_path = _safe_api_path(
            payload, "reference_image_path", root_field="reference_root",
            default_root="references", must_exist=True,
        )
    except ValueError:
        return jsonify({"error": "invalid_image_path"}), 400
    try:
        result = ImageEngineService().generate(
            prompt,
            output_path,
            seed=payload.get("seed"),
            steps=int(payload.get("steps", 32)),
            cfg_scale=float(payload.get("cfg_scale", 5.5)),
            reference_image_path=reference_image_path,
            identity_method=payload.get("identity_method"),
            reference_strength=payload.get("reference_strength"),
        )
    except Exception as exc:
        return jsonify({"error": "image_generation_failed", "message": str(exc)}), 400
    return jsonify(result.to_dict())


@api_bp.route("/print/prepare", methods=["POST"])
def print_prepare():
    payload = _payload()
    try:
        source = _safe_api_path(
            payload, "source_image", root_field="source_root",
            default_root="output", must_exist=True,
        )
        output_path = _safe_api_path(
            payload, "output_path", root_field="output_root",
            default_root="output", must_exist=False,
            default=str(_out_dir() / "print_prepared.png"),
        )
        icc_profile = _safe_api_path(
            payload, "icc_profile", root_field="icc_root",
            default_root="references", must_exist=True,
        )
    except ValueError:
        return jsonify({"error": "invalid_image_path"}), 400
    if not source:
        return jsonify({"error": "source_image_not_found"}), 400
    layout = PageLayoutService.build_layout(
        trim_size=payload.get("trim_size", "US_8_5_X_8_5"),
        page_type=payload.get("page_type", "full_bleed"),
        bleed_mm=float(payload.get("bleed_mm", KDP_BLEED_MM)),
    )
    try:
        result = PrintImageService().prepare(
            source,
            layout,
            output_path or str(_out_dir() / "print_prepared.png"),
            mode=payload.get("mode", "cover"),
            cmyk=bool(payload.get("cmyk", False)),
            icc_profile=icc_profile,
        )
    except Exception as exc:
        return jsonify({"error": "print_prepare_failed", "message": str(exc)}), 400
    return jsonify(result)


# ---------- rendering / export ----------
@api_bp.route("/render/cover", methods=["POST"])
def render_cover():
    payload = _payload()
    service = RenderService(_out_dir())
    try:
        path = service.render_cover_pdf(
            payload.get("title", "Luna and the Lantern Forest"),
            payload.get("subtitle", "A story of courage and friendship"),
            payload.get("author", ""),
            output_name=payload.get("output_name", "cover_output.pdf"),
            trim_size=payload.get("trim_size", "US_8_5_X_8_5"),
            include_guides=bool(payload.get("guides", False)),
        )
    except ValueError:
        return jsonify({"error": "invalid_output_name"}), 400
    return jsonify({"path": path, "exists": Path(path).exists()})


@api_bp.route("/render/story", methods=["POST"])
def render_story():
    payload = _payload()
    pages = payload.get("pages") or [
        "In the early morning light, a little child stepped into a forest that whispered with secrets.",
        "She carried a small lantern and a brave heart, even though she felt afraid.",
        "And she learned that courage is choosing to help, even when fear is strong.",
    ]
    service = RenderService(_out_dir())
    try:
        page_images = _safe_api_path_list(
            payload, "page_images", root_field="page_images_root", default_root="output"
        )
    except ValueError:
        return jsonify({"error": "invalid_page_image_path"}), 400
    try:
        path = service.render_story_pdf(
            pages,
            output_name=payload.get("output_name", "storybook.pdf"),
            title=payload.get("title", "Luna and the Lantern Forest"),
            trim_size=payload.get("trim_size", "US_8_5_X_8_5"),
            page_images=page_images,
            include_guides=bool(payload.get("guides", False)),
        )
    except ValueError:
        return jsonify({"error": "invalid_output_name"}), 400
    return jsonify({"path": path, "pages": len(pages)})


@api_bp.route("/render/wrap-cover", methods=["POST"])
def render_wrap_cover():
    payload = _payload()
    service = RenderService(_out_dir())
    try:
        result = service.render_wrap_cover_pdf(
            title=payload.get("title", "Luna and the Lantern Forest"),
            subtitle=payload.get("subtitle", "A story of courage and friendship"),
            author=payload.get("author", "TaleForge Studio"),
            back_blurb=payload.get("back_blurb", ""),
            page_count=int(payload.get("page_count", 32)),
            trim_size=payload.get("trim_size", "US_8_5_X_8_5"),
            paper=payload.get("paper", "white"),
            output_name=payload.get("output_name", "cover_wrap.pdf"),
            crop_marks=bool(payload.get("crop_marks", True)),
            include_guides=bool(payload.get("guides", False)),
            language=payload.get("language", "en"),
            reading_direction=payload.get("reading_direction", "ltr"),
            barcode_side=payload.get("barcode_side"),
        )
    except ValueError:
        return jsonify({"error": "invalid_output_name"}), 400
    return jsonify(result)


@api_bp.route("/export/bundle", methods=["POST"])
def export_bundle():
    payload = _payload()
    service = ExportService(_out_dir())
    try:
        files = _safe_api_path_list(
            payload, "files", root_field="files_root", default_root="output"
        ) or []
    except ValueError:
        return jsonify({"error": "invalid_bundle_file_path"}), 400
    directory = service.create_bundle(
        payload.get("product_name", "demo_product"),
        files,
        metadata=payload.get("metadata"),
    )
    zip_path = service.zip_bundle(directory) if payload.get("zip", True) else None
    return jsonify({"path": directory, "zip": zip_path})


@api_bp.route("/export/print-bundle", methods=["POST"])
def print_bundle():
    payload = _payload()
    try:
        files = _safe_api_path_list(
            payload, "files", root_field="files_root", default_root="output"
        ) or []
        output_dir = _safe_api_path(
            payload, "output_dir", root_field="output_root", default_root="output",
            must_exist=False, default=str(_out_dir() / "print_bundle"), directory=True,
        )
    except ValueError:
        return jsonify({"error": "invalid_print_bundle_path"}), 400
    manifest = PrintBundleService.create_print_bundle(
        payload.get("product_name", "demo_product"),
        files,
        output_dir or str(_out_dir() / "print_bundle"),
        payload.get("specs"),
    )
    return jsonify(manifest)


# ---------- products / metadata ----------
@api_bp.route("/products", methods=["GET"])
def products():
    items = [p.to_dict() for p in Product.query.all()]
    return jsonify({"items": items})


@api_bp.route("/metadata", methods=["POST"])
def metadata():
    payload = _payload()
    if not payload.get("title"):
        return jsonify({"error": "title_required"}), 400
    metadata_obj = MetadataService.create_metadata(
        product_id=str(payload.get("product_id", "demo-001")),
        title=payload["title"],
        subtitle=payload.get("subtitle", ""),
        category=payload.get("category", "Picture Book"),
        age_group=payload.get("age_group", "4-8"),
        language=payload.get("language", "en"),
        format_type=payload.get("format_type", "paperback"),
        price=float(payload.get("price", 12.99)),
        trim_size=payload.get("trim_size", "8.5x8.5"),
        page_count=int(payload.get("page_count", 32)),
        digital_files=payload.get("digital_files", []),
        print_files=payload.get("print_files", []),
    )
    body = metadata_obj.to_dict() if not payload.get("as_text") else {
        "metadata": metadata_obj.to_dict(),
        "json": metadata_obj.to_json(),
    }
    return jsonify(body)


@api_bp.route("/channels/kdp", methods=["POST"])
def kdp_listing():
    payload = _payload()
    listing = AmazonKDPService.build_listing(payload)
    return jsonify({"listing": listing.to_dict(), "warnings": AmazonKDPService.validate(payload)})


@api_bp.route("/channels/etsy", methods=["POST"])
def etsy_listing():
    payload = _payload()
    listing = EtsyService.build_listing(payload)
    return jsonify({"listing": listing.to_dict(), "warnings": EtsyService.validate(listing)})


# ---------- bilingual editions ----------
@api_bp.route("/bilingual/build", methods=["POST"])
def bilingual_build():
    payload = _payload()
    pages_primary = payload.get("pages_primary") or []
    pages_secondary = payload.get("pages_secondary") or []
    if not pages_primary or not pages_secondary:
        return jsonify({"error": "pages_primary_and_pages_secondary_required"}), 400
    try:
        book = BilingualService().build(
            pages_primary, pages_secondary,
            language_primary=payload.get("language_primary", "en"),
            language_secondary=payload.get("language_secondary", "de"),
            title_primary=payload.get("title_primary", ""),
            title_secondary=payload.get("title_secondary", ""),
            mode=payload.get("mode", "stacked"),
        )
    except ValueError as exc:
        return jsonify({"error": "invalid_bilingual_request", "message": str(exc)}), 400
    return jsonify({**book.to_dict(), "alignment_problems": BilingualService.alignment_report(book)})


@api_bp.route("/bilingual/pairs", methods=["GET"])
def bilingual_pairs():
    return jsonify({"pairs": BilingualService.available_pairs()})


@api_bp.route("/library", methods=["GET"])
def library_index():
    path = Path(current_app.config["OUTPUT_DIR"]) / "library" / "library_index.json"
    if not path.exists():
        return jsonify({"books": [], "editions": [], "note": "run: python scripts/produce_library.py"})
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload.setdefault("books", payload.get("editions", []))
    return jsonify(payload)


# ---------- multilingual ----------
@api_bp.route("/languages", methods=["GET"])
def languages():
    return jsonify({"languages": MultilingualStoryService.supported_languages(), "policy": language_policy.policy()})


@api_bp.route("/story/multilingual", methods=["POST"])
def multilingual_story():
    payload = _payload()
    allowed, rejected = language_policy.split_requested(payload.get("languages"))
    if rejected and not payload.get("allow_extra"):
        return (
            jsonify(
                {
                    "error": "language_disabled",
                    "rejected": rejected,
                    "enabled": language_policy.enabled_languages(),
                    "message": "Product scope is English, German and Spanish. "
                               "Set OUTPUT_LANGUAGES / ALLOW_EXTRA_LANGUAGES=1 to change it.",
                }
            ),
            400,
        )
    variants = MultilingualStoryService.build_multilingual_versions(
        payload.get("base_story", {}), allowed
    )
    return jsonify({"items": [v.to_dict() for v in variants]})


# ---------- coloring / ebook ----------
@api_bp.route("/coloring/page", methods=["POST"])
def coloring_page():
    payload = _payload()
    try:
        source = _safe_api_path(
            payload, "source_image", root_field="source_root", default_root="output",
            must_exist=True,
        )
        output_path = _safe_api_path(
            payload, "output_path", root_field="output_root", default_root="output",
            must_exist=False, default=str(_out_dir() / "coloring_page.png"),
        )
    except ValueError:
        return jsonify({"error": "invalid_image_path"}), 400
    if not source:
        return jsonify({"error": "source_image_not_found"}), 400
    path = ColoringService.generate_coloring_page(
        source, output_path or str(_out_dir() / "coloring_page.png")
    )
    return jsonify({"path": path})


@api_bp.route("/ebook", methods=["POST"])
def ebook():
    payload = _payload()
    variants = MultilingualStoryService.build_multilingual_versions(
        payload.get("base_story", {}), [payload.get("language", "en")]
    )
    if not variants:
        return jsonify({"error": "unsupported_language"}), 400
    variant = variants[0]
    try:
        cover_image = _safe_api_path(
            payload, "cover_image", root_field="cover_image_root",
            default_root="output", must_exist=True,
        )
        page_images = _safe_api_path_list(
            payload, "page_images", root_field="page_images_root", default_root="output"
        )
        path = EbookService.create_epub(
            variant.title,
            variant.paragraphs,
            str(_out_dir() / f"ebook_{variant.language}.epub"),
            language=variant.language,
            cover_image=cover_image,
            pages=payload.get("pages"),
            page_images=page_images,
            trim_size=payload.get("trim_size", "US_8_5_X_8_5"),
            reading_direction=payload.get("reading_direction", "ltr"),
        )
    except ValueError:
        return jsonify({"error": "invalid_ebook_image_path"}), 400
    except EbookValidationError as exc:
        return jsonify({"error": "ebook_validation_failed", "message": str(exc)}), 400
    return jsonify({"path": path, "language": variant.language})


# ---------- quality / images ----------
@api_bp.route("/quality/evaluate", methods=["POST"])
def quality():
    payload = _payload()
    score = QualityService().evaluate(
        **{k: float(v) for k, v in payload.items() if k in {
            "character_consistency", "facial_clarity", "anatomy_quality",
            "lighting_quality", "composition_quality", "color_harmony", "print_suitability",
        }}
    )
    return jsonify({"score": score.to_dict(), "passed": score.passed})


@api_bp.route("/images/fit", methods=["POST"])
def images_fit():
    payload = _payload()
    try:
        source = _safe_api_path(
            payload, "source_image", root_field="source_root", default_root="output",
            must_exist=True,
        )
        output_image = _safe_api_path(
            payload, "output_image", root_field="output_root", default_root="output",
            must_exist=False, default=str(_out_dir() / "page_fitted.png"),
        )
    except ValueError:
        return jsonify({"error": "invalid_image_path"}), 400
    if not source:
        return jsonify({"error": "source_image_not_found"}), 400
    outer_side = str(payload.get("outer_side", "right") or "right").strip().lower()
    if outer_side not in {"left", "right", "all"}:
        return jsonify({"error": "invalid_outer_side"}), 400
    try:
        page_width_mm = float(payload.get("page_width_mm", 215.9))
        page_height_mm = float(payload.get("page_height_mm", 215.9))
        bleed_mm = float(payload.get("bleed_mm", KDP_BLEED_MM))
        safe_margin_mm = float(payload.get("safe_margin_mm", 12.0))
        dpi = int(payload.get("dpi", 300))
    except (TypeError, ValueError):
        return jsonify({"error": "invalid_print_geometry"}), 400
    if (
        page_width_mm <= 0
        or page_height_mm <= 0
        or not 0 <= bleed_mm <= 10
        or not 0 <= safe_margin_mm <= 50
        or not 72 <= dpi <= 1200
    ):
        return jsonify({"error": "invalid_print_geometry"}), 400
    bleed_left_mm = bleed_mm if outer_side in {"left", "all"} else 0.0
    bleed_right_mm = bleed_mm if outer_side in {"right", "all"} else 0.0
    path = ImageFitService.fit_to_page(
        source,
        output_image or str(_out_dir() / "page_fitted.png"),
        page_width_mm=page_width_mm,
        page_height_mm=page_height_mm,
        bleed_mm=bleed_mm,
        safe_margin_mm=safe_margin_mm,
        dpi=dpi,
        mode=payload.get("mode", "cover"),
        bleed_left_mm=bleed_left_mm,
        bleed_right_mm=bleed_right_mm,
    )
    return jsonify({"path": path, "resolution": ImageFitService.check_print_resolution(path)})


@api_bp.route("/quality/image", methods=["POST"])
def quality_image():
    payload = _payload()
    root_name = payload.get("root")
    root_keys = {
        "output": "OUTPUT_DIR",
        "studio": "STUDIO_DIR",
        "private": "PRIVATE_DATA_DIR",
        "generated": "GENERATED_DIR",
        "references": "REFERENCE_DIR",
    }
    if not isinstance(root_name, str) or root_name not in root_keys:
        return jsonify({"error": "invalid_image_root"}), 400
    trusted_root = current_app.config.get(root_keys[root_name])
    if not trusted_root:
        return jsonify({"error": "invalid_image_root"}), 400

    try:
        page = (
            float(payload.get("page_width_mm", 215.9)),
            float(payload.get("page_height_mm", 215.9)),
        )
    except (TypeError, ValueError, OverflowError):
        return jsonify({"error": "invalid_page_dimensions"}), 400
    if not all(math.isfinite(value) and value > 0 for value in page):
        return jsonify({"error": "invalid_page_dimensions"}), 400

    try:
        result = QualityService.evaluate_image_from_root(
            payload.get("image"),
            allowed_root=str(trusted_root),
            page_mm=page,
        )
    except (ValueError, OSError, RuntimeError):
        return jsonify({"error": "invalid_image_path"}), 400
    return jsonify(result)


@api_bp.route("/images/cmyk", methods=["POST"])
def images_cmyk():
    payload = _payload()
    try:
        source = _safe_api_path(
            payload, "source_image", root_field="source_root", default_root="output",
            must_exist=True,
        )
        output_image = _safe_api_path(
            payload, "output_image", root_field="output_root", default_root="output",
            must_exist=False, default=str(_out_dir() / "artwork_cmyk.jpg"),
        )
        icc_profile = _safe_api_path(
            payload, "icc_profile", root_field="icc_root", default_root="references",
            must_exist=True,
        )
    except ValueError:
        return jsonify({"error": "invalid_image_path"}), 400
    if not source:
        return jsonify({"error": "source_image_not_found"}), 400
    return jsonify(
        ImageFitService.convert_to_cmyk(
            source,
            output_image or str(_out_dir() / "artwork_cmyk.jpg"),
            icc_profile,
            int(payload.get("dpi", 300)),
        )
    )


# ---------- vector search ----------
@api_bp.route("/search/reindex", methods=["POST"])
def reindex():
    StoryService().seed_demo()
    return jsonify({"indexed": seed_story_documents(), "stats": VectorService().stats()})


# ---------- kaggle ----------
@api_bp.route("/kaggle/status")
def kaggle_status():
    return jsonify(KaggleService().status())


@api_bp.route("/kaggle/search")
def kaggle_search():
    query = request.args.get("q", "").strip()
    if not query:
        return jsonify({"error": "query_required"}), 400
    try:
        return jsonify({"items": KaggleService().search_datasets(query)})
    except Exception as exc:
        return jsonify({"error": "kaggle_failed", "message": str(exc)}), 400


@api_bp.route("/kaggle/download", methods=["POST"])
def kaggle_download():
    dataset_ref = _payload().get("dataset_ref")
    if not dataset_ref:
        return jsonify({"error": "dataset_ref_required"}), 400
    try:
        manifest = KaggleService().download_dataset(dataset_ref, _payload().get("unzip", True))
    except Exception as exc:  # credentials / network issues
        return jsonify({"error": "kaggle_failed", "message": str(exc)}), 400
    return jsonify({"status": "ok", **manifest})


# ---------- full demo pipeline ----------
@api_bp.route("/pipeline/demo", methods=["POST"])
def pipeline_demo():
    """Runs the whole chain end-to-end and returns every produced artifact."""
    payload = _payload()
    out = _out_dir()
    title = payload.get("title", "Luna and the Lantern Forest")

    story = StoryService().seed_demo()

    prompt_recipes = [
        PromptService().build_prompt(s.title or "Scene", s.summary or "", character_tokens=[
            c.consistency_token for c in story.characters if c.consistency_token
        ]).to_dict()
        for s in story.scenes
    ]

    scene_page_types = [(s.page_type or "single") for s in story.scenes] or ["single"]
    book_plan = PageLayoutService.build_book_plan(trim_size="US_8_5_X_8_5", page_types=scene_page_types)

    renderer = RenderService(str(out))
    cover = renderer.render_cover_pdf(title, "A story of courage and friendship", "TaleForge Studio")
    interior = renderer.render_story_pdf(
        [s.summary or "" for s in story.scenes] or ["A short demo page."],
        title=title,
        page_types=scene_page_types,
    )

    metadata_obj = MetadataService.create_metadata(
        product_id=f"story-{story.id}",
        title=title,
        subtitle="A story of courage and friendship",
        category="Picture Book",
        age_group=f"{story.age_min}-{story.age_max}",
        language=story.language,
        price=12.99,
        page_count=max(24, len(story.scenes) * 8),
    )
    meta_path = out / "metadata.json"
    meta_path.write_text(metadata_obj.to_json(), encoding="utf-8")

    page_count = max(24, len(story.scenes) * 8)
    wrap = renderer.render_wrap_cover_pdf(
        title=title,
        subtitle="A story of courage and friendship",
        author="TaleForge Studio",
        back_blurb=metadata_obj.listing_description,
        page_count=page_count,
        crop_marks=True,
    )

    exporter = ExportService(str(out))
    bundle = exporter.create_bundle(
        title,
        [cover, wrap["path"], interior, str(meta_path)],
        metadata=json.loads(meta_path.read_text(encoding="utf-8")),
    )
    zip_path = exporter.zip_bundle(bundle)

    return jsonify(
        {
            "story": story.to_dict(),
            "prompts": prompt_recipes,
            "page_layouts": book_plan,
            "cover_pdf": cover,
            "cover_wrap_pdf": wrap["path"],
            "cover_spec": wrap["spec"],
            "typography": renderer.last_layout_report,
            "interior_pdf": interior,
            "metadata": metadata_obj.to_dict(),
            "bundle_dir": bundle,
            "zip": zip_path,
            "kdp": AmazonKDPService.build_listing(metadata_obj.metadata_json).to_dict(),
            "etsy": EtsyService.build_listing(metadata_obj.metadata_json).to_dict(),
        }
    )
