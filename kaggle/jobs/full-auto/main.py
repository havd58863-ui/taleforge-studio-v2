"""Kaggle batch entry point for the TaleForge full-auto production smoke.

The repository is attached as a private Kaggle dataset containing
``taleforge-code.zip``. The job unpacks it, installs the print/EPUB system
tools, and runs the same deterministic full-book production command used by CI.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import time
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath

WORK = Path("/kaggle/working")
JOB_STARTED = time.time()
INPUT = Path("/kaggle/input")
REPO = WORK / "repo"
OUTPUT = WORK / "output"
REPORT = WORK / "job_report.json"
JOB_CONFIG = None  # the runner replaces this literal with the per-run config


def log(message: str) -> None:
    print(f"[taleforge-kaggle] {message}", flush=True)


def run(
    command: list[str],
    cwd: Path | None = None,
    check: bool = True,
    env: dict | None = None,
) -> int:
    log("$ " + " ".join(str(part) for part in command))
    result = subprocess.run(
        command,
        cwd=str(cwd) if cwd else None,
        env=env,
        check=False,
    )
    if check and result.returncode != 0:
        raise RuntimeError(f"command failed ({result.returncode}): {' '.join(command)}")
    return result.returncode


def load_job_config() -> None:
    """Read the runner-provided config; Kaggle does not inherit workflow env."""
    payload = JOB_CONFIG
    if not isinstance(payload, dict):
        path = Path(__file__).with_name("job_config.json")
        if not path.exists():
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
    if isinstance(payload, dict):
        if "demo" in payload:
            os.environ.setdefault("TALEFORGE_KAGGLE_DEMO", "1" if payload["demo"] else "0")
        if "story_only" in payload:
            os.environ.setdefault("TALEFORGE_STORY_ONLY", "1" if payload["story_only"] else "0")
        if "scene_probe" in payload:
            os.environ.setdefault("TALEFORGE_SCENE_PROBE", "1" if payload["scene_probe"] else "0")
        if payload.get("exclude_niches"):
            os.environ.setdefault(
                "TALEFORGE_EXCLUDE_NICHES",
                ",".join(str(item) for item in payload["exclude_niches"] if str(item).strip()),
            )
        if payload.get("hf_references_repo"):
            os.environ.setdefault("HF_REFERENCES_REPO", str(payload["hf_references_repo"]))
        if payload.get("hf_repo_id"):
            os.environ.setdefault("HF_REPO_ID", str(payload["hf_repo_id"]))
        if payload.get("hf_writer_data_repo"):
            os.environ.setdefault("HF_WRITER_DATA_REPO", str(payload["hf_writer_data_repo"]))
        if payload.get("approved_reference_fingerprint"):
            os.environ.setdefault(
                "TALEFORGE_REFERENCE_FINGERPRINT",
                str(payload["approved_reference_fingerprint"]),
            )
        if payload.get("approved_reference_dataset"):
            os.environ.setdefault(
                "TALEFORGE_APPROVED_REFERENCE_DATASET",
                str(payload["approved_reference_dataset"]),
            )
        if payload.get("hf_references_revision"):
            os.environ["HF_REFERENCES_REVISION"] = str(payload["hf_references_revision"]).strip()
        if payload.get("strict_production") is True:
            os.environ["STRICT_PRODUCTION"] = "true"
            os.environ["APP_ENV"] = "production"
        else:
            os.environ.setdefault("STRICT_PRODUCTION", "false")
            os.environ.setdefault("APP_ENV", "development")


def load_attached_secrets() -> None:
    """Optional private dataset support; never prints values."""
    for secrets_file in sorted(INPUT.glob("*/secrets.json")):
        try:
            payload = json.loads(secrets_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        for key, value in payload.items():
            if isinstance(key, str) and isinstance(value, str):
                os.environ.setdefault(key, value)
        log(f"loaded optional secrets from {secrets_file.parent.name}")


def _find_code_root() -> Path | None:
    for app in sorted(INPUT.rglob("app")):
        if app.is_dir() and (app.parent / "scripts").is_dir():
            return app.parent
    return None


def _safe_extract_zip(archive_path: Path, destination: Path) -> None:
    """Extract Kaggle code archives without permitting ZIP path traversal."""
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve(strict=True)
    with zipfile.ZipFile(archive_path) as archive:
        members = archive.infolist()
        if len(members) > 10000:
            raise ValueError("code archive contains too many members")
        if sum(item.file_size for item in members) > 8 * 1024 * 1024 * 1024:
            raise ValueError("code archive exceeds the 8 GiB extraction limit")

        planned = []
        seen = set()
        for member in members:
            name = member.filename
            if not name or chr(0) in name or chr(92) in name:
                raise ValueError("code archive contains an invalid member path")
            if name.startswith("/"):
                raise ValueError("code archive contains an absolute path")
            normalized = name[:-1] if member.is_dir() and name.endswith("/") else name
            posix = PurePosixPath(normalized)
            windows = PureWindowsPath(normalized)
            parts = normalized.split("/")
            if (
                posix.is_absolute()
                or windows.is_absolute()
                or windows.drive
                or any(part in {"", ".", ".."} for part in parts)
            ):
                raise ValueError("code archive contains an unsafe member path")
            mode = (member.external_attr >> 16) & 0xFFFF
            file_type = stat.S_IFMT(mode)
            if file_type not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise ValueError("code archive contains a link or special file")
            target = root.joinpath(*parts)
            try:
                resolved = target.resolve(strict=False)
                resolved.relative_to(root)
            except (OSError, RuntimeError, ValueError) as exc:
                raise ValueError("code archive member escapes extraction root") from exc
            key = str(resolved)
            if key in seen:
                raise ValueError("code archive contains duplicate paths")
            seen.add(key)
            planned.append((member, resolved, member.is_dir() or stat.S_ISDIR(mode)))

        for member, target, is_dir in planned:
            if is_dir:
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member, "r") as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)


def unpack_code() -> None:
    candidates = sorted(INPUT.glob("*/taleforge-code.zip"))
    if not candidates:
        candidates = sorted(INPUT.glob("*/*.zip"))
    if candidates:
        REPO.mkdir(parents=True, exist_ok=True)
        _safe_extract_zip(candidates[0], REPO)
        log(f"unpacked {candidates[0].name} into {REPO}")
        return
    source = _find_code_root()
    if source is None:
        raise FileNotFoundError(
            "taleforge-code.zip or an unzipped code dataset was not attached to this kernel"
        )
    REPO.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, REPO, dirs_exist_ok=True)
    log(f"copied {source} into {REPO}")


def discover_approved_reference_pack() -> Path:
    """Locate and cryptographically revalidate the exact human-approved private reference pack."""
    fingerprint = os.getenv("TALEFORGE_REFERENCE_FINGERPRINT", "").strip().lower()
    dataset_id = os.getenv("TALEFORGE_APPROVED_REFERENCE_DATASET", "").strip()
    if len(fingerprint) != 64 or any(char not in "0123456789abcdef" for char in fingerprint):
        raise RuntimeError("publication requires a valid human-approved reference SHA-256")
    if "/" not in dataset_id:
        raise RuntimeError("publication requires the exact approved Kaggle reference dataset id")
    dataset_slug = dataset_id.rsplit("/", 1)[-1]
    reference_root = (INPUT / dataset_slug / "reference_pack").resolve(strict=True)
    manifest_path = reference_root / "reference_manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError("the approved reference dataset has no reference_manifest.json")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise RuntimeError("approved reference manifest must be a JSON object")
    root = reference_root.resolve(strict=True)

    def rebase(raw: object) -> str:
        if not isinstance(raw, str) or not raw.strip():
            raise RuntimeError("approved reference manifest contains an empty asset path")
        value = raw.strip().replace("\\\\", "/")
        posix = PurePosixPath(value)
        windows = PureWindowsPath(value)
        if (
            "\\x00" in value
            or posix.is_absolute()
            or windows.drive
            or any(part in {"", ".", ".."} for part in posix.parts)
        ):
            raise RuntimeError("approved reference manifest contains an unsafe asset path")
        resolved = (root / Path(*posix.parts)).resolve(strict=True)
        resolved.relative_to(root)
        if not resolved.is_file():
            raise RuntimeError("approved reference asset is not a file")
        return str(resolved)

    sheet = manifest.get("sheet") or {}
    if sheet.get("path"):
        sheet["path"] = rebase(sheet["path"])
    for character in manifest.get("characters") or []:
        for view in ("close", "medium", "full"):
            for entry in (character.get("images") or {}).get(view) or []:
                if not isinstance(entry, dict):
                    raise RuntimeError("approved reference manifest contains a malformed image entry")
                entry["path"] = rebase(entry.get("path"))

    sys.path.insert(0, str(REPO))
    from app.services.publication_gate_service import PublicationGateService

    current_fingerprint = PublicationGateService.reference_pack_fingerprint(manifest)
    approval = manifest.get("approval") or {}
    if (
        manifest.get("approved") is not True
        or approval.get("method") != "manual_visual_review"
        or approval.get("pack_fingerprint") != fingerprint
        or current_fingerprint != fingerprint
    ):
        raise RuntimeError("mounted reference pack does not match the human-approved fingerprint")
    gate = PublicationGateService.reference_approval(manifest)
    if gate.get("passed") is not True:
        raise RuntimeError(f"human-approved reference pack failed verification: {gate.get('reason')}")
    _verify_approved_scene_probe(reference_root)

    # Kaggle input datasets are read-only; writable normalization happens in build().
    return root


def _verify_approved_scene_probe(reference_root: Path) -> dict:
    """Verify the exact three scene images and review report that the owner approved."""
    reference_root = Path(reference_root).resolve(strict=True)
    approval_root = reference_root.parent
    manifest_path = reference_root / "reference_manifest.json"
    report_path = approval_root / "scene_probe_report.json"
    scene_art_root = approval_root / "scene_art"

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    approval = manifest.get("approval") or {}
    expected_report_sha = str(approval.get("scene_probe_sha256") or "").strip().lower()
    if len(expected_report_sha) != 64:
        raise RuntimeError("human approval is missing the scene-probe report fingerprint")
    actual_report_sha = hashlib.sha256(report_path.read_bytes()).hexdigest()
    if actual_report_sha != expected_report_sha:
        raise RuntimeError("scene probe report changed after human approval")

    report = json.loads(report_path.read_text(encoding="utf-8"))
    reviews = report.get("reviews") or []
    if report.get("status") != "PASS" or report.get("failures") != 0 or len(reviews) != 3:
        raise RuntimeError("approved scene probe must contain exactly three passing scene reviews")

    approved = approval.get("scene_probe_reviews") or []
    if len(approved) != 3:
        raise RuntimeError("human approval must bind exactly three scene image digests")
    approved_by_page = {
        int(item.get("page") or 0): item
        for item in approved
        if isinstance(item, dict)
    }
    report_by_page = {
        int(item.get("page") or 0): item
        for item in reviews
        if isinstance(item, dict)
    }
    if len(approved_by_page) != 3 or set(approved_by_page) != set(report_by_page):
        raise RuntimeError("approved scene probe page coverage does not match its report")

    verified = []
    for page_number in sorted(approved_by_page):
        expected = approved_by_page[page_number]
        review = report_by_page[page_number]
        if review.get("passed") is not True:
            raise RuntimeError(f"scene probe page {page_number} did not pass its visual review")
        filename = str(expected.get("filename") or "").strip()
        expected_sha = str(expected.get("sha256") or "").strip().lower()
        if (
            not filename
            or Path(filename).name != filename
            or len(expected_sha) != 64
            or any(char not in "0123456789abcdef" for char in expected_sha)
        ):
            raise RuntimeError("human approval contains an invalid scene image digest")
        report_sha = str(review.get("image_sha256") or "").strip().lower()
        if report_sha != expected_sha:
            raise RuntimeError(f"scene probe page {page_number} digest does not match the approved report")
        image_path = (scene_art_root / filename).resolve(strict=True)
        image_path.relative_to(scene_art_root.resolve(strict=True))
        if not image_path.is_file():
            raise RuntimeError(f"approved scene image for page {page_number} is missing")
        actual_sha = hashlib.sha256(image_path.read_bytes()).hexdigest()
        if actual_sha != expected_sha:
            raise RuntimeError(f"approved scene image for page {page_number} changed after human review")
        verified.append({
            "page": page_number,
            "filename": filename,
            "sha256": actual_sha,
        })
    return {"status": "PASS", "reviews": verified}


def install_system_tools() -> None:
    env = os.environ.copy()
    env["DEBIAN_FRONTEND"] = "noninteractive"
    subprocess.run(
        ["apt-get", "update"],
        env=env,
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    subprocess.run(
        [
            "apt-get", "install", "-y", "--no-install-recommends",
            "ghostscript", "poppler-utils", "qpdf", "default-jre-headless",
        ],
        env=env,
        check=False,
    )


def install_ml_dependencies() -> None:
    run(
        [
            sys.executable, "-m", "pip", "install", "-q",
            "diffusers>=0.31", "transformers>=4.44", "accelerate>=0.34",
            "safetensors", "peft", "huggingface_hub>=0.26,<1",
            "spandrel>=0.4,<0.5", "einops", "language_tool_python>=2.9",
        ],
        cwd=REPO,
    )


def _base_env() -> dict:
    env = os.environ.copy()
    env.setdefault("PYTHONUNBUFFERED", "1")
    env.setdefault("HF_HOME", "/kaggle/temp/hf_cache")
    env["PYTHONPATH"] = str(REPO)
    return env


def _start_ollama(model: str = "gemma4:31b-it-q4_K_M", gpu_visible: str = "0"):
    from app.services.ollama_runtime_service import (
        OllamaServer,
        discover_shelf,
        prepare_model_tree,
    )

    shelf = discover_shelf(INPUT, os.getenv("TALEFORGE_OLLAMA_SHELF", "").strip() or None, model=model)
    tree = prepare_model_tree(
        shelf, Path(os.getenv("OLLAMA_MODELS", "/kaggle/temp/ollama_models"))
    )
    server = OllamaServer(
        binary=tree.binary,
        models_dir=tree.models_dir,
        model=model,
        gpu_visible=gpu_visible,
        log_path=WORK / "ollama.log",
    )
    server.start()
    server.require_model()
    return server, tree


def _activate_llm(server) -> dict:
    from app.services.ollama_runtime_service import ollama_environment

    llm_env = ollama_environment(server)
    for key in ("LLM_PROVIDER", "LLM_BASE_URL", "LLM_MODEL", "LLM_TEMPERATURE",
                "LLM_TOP_P", "LLM_TOP_K", "LLM_NUM_CTX", "LLM_TIMEOUT", "LLM_THINK",
                "CUDA_VISIBLE_DEVICES"):
        if key in llm_env:
            os.environ[key] = llm_env[key]
    return llm_env


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _record_rejected_story(out: Path, timings: dict) -> None:
    """Keep a rejected manuscript in production memory so the next draft learns."""
    from app.services.production_lessons_service import ProductionLessonsService

    rejected = out / "rejected_manuscript.json"
    if not rejected.exists():
        return
    try:
        payload = json.loads(rejected.read_text(encoding="utf-8"))
        store = ProductionLessonsService(path=REPO / "production_lessons.json")
        store.record(
            ProductionLessonsService.entry_from_reports(
                payload,
                {"status": "rejected", "publication_ready": False},
                {"timings": timings, "seconds": round(time.time() - JOB_STARTED, 1)},
            )
        )
        store.upload()
        log("recorded rejected manuscript in production lessons")
    except Exception as exc:  # noqa: BLE001 - lessons must not mask the writer failure
        log(f"rejected lessons warning: {type(exc).__name__}: {exc}")


def _prepare_story(out: Path, timings: dict) -> Path:
    """Market evidence -> opportunity -> brand-new idea -> manuscript."""
    sys.path.insert(0, str(REPO))
    from app.services.diversity_registry_service import DiversityRegistryService
    from app.services.idea_service import IdeaService
    from app.services.llm_client import get_llm
    from app.services.market_data_service import MarketDataService
    from app.services.market_opportunity_service import MarketOpportunityService
    from app.services.market_research_service import MarketResearchService
    from app.services.output_history_service import OutputHistoryService
    from app.services.production_lessons_service import ProductionLessonsService

    market_dir = REPO / "data" / "market"
    market_started = time.perf_counter()
    try:
        synced = MarketDataService(str(market_dir)).sync(provider="auto")
        log(f"market data: {synced.rows} parsed titles from {synced.provider}")
    except Exception as exc:  # noqa: BLE001 - public catalogues can be unavailable
        log(f"market sync warning: {type(exc).__name__}: {exc}")
    timings["market_s"] = round(time.perf_counter() - market_started, 2)

    market = MarketResearchService(str(market_dir))
    history = OutputHistoryService().snapshot()
    registry = DiversityRegistryService().load(history=history)
    recent_niches = registry.recent_niches(2)
    requested_exclusions = [
        item.strip()
        for item in os.getenv("TALEFORGE_EXCLUDE_NICHES", "").split(",")
        if item.strip()
    ]
    excluded_niches = list(dict.fromkeys(recent_niches + requested_exclusions))
    opportunity = MarketOpportunityService().build(
        market,
        history,
        age_min=3,
        age_max=5,
        excluded_tropes=excluded_niches,
    )
    opportunity.write(out / "market_opportunity.json")

    lessons = ProductionLessonsService(path=REPO / "production_lessons.json").summary()
    idea_started = time.perf_counter()
    llm = get_llm()
    llm.require_writer_model()
    idea = IdeaService().generate_with_llm(
        llm,
        opportunity.to_dict(),
        existing_titles=registry.titles,
        existing_characters=registry.characters,
        age_min=3,
        age_max=5,
        forbidden_niches=excluded_niches,
        forbidden_refrains=registry.refrains,
        lessons=lessons,
    )
    timings["idea_s"] = round(time.perf_counter() - idea_started, 2)
    _write_json(out / "idea.json", idea)
    log(f"new idea: {idea.get('title')}")

    manuscript = out / "manuscript.json"
    story_env = _base_env()
    story_env["APP_ENV"] = "production"
    story_env["STRICT_PRODUCTION"] = "1"
    write_started = time.perf_counter()
    try:
        run(
            [
                sys.executable, "scripts/write_book.py",
                "--idea-json", str(out / "idea.json"),
                "--max-spreads", "13",
                "--total-pages", "32",
                "--market-dir", str(market_dir),
                "--out", str(manuscript),
            ],
            cwd=REPO,
            env=story_env,
        )
    except Exception:
        timings["write_s"] = round(time.perf_counter() - write_started, 2)
        _record_rejected_story(out, timings)
        raise
    timings["write_s"] = round(time.perf_counter() - write_started, 2)
    try:
        written = json.loads(manuscript.read_text(encoding="utf-8"))
        registry.record(idea, written.get("brief") or {}, niches=opportunity.tropes)
        log(f"diversity registry recorded: {idea.get('title')}")
    except Exception as exc:  # noqa: BLE001 - registry write must not hide a valid book
        log(f"diversity registry warning: {type(exc).__name__}: {exc}")
    return manuscript


def _publication_env() -> dict:
    env = _base_env()
    env.setdefault("APP_ENV", "production")
    env.setdefault("STRICT_PRODUCTION", "1")
    env.setdefault("IMAGE_PROVIDER", "diffusers")
    env.setdefault("IMAGE_MODEL", "stabilityai/stable-diffusion-xl-base-1.0")
    env.setdefault("IMAGE_IP_ADAPTER", "h94/IP-Adapter")
    env.setdefault("IMAGE_IP_ADAPTER_WEIGHTS", "ip-adapter-plus_sdxl_vit-h.safetensors")
    env.setdefault("IMAGE_IP_ADAPTER_SCALE", "0.75")
    env.setdefault("IMAGE_CONTROLNET", "diffusers/controlnet-canny-sdxl-1.0")
    env.setdefault("IMAGE_CONTROLNET_TYPE", "canny")
    env.setdefault("IMAGE_CONTROLNET_WEIGHT", "0.55")
    env.setdefault("IMAGE_VISUAL_REVIEW", "1")
    env.setdefault("IMAGE_DEVICE", "cuda")
    env.setdefault("IMAGE_DTYPE", "float16")
    env.setdefault("IMAGE_MAX_SIDE", "1024")
    env.setdefault("IMAGE_OFFLOAD", "sequential")
    env.setdefault("IMAGE_REQUIRE_GPU", "1")
    env.setdefault("IMAGE_SUPERRES", "1")
    env.setdefault("IMAGE_SUPERRES_MODEL", "anime")
    env.setdefault("IMAGE_SUPERRES_TILE", "512")
    env.setdefault("IMAGE_SUPERRES_OVERLAP", "64")
    return env


def _reference_pack_status(out: Path) -> tuple[bool, str]:
    """Re-run the human approval gate; a legacy approved flag is not sufficient."""
    manifest_path = out / "references" / "reference_manifest.json"
    if not manifest_path.is_file():
        return False, "reference manifest is missing"
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return False, "reference manifest must contain a JSON object"
        sys.path.insert(0, str(REPO))
        from app.services.publication_gate_service import PublicationGateService
        result = PublicationGateService.reference_approval(payload)
    except (OSError, ValueError, RuntimeError) as exc:
        return False, f"reference approval could not be revalidated: {type(exc).__name__}"
    if result.get("passed") is True:
        return True, "human-approved reference pack verified"
    return False, str(result.get("reason") or "human approval verification failed")


def _run_visual_review(out: Path) -> dict:
    run(
        [
            sys.executable, "scripts/visual_review.py",
            "--book", str(out / "manuscript.json"),
            "--art-dir", str(out / "art"),
            "--scene-manifest", str(out / "scene_prompts.json"),
            "--out", str(out / "visual_review.json"),
            "--report", str(out / "release_report.json"),
        ],
        cwd=REPO,
        env=_base_env(),
        check=False,
    )
    path = out / "visual_review.json"
    if not path.exists():
        return {"passed": False, "failures": [{"page": 0, "defects": ["visual review did not run"]}]}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"passed": False, "failures": [{"page": 0, "defects": ["unreadable visual review"]}]}


def _regenerate_failed_pages(out: Path, review: dict) -> None:
    failures = [int(item.get("page", 0)) for item in review.get("failures") or [] if item.get("page")]
    if not failures:
        return
    from app.services.scene_quality_service import SceneQualityService

    manifest = out / "references" / "reference_manifest.json"
    scene_manifest = {}
    scene_path = out / "scene_prompts.json"
    if scene_path.exists():
        try:
            scene_manifest = json.loads(scene_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            scene_manifest = {}
    book = {}
    if (out / "manuscript.json").exists():
        try:
            book = json.loads((out / "manuscript.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            book = {}
    repair_plan = SceneQualityService().repair_plan(review, scene_manifest, book)
    if not repair_plan:
        raise RuntimeError(
            "visual review failed but no directed repair plan could be produced; refusing to continue"
        )
    repair_path = SceneQualityService.write(repair_plan, out / "repair_plan.json")
    log(f"directed repair plan: {sorted(repair_plan)} -> {repair_path}")
    command = [
        sys.executable, "scripts/generate_scenes.py",
        "--book", str(out / "manuscript.json"),
        "--generate",
        "--art-dir", str(out / "art"),
        "--out", str(out / "scene_prompts.json"),
        "--reference-manifest", str(manifest),
        "--repair-plan", str(repair_path),
        "--max-spreads", "13",
    ]
    limit = max(1, int(os.getenv("VISUAL_REGEN_LIMIT", "24") or 24))
    # A right-hand spread page reuses the left-hand page's single image.
    # SceneQualityService maps such failures back to that shared anchor; only
    # the repair-plan keys can safely be sent to --only-page.
    selected = sorted(repair_plan)[:limit]
    for page in selected:
        command.extend(["--only-page", str(page)])
    log(f"regenerating flagged pages: {selected}")
    run(command, cwd=REPO, env=_publication_env(), check=False)


def _rebuild_pack(out: Path, manuscript: Path) -> int:
    """Re-run prepress/EPUB with regenerated art; the visual gate is updated afterwards."""
    command = [
        sys.executable, "scripts/produce_full_book.py",
        "--manuscript", str(manuscript),
        "--art-dir", str(out / "art"),
        "--references-dir", str(out / "references"),
        "--visual-review", str(out / "visual_review.json"),
        "--engine", "sdxl",
        "--max-spreads", "13",
        "--skip-editions",
        "--skip-proofreading",
        "--editions-report", str(out / "editions_report.json"),
        "--out", str(out),
    ]
    return run(command, cwd=REPO, env=_publication_env(), check=False)


def _prepare_text(out: Path, timings: dict) -> int:
    """Proofread and build every language edition while Ollama is still loaded."""
    started = time.perf_counter()
    code = run(
        [
            sys.executable, "scripts/prepare_book.py",
            "--manuscript", str(out / "manuscript.json"),
            "--out", str(out),
            "--art-dir", str(out / "art"),
            "--max-spreads", "13",
        ],
        cwd=REPO,
        env=_base_env(),
        check=False,
    )
    timings["text_s"] = round(time.perf_counter() - started, 2)
    return code


def _run_scene_probe(out: Path, plan, timings: dict) -> tuple[int, dict]:
    """Generate references plus three contrasting scenes, then review with Gemma."""
    from app.services.ollama_runtime_service import cleanup_cuda

    env = _publication_env()
    env["CUDA_VISIBLE_DEVICES"] = plan.art_visible or "0"
    ref_code = run(
        [
            sys.executable, "scripts/generate_references.py",
            "--book", str(out / "manuscript.json"),
            "--out", str(out / "references"),
            "--seed", "7000",
            "--max-retries", "2",
        ],
        cwd=REPO,
        env=env,
        check=False,
    )
    if ref_code != 0:
        _write_failure_report(out, "probe_references", "probe reference generation failed", timings)
        return 1, {"status": "FAIL", "publication_ready": False,
                   "stage": "probe_references", "timings": timings}
    generate_code = run(
        [
            sys.executable, "scripts/scene_probe.py",
            "--book", str(out / "manuscript.json"),
            "--art-dir", str(out / "art"),
            "--reference-manifest", str(out / "references" / "reference_manifest.json"),
            "--pages", "1,2,8",
            "--out", str(out / "scene_probe_report.json"),
            "--generate-only",
        ],
        cwd=REPO,
        env=env,
        check=False,
    )
    if generate_code != 0:
        _write_failure_report(out, "probe_scenes", "probe scene generation failed", timings)
        return 1, {"status": "FAIL", "publication_ready": False,
                   "stage": "probe_scenes", "timings": timings}

    server, _ = _start_ollama(gpu_visible=plan.visual_visible or "0")
    try:
        _activate_llm(server)
        review_code = run(
            [
                sys.executable, "scripts/scene_probe.py",
                "--book", str(out / "manuscript.json"),
                "--art-dir", str(out / "art"),
                "--reference-manifest", str(out / "references" / "reference_manifest.json"),
                "--pages", "1,2,8",
                "--out", str(out / "scene_probe_report.json"),
                "--review-only",
            ],
            cwd=REPO,
            env=_base_env(),
            check=False,
        )
    finally:
        server.unload()
        server.stop()
        cleanup_cuda()
    try:
        report = json.loads((out / "scene_probe_report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        _write_failure_report(
            out, "probe_review", f"probe review report unreadable: {type(exc).__name__}", timings
        )
        return 1, {"status": "FAIL", "publication_ready": False,
                   "stage": "probe_review", "timings": timings}
    report["status"] = "PASS" if review_code == 0 else "FAIL"
    report["publication_ready"] = False
    report["timings"] = timings
    _write_json(out / "release_report.json", report)
    return (0 if review_code == 0 else 1), report


def _write_failure_report(out: Path, stage: str, error: str, timings: dict) -> None:
    out.mkdir(parents=True, exist_ok=True)
    _write_json(
        out / "release_report.json",
        {
            "status": "FAIL",
            "publication_ready": False,
            "stage": stage,
            "error": error,
            "failures": [error],
            "timings": timings,
        },
    )


def build() -> tuple[int, dict]:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    env = _base_env()
    demo = os.getenv("TALEFORGE_KAGGLE_DEMO", "").strip().lower() in ("1", "true", "yes")
    story_only = os.getenv("TALEFORGE_STORY_ONLY", "").strip().lower() in ("1", "true", "yes")
    if demo:
        env.setdefault("APP_ENV", "development")
        env.setdefault("STRICT_PRODUCTION", "false")
        command = [
            sys.executable, "scripts/produce_full_book.py",
            "--demo", "--no-llm",
            "--out", str(OUTPUT / "full-auto"),
        ]
        log("production mode: demo")
        result = subprocess.run(command, cwd=str(REPO), env=env, check=False)
        report_path = OUTPUT / "full-auto" / "release_report.json"
        report = {}
        if report_path.exists():
            try:
                report = json.loads(report_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                report = {}
        return result.returncode, report

    out = OUTPUT / "full-auto"
    sys.path.insert(0, str(REPO))
    from app.services.ollama_runtime_service import cleanup_cuda, plan_gpus
    from app.services.production_lessons_service import ProductionLessonsService

    timings: dict = {}
    probe_mode = os.getenv("TALEFORGE_SCENE_PROBE", "").strip().lower() in ("1", "true", "yes")
    if not probe_mode and not story_only:
        source_reference_dir = Path(
            os.getenv("TALEFORGE_APPROVED_REFERENCE_DIR", "").strip()
        ).resolve(strict=True)
        reference_dir = out / "references"
        shutil.rmtree(reference_dir, ignore_errors=True)
        shutil.copytree(source_reference_dir, reference_dir)
        manifest_path = reference_dir / "reference_manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        root = reference_dir.resolve(strict=True)

        def resolve_reference_asset(raw: object) -> str:
            if not isinstance(raw, str) or not raw.strip():
                raise RuntimeError("approved reference manifest contains an empty image path")
            value = raw.strip().replace("\\\\", "/")
            posix = PurePosixPath(value)
            windows = PureWindowsPath(value)
            if (
                "\\x00" in value
                or posix.is_absolute()
                or windows.drive
                or any(part in {"", ".", ".."} for part in posix.parts)
            ):
                raise RuntimeError("approved reference manifest contains an unsafe relative path")
            resolved = (root / Path(*posix.parts)).resolve(strict=True)
            resolved.relative_to(root)
            if not resolved.is_file():
                raise RuntimeError("approved reference asset is not a file")
            return str(resolved)

        sheet = manifest.get("sheet") or {}
        if sheet.get("path"):
            sheet["path"] = resolve_reference_asset(sheet["path"])
        for character in manifest.get("characters") or []:
            for view in ("close", "medium", "full"):
                for entry in (character.get("images") or {}).get(view) or []:
                    if not isinstance(entry, dict):
                        raise RuntimeError("approved reference manifest contains a malformed image entry")
                    entry["path"] = resolve_reference_asset(entry.get("path"))

        from app.services.publication_gate_service import PublicationGateService
        fingerprint = os.getenv("TALEFORGE_REFERENCE_FINGERPRINT", "").strip().lower()
        current_fingerprint = PublicationGateService.reference_pack_fingerprint(manifest)
        if current_fingerprint != fingerprint:
            raise RuntimeError("reference assets changed after manual approval")
        gate = PublicationGateService.reference_approval(manifest)
        if gate.get("passed") is not True:
            raise RuntimeError(f"approved reference pack failed revalidation: {gate.get('reason')}")
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        os.environ["TALEFORGE_APPROVED_REFERENCE_DIR"] = str(reference_dir)
    plan = plan_gpus(dual=os.getenv("TALEFORGE_DUAL_GPU", "").strip().lower() in ("1", "true", "yes"))
    _write_json(WORK / "gpu_plan.json", plan.to_dict())
    server, tree = _start_ollama(gpu_visible=plan.writer_visible or "0")
    _write_json(WORK / "ollama_tree.json", tree.to_dict())
    try:
        _activate_llm(server)
        manuscript = _prepare_story(out, timings)
        if story_only:
            written = json.loads(manuscript.read_text(encoding="utf-8"))
            craft = written.get("craft") or {}
            review = written.get("review") or {}
            story_report = {
                "status": "story_only_complete",
                "publication_ready": False,
                "manuscript": str(manuscript),
                "model": written.get("model"),
                "provider": written.get("provider"),
                "title": written.get("title"),
                "pages": len(written.get("pages") or []),
                "editorial": review.get("score"),
                "craft": craft.get("score"),
                "art_generated": False,
                "pdf_generated": False,
                "epub_generated": False,
                "timings": timings,
            }
            lessons_store = ProductionLessonsService(path=REPO / "production_lessons.json")
            lessons_store.record(
                ProductionLessonsService.entry_from_reports(
                    written,
                    story_report,
                    {"timings": timings, "seconds": round(time.time() - JOB_STARTED, 1)},
                )
            )
            lessons_store.upload()
            _write_json(out / "story_only_report.json", story_report)
            log("story-only run complete: no art, PDF, or EPUB was generated")
            return 0, story_report
        probe_mode = os.getenv("TALEFORGE_SCENE_PROBE", "").strip().lower() in ("1", "true", "yes")
        if not probe_mode:
            text_code = _prepare_text(out, timings)
            if text_code != 0:
                _write_failure_report(
                    out, "text_editions", "text/edition preparation failed", timings
                )
                return 1, {"status": "FAIL", "publication_ready": False,
                           "error": "text/edition preparation failed", "timings": timings}
    finally:
        server.unload()
        server.stop()
        cleanup_cuda()

    if probe_mode:
        return _run_scene_probe(out, plan, timings)

    env = _publication_env()
    env["CUDA_VISIBLE_DEVICES"] = plan.art_visible or "0"
    approved_reference_dir = os.getenv("TALEFORGE_APPROVED_REFERENCE_DIR", "").strip()
    if not approved_reference_dir or not Path(approved_reference_dir).is_dir():
        _write_failure_report(
            out, "reference_approval",
            "the exact human-approved private reference pack was not mounted",
            timings,
        )
        return 1, {
            "status": "FAIL",
            "publication_ready": False,
            "error": "human-approved reference pack is missing",
            "timings": timings,
        }
    command = [
        sys.executable, "scripts/produce_full_book.py",
        "--manuscript", str(manuscript),
        "--references-dir", approved_reference_dir,
        "--engine", "sdxl",
        "--max-spreads", "13",
        "--skip-editions",
        "--skip-proofreading",
        "--editions-report", str(out / "editions_report.json"),
        "--out", str(out),
    ]
    log("production mode: publication")
    result = subprocess.run(command, cwd=str(REPO), env=env, check=False)

    approved, reason = _reference_pack_status(out)
    if not approved:
        log(f"stopping early: {reason}")
        _write_failure_report(out, "reference_approval", reason, timings)
        return 1, {
            "status": "blocked",
            "publication_ready": False,
            "error": reason,
            "reference_manifest": str(out / "references" / "reference_manifest.json"),
        }

    review = {}
    rebuilt = False
    server, _ = _start_ollama(gpu_visible=plan.visual_visible or "0")
    try:
        _activate_llm(server)
        review = _run_visual_review(out)
        if not review.get("passed"):
            server.unload()
            server.stop()
            _regenerate_failed_pages(out, review)
            _rebuild_pack(out, manuscript)
            rebuilt = True
            server, _ = _start_ollama(gpu_visible=plan.visual_visible or "0")
            _activate_llm(server)
            review = _run_visual_review(out)
        if review.get("passed") and not rebuilt:
            # Refresh the gate with the visual-review report so a clean review
            # can actually promote the pack to publication-ready.
            _rebuild_pack(out, manuscript)
    finally:
        server.unload()
        server.stop()
        cleanup_cuda()

    report_path = out / "release_report.json"
    report = {}
    if report_path.exists():
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            report = {}
    report["visual_review"] = review
    report["timings"] = {**timings, **(report.get("timings") or {})}
    report["timings"]["job_total_s"] = round(time.time() - JOB_STARTED, 1)
    if review and not review.get("passed"):
        report["publication_ready"] = False
    try:
        written = json.loads(manuscript.read_text(encoding="utf-8"))
        lessons_store = ProductionLessonsService(path=REPO / "production_lessons.json")
        lessons_store.record(
            ProductionLessonsService.entry_from_reports(
                written,
                report,
                {"timings": timings, "seconds": round(time.time() - JOB_STARTED, 1)},
            )
        )
        lessons_store.upload()
    except Exception as exc:  # noqa: BLE001 - lessons must never hide a valid pack
        log(f"production lessons warning: {type(exc).__name__}: {exc}")
    final_code = 0 if report.get("status") == "PASS" and report.get("publication_ready") else result.returncode
    return final_code, report


def publish_references() -> None:
    if not os.getenv("HF_TOKEN", "").strip():
        log("HF_TOKEN is not available inside the kernel; the GitHub Action mirrors references")
        return
    manifest = OUTPUT / "full-auto" / "references" / "reference_manifest.json"
    if not manifest.exists():
        log("no reference manifest to publish")
        return
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not payload.get("approved"):
        log("reference pack is not approved; skipping Hugging Face mirror")
        return
    run(
        [
            sys.executable, "scripts/references_hf.py", "upload",
            "--manifest", str(manifest),
            "--repo", os.getenv("HF_REFERENCES_REPO", "auto"),
        ],
        cwd=REPO,
        check=False,
    )


def publish_writer_feedback() -> None:
    if not os.getenv("HF_TOKEN", "").strip():
        log("HF_TOKEN is not available inside the kernel; the GitHub Action mirrors writer feedback")
        return
    try:
        from app.services.writer_feedback_service import WriterFeedbackService

        result = WriterFeedbackService(path=REPO / "data" / "writer_feedback.jsonl").upload()
        log(f"writer feedback mirror: {result}")
    except Exception as exc:  # noqa: BLE001 - feedback must not hide a valid book
        log(f"writer feedback mirror warning: {type(exc).__name__}: {exc}")


def publish_outputs(report: dict) -> None:
    """Mirror the approved pack to Hugging Face from inside the kernel."""
    if not report.get("publication_ready"):
        log("publication gate did not pass; skipping Hugging Face output mirror")
        return
    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        log("HF_TOKEN is not available inside the kernel; use the local fetch path")
        return
    repo = os.getenv("HF_REPO_ID", "").strip()
    if not repo:
        log("HF_REPO_ID is not set; skipping Hugging Face output mirror")
        return
    try:
        from huggingface_hub import HfApi

        api = HfApi(token=token)
        if repo == "auto":
            user = api.whoami().get("name", "")
            if not user:
                log("could not determine Hugging Face user; skipping output mirror")
                return
            repo = f"{user}/taleforge-outputs"
        api.create_repo(repo_id=repo, repo_type="dataset", private=True, exist_ok=True)
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        api.upload_folder(
            folder_path=str(OUTPUT),
            repo_id=repo,
            repo_type="dataset",
            path_in_repo=f"runs/{stamp}",
            commit_message="TaleForge approved publication output",
        )
        log(f"outputs mirrored: https://huggingface.co/datasets/{repo}/tree/main/runs/{stamp}")
    except Exception as exc:  # noqa: BLE001 - mirror must not hide a valid pack
        log(f"output mirror warning: {type(exc).__name__}: {exc}")


def archive_output() -> Path:
    base = WORK / "taleforge-full-auto-output"
    archive = shutil.make_archive(str(base), "zip", root_dir=str(WORK), base_dir="output")
    return Path(archive)


def _classify_run_result(run_type: str, exit_code: int, report: dict) -> tuple[str, str, bool]:
    """Separate execution completion from commercial publication readiness."""
    publication_ready = False
    if run_type == "publication":
        if (
            exit_code == 0
            and report.get("status") == "PASS"
            and report.get("publication_ready") is True
        ):
            return "complete", "", True
        return "failed", str(report.get("error") or "publication release gate did not pass"), False
    if run_type == "story_only":
        if exit_code == 0 and report.get("status") == "story_only_complete":
            return "complete", "", publication_ready
        return "failed", str(report.get("error") or "story-only run failed"), publication_ready
    if run_type in {"demo", "scene_probe"}:
        if (
            exit_code == 0
            and report.get("status") == "PASS"
            and report.get("publication_ready") is False
        ):
            return "complete", "", publication_ready
        return "failed", str(report.get("error") or f"{run_type} run failed"), publication_ready
    if exit_code == 0 and report.get("status") == "PASS":
        return "complete", "", publication_ready
    return "failed", str(report.get("error") or f"{run_type} job failed"), publication_ready


def main() -> int:
    started = JOB_STARTED
    status = "failed"
    error = ""
    archive = None
    publication_ready = False
    report: dict = {}
    run_type = "publication"
    try:
        load_job_config()
        load_attached_secrets()
        unpack_code()
        story_only = os.getenv("TALEFORGE_STORY_ONLY", "").strip().lower() in ("1", "true", "yes")
        demo = os.getenv("TALEFORGE_KAGGLE_DEMO", "").strip().lower() in ("1", "true", "yes")
        scene_probe = os.getenv("TALEFORGE_SCENE_PROBE", "").strip().lower() in ("1", "true", "yes")
        run_type = "story_only" if story_only else "demo" if demo else "scene_probe" if scene_probe else "publication"
        if not story_only:
            install_system_tools()
        run([sys.executable, "-m", "pip", "install", "-q", "-r", "requirements-lite.txt"], cwd=REPO)
        if run_type == "publication":
            approved_reference_dir = discover_approved_reference_pack()
            os.environ["TALEFORGE_APPROVED_REFERENCE_DIR"] = str(approved_reference_dir)
        if not story_only:
            install_ml_dependencies()
        code, report = build()
        status, error, publication_ready = _classify_run_result(run_type, code, report)
        # Machine-generated reference packs are probe material only. They do
        # not become approved simply because automated image metrics passed.
        if run_type == "publication" and status == "complete":
            publish_outputs(report)
        publish_writer_feedback()
        archive = archive_output()
    except Exception as exc:  # noqa: BLE001 - Kaggle needs a readable failure report
        error = f"{type(exc).__name__}: {exc}"
        log(error)
    finally:
        payload = {
            "status": status,
            "run_type": run_type,
            "publication_ready": publication_ready,
            "quality_gate": report.get("quality_gate"),
            "story_only": report if report.get("status") == "story_only_complete" else None,
            "error": error,
            "seconds": round(time.time() - started, 1),
            "timings": report.get("timings") or {},
            "archive": str(archive) if archive else "",
            "archive_bytes": archive.stat().st_size if archive and archive.exists() else 0,
            "files": sorted(
                str(path.relative_to(WORK))
                for path in WORK.rglob("*")
                if path.is_file()
            )[:200],
        }
        REPORT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        log(f"report: {REPORT}")
    return 0 if status == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
