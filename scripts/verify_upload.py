"""Prove that the repository is complete — locally or straight from GitHub.

    python scripts/verify_upload.py --path .                        # after git clone
    python scripts/verify_upload.py --path . --strict-books         # also require output/library
    GITHUB_TOKEN=ghp_... python scripts/verify_upload.py --remote havd58863-ui/taleforge-studio-v2

Exit code 0 = complete, 1 = something is missing.

The expected shape is a strict source-tree inventory: generated books in ``output/library``
are git-ignored by design, so they are reported separately instead of counting as missing.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess

import requests
from pathlib import Path
from typing import Dict, List, Set

EXPECTED_CORE_TOTAL = 256

# Directories whose file count must match exactly.
EXPECTED_BY_DIR: Dict[str, int] = {
    "app": 99,
    "scripts": 36,
    "docs": 21,
    "assets": 21,
    "tests": 34,
    ".github": 9,
    "kaggle": 10,
    "training": 2,
    "(root)": 24,
}

# Content folders that may grow after delivery; the expected count is a minimum.
VARIABLE_DIRS = {"training"}

# Placeholder folders — reported, never used to fail the check (git keeps only their READMEs).
OPTIONAL_DIRS = ("output", "secure_data", "vector_store")

CRITICAL: List[str] = [
    "AGENTS.md",
    ".agents/skills/brainstorming/SKILL.md",
    ".agents/skills/test-driven-development/SKILL.md",
    ".agents/skills/writing-plans/SKILL.md",
    ".agents/skills/requesting-code-review/SKILL.md",
    "docs/superpowers/plans/2026-12-27-agentic-engineering-toolchain.md",
    "docs/superpowers/plans/2026-12-28-ci-quality-security-gates.md",
    "docs/SECURITY_BANDIT_TRIAGE.md",
    "docs/SECURITY_CODEQL_TRIAGE.md",
    "docs/SECURITY_DEPENDENCY_EXCEPTIONS.md",
    "tests/test_http_security.py",
    "hf_revision.py",
    "requirements/locks/lite.txt",
    "requirements/locks/dev.txt",
    "scripts/check_locks.py",
    ".env.example",
    ".gitignore",
    ".gitattributes",
    ".dockerignore",
    "Dockerfile",
    "docker-compose.yml",
    "Makefile",
    "LICENSE",
    "README.md",
    "SECURITY.md",
    "requirements.txt",
    "requirements-lite.txt",
    "requirements-dev.txt",
    "requirements-optional.txt",
    "requirements-orchestration.txt",
    "requirements-ai-eval.txt",
    "pytest.ini",
    "run_server.py",
    "wsgi.py",
    "api_app.py",
    "database.py",
    "README-private.md",
    ".github/copilot-instructions.md",
    ".github/dependabot.yml",
    ".github/workflows/codeql.yml",
    ".github/workflows/ci.yml",
    ".github/workflows/kaggle-full-auto.yml",
    ".github/workflows/approve-reference-pack.yml",
    "scripts/approve_reference_pack.py",
    ".github/workflows/train-lora.yml",
    ".github/workflows/train-writer.yml",
    ".github/workflows/mirror-kaggle-artifacts.yml",
    "app/__init__.py",
    "app/config.py",
    "app/extensions.py",
    "app/models.py",
    "app/routes/api_routes.py",
    "app/routes/studio_routes.py",
    "app/content/library_texts.py",
    "app/services/studio_service.py",
    "app/services/job_service.py",
    "app/services/prefect_orchestration_service.py",
    "app/templates/studio_base.html",
    "app/templates/studio_dashboard.html",
    "app/templates/studio_login.html",
    "app/templates/studio_project.html",
    "app/static/css/studio.css",
    "app/static/js/studio.js",
    "app/services/story_director_service.py",
    "app/services/story_writer_service.py",
    "app/services/diversity_registry_service.py",
    "app/services/manuscript_quality_service.py",
    "app/services/editorial_review_service.py",
    "app/services/market_research_service.py",
    "app/services/series_service.py",
    "app/services/language_policy.py",
    "app/services/image_prompt_compiler.py",
    "app/services/image_engine_service.py",
    "app/services/super_resolution_service.py",
    "app/services/print_image_service.py",
    "app/services/bilingual_service.py",
    "app/services/llm_client.py",
    "app/services/render_service.py",
    "app/services/page_layout_service.py",
    "app/services/quality_service.py",
    "app/services/text_layout_service.py",
    "app/services/fonts.py",
    "app/services/book_structure_service.py",
    "app/services/line_art_service.py",
    "app/services/placeholder_art_service.py",
    "app/services/prepress_service.py",
    "app/services/lora_trainer_service.py",
    "app/services/publication_gate_service.py",
    "app/services/character_reference_service.py",
    "app/services/character_card_service.py",
    "app/services/writer_feedback_service.py",
    "app/services/character_consistency_service.py",
    "app/services/scene_director_service.py",
    "app/services/scene_quality_service.py",
    "app/services/visual_style_bible_service.py",
    "app/services/ebook_service.py",
    "app/services/export_service.py",
    "app/services/metadata_service.py",
    "app/services/art_pipeline_service.py",
    "app/services/market_data_service.py",
    "app/services/niche_service.py",
    "app/services/story_ingest_service.py",
    "scripts/market_brief.py",
    "docs/MARKET.md",
    "docs/examples/niche_brief.md",
    "scripts/evaluate_manuscript_llm.py",
    "scripts/produce_library.py",
    "scripts/write_book.py",
    "scripts/ideate.py",
    "scripts/generate_scenes.py",
    "scripts/print_prep.py",
    "scripts/produce_book.py",
    "scripts/produce_full_book.py",
    "scripts/train_character_lora.py",
    "scripts/preflight.py",
    "scripts/bench_writers.py",
    "scripts/smoke_test.py",
    "scripts/verify_upload.py",
    "scripts/verify_local.py",
    "scripts/start_prefect_server.sh",
    "scripts/start_tailscale_ui.sh",
    "scripts/tailscale_watchdog.sh",
    "scripts/colab_bootstrap.sh",
    "scripts/kaggle_runner.py",
    "scripts/quality_gate.py",
    "scripts/upload_lora.py",
    "scripts/generate_references.py",
    "scripts/references_hf.py",
    "scripts/build_editions.py",
    "scripts/writer_data_hf.py",
    "scripts/train_writer_lora.py",
    "kaggle/jobs/full-auto/kernel-metadata.json",
    "kaggle/jobs/full-auto/main.py",
    "kaggle/jobs/full-auto/README.md",
    "kaggle/jobs/train-lora/kernel-metadata.json",
    "kaggle/jobs/train-lora/main.py",
    "kaggle/jobs/train-lora/README.md",
    "kaggle/jobs/train-writer/kernel-metadata.json",
    "kaggle/jobs/train-writer/main.py",
    "kaggle/jobs/train-writer/README.md",
    "training/characters/README.md",
    "tests/test_app.py",
    "tests/test_phase1_trade_contract.py",
    "tests/test_phase2_writer_craft.py",
    "tests/test_phase3_art_consistency.py",
    "tests/test_diversity_quality.py",
    "tests/test_phase4_prepress.py",
    "tests/test_phase5_digital.py",
    "tests/test_phase1_scene_routing.py",
    "tests/test_phase6_release_readiness.py",
    "tests/test_phase7_sdxl_lora.py",
    "tests/test_web_dashboard.py",
    "tests/test_phase9_studio_pro.py",
    "tests/test_production_security.py",
    "tests/test_kaggle_runner.py",
    "tests/test_ollama_runtime.py",
    "tests/test_super_resolution.py",
    "tests/test_publication_gate.py",
    "docs/MASTER_PLAN.md",
    "docs/TOOLCHAIN.md",
    "docs/N8N.md",
    "docs/UPLOAD_GUIDE.md",
    "docs/FIXES.md",
    "docs/QUALITY.md",
    "docs/STORY_PIPELINE.md",
    "docs/AUDIT.md",
    "docs/PRODUCTION_ROADMAP_STATE.md",
    "assets/workflows/sdxl_storybook_api.json",
    "assets/diversity_registry.json",
    "assets/ideas/luna_and_the_lantern_forest.json",
    "assets/manuscripts/luna_and_the_lantern_forest.json",
    "assets/fonts/Andika-Regular.ttf",
    "assets/fonts/Andika-Bold.ttf",
    "assets/fonts/Amiri-Regular.ttf",
    "assets/fonts/Amiri-Bold.ttf",
    "assets/fonts/OFL-Andika.txt",
    "assets/fonts/OFL-Amiri.txt",
    "assets/fonts/README.txt",
    "assets/fonts/Fredoka-Variable.ttf",
    "assets/fonts/Nunito-Variable.ttf",
    "assets/fonts/Baloo2-Variable.ttf",
    "assets/fonts/Lora-Variable.ttf",
    "assets/fonts/Literata-Variable.ttf",
    "assets/fonts/PlaypenSans-Variable.ttf",
    "assets/fonts/Fraunces-Variable.ttf",
    "assets/fonts/ABeeZee-Regular.ttf",
    "assets/fonts/VarelaRound-Regular.ttf",
    "app/services/edition_service.py",
    "app/services/proofreading_service.py",
    "app/services/style_presets.py",
    "app/services/scene_direction_service.py",
    "app/services/scene_plan_service.py",
    "scripts/prepare_book.py",
    "scripts/scene_probe.py",
    "tests/test_art_direction_consistency.py",
    "tests/test_publication_upgrade.py",
    "tests/test_scene_layout_guard.py",
    "tests/test_prefect_orchestration.py",
    "tests/test_release_report_guard.py",
    ".agents/skills/taleforge-literary-author/SKILL.md",
    ".agents/skills/taleforge-literary-author/references/identity-and-variety.md",
    ".agents/skills/taleforge-literary-author/references/narrative-forms.md",
    ".agents/skills/taleforge-literary-author/references/mystery-memory-emotion.md",
    ".agents/skills/taleforge-literary-author/references/picture-book-craft.md",
    ".agents/skills/taleforge-literary-author/references/revision-and-quality.md",
    "assets/creative_identity.json",
    "app/services/storycraft_skill_service.py",
    "tests/test_storycraft_skill.py",
    "docs/superpowers/plans/2026-12-30-literary-author-skill.md",
    ".agents/skills/taleforge-literary-author.paths.md",
    ".agents/skills/taleforge-literary-author/THIRD_PARTY_NOTICES.md",
    "docs/superpowers/plans/2026-12-30-ci-security-publication-gate-repair.md",
]

FORBIDDEN = [".env", "instance/taleforge.db", "secure_data/datasets/books.csv"]


def _gitignored(name: str) -> bool:
    """Mirror .gitignore so a plain unzipped folder reports the same numbers as a clone."""
    if name == ".env" or name.endswith((".pyc", ".db", ".zip", ".log")):
        return True
    for prefix in ("output/", "secure_data/", "vector_store/"):
        if name.startswith(prefix) and not name.endswith("README.txt"):
            return True
    return False


def local_files(root: Path, *, tracked_only: bool = False) -> Set[str]:
    """List repository files, optionally excluding all untracked working-tree artifacts."""
    command = ["git", "ls-files", "--cached"]
    if not tracked_only:
        command.extend(["--others", "--exclude-standard"])
    try:
        result = subprocess.run(
            command, cwd=str(root), capture_output=True, text=True, timeout=60,
        )
        if result.returncode == 0:
            # The index keeps a deleted file until it is staged, so trust the disk:
            # a file that is gone must be reported as missing, not counted as present.
            return {
                name for name in (line.strip() for line in result.stdout.splitlines())
                if name and (root / name).is_file()
            }
    except OSError:
        pass
    if tracked_only:
        raise RuntimeError("tracked-only inventory requires a Git checkout")
    skip = {"__pycache__", ".git", ".pytest_cache", ".venv", "node_modules", ".mypy_cache", "instance"}
    files: Set[str] = set()
    for path in root.rglob("*"):
        if any(part in skip for part in path.parts) or not path.is_file():
            continue
        name = str(path.relative_to(root)).replace("\\", "/")
        if _gitignored(name):
            continue
        files.add(name)
    return files


def remote_files(repo: str, token: str = "") -> Set[str]:
    """Read a repository tree through the validated HTTPS GitHub API."""
    if not re.fullmatch(
        r"[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,98}[A-Za-z0-9])?/"
        r"[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,98}[A-Za-z0-9])?",
        repo,
    ):
        raise SystemExit("repository must use the owner/repository form")
    headers = {"User-Agent": "taleforge-verify"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    for branch in ("main", "master"):
        url = f"https://api.github.com/repos/{repo}/git/trees/{branch}?recursive=1"
        response = requests.get(
            url, headers=headers, timeout=30, allow_redirects=False
        )
        if response.status_code == 404:
            continue
        response.raise_for_status()
        payload = response.json()
        return {item["path"] for item in payload.get("tree", []) if item["type"] == "blob"}
    raise SystemExit(
        "GitHub returned 404 for this repository.\n"
        "Either it is private (add GITHUB_TOKEN and retry) or nothing was pushed yet."
    )


def git_manifest(root: Path) -> "tuple[Dict[str, int], Set[str]] | tuple[None, Set[str]]":
    """Per-directory counts of the files Git tracks — the tree the upload must contain.

    Deriving the expectation from ``git ls-files`` keeps this check honest without a
    hand-maintained tally: a file that is tracked but absent from the target tree is
    reported, and a new file needs no constant bumped.
    """
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            capture_output=True, check=True, timeout=120,
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None, set()
    names = {name for name in result.stdout.decode("utf-8", "replace").split("\0") if name}
    if not names:
        return None, set()
    counts: Dict[str, int] = {}
    for name in names:
        parts = name.split("/")
        key = parts[0] if len(parts) > 1 else "(root)"
        counts[key] = counts.get(key, 0) + 1
    return counts, names


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify repository completeness")
    parser.add_argument("--path", default=".", help="local clone path")
    parser.add_argument("--remote", default="", help="owner/repo — check GitHub instead of disk")
    parser.add_argument("--strict-books", action="store_true", help="require output/library too")
    parser.add_argument(
        "--tracked-only", action="store_true",
        help="inspect only Git-tracked files, excluding temporary test artifacts",
    )
    args = parser.parse_args()

    if args.remote:
        files = remote_files(args.remote, os.getenv("GITHUB_TOKEN", "").strip())
        source = f"github:{args.remote}"
    else:
        root = Path(args.path).resolve()
        if not root.exists():
            print(f"path not found: {root}")
            return 1
        files = local_files(root, tracked_only=args.tracked_only)
        source = str(root)

    by_dir: Dict[str, int] = {}
    for name in files:
        parts = name.split("/")
        key = parts[0] if len(parts) > 1 else "(root)"
        by_dir[key] = by_dir.get(key, 0) + 1

    manifest: Dict[str, int] = {}
    tracked: Set[str] = set()
    if not args.remote:
        manifest, tracked = git_manifest(Path(args.path).resolve())
    expected_by_dir = manifest or EXPECTED_BY_DIR
    capped = bool(manifest)
    core = sum(
        min(by_dir.get(folder, 0), expected) if (folder in VARIABLE_DIRS or capped)
        else by_dir.get(folder, 0)
        for folder, expected in expected_by_dir.items()
    )
    expected_core = sum(
        min(expected_by_dir.get(folder, 0), expected) if (folder in VARIABLE_DIRS or capped)
        else expected_by_dir.get(folder, 0)
        for folder, expected in expected_by_dir.items()
    )

    print(f"source          : {source}")
    print(f"files found     : {len(files)} total | {core} source files "
          f"(expected {expected_core}"
          f"{' from git manifest' if manifest else ' from the static baseline'})\n")

    print(f"{'folder':14s} {'found':>6s} {'expected':>9s}  status")
    problems: List[str] = []
    for folder, expected in expected_by_dir.items():
        found = by_dir.get(folder, 0)
        # With a git manifest the exact set is checked below, so extra untracked
        # files (a test not yet staged) are not a completeness failure.
        ok = found >= expected if (folder in VARIABLE_DIRS or capped) else found == expected
        if not ok:
            problems.append(f"{folder}: {found}/{expected} files")
        print(f"{folder:14s} {found:6d} {expected:9d}  {'OK' if ok else 'DIFF'}")

    if core != expected_core:
        problems.append(f"source files: {core}/{expected_core}")

    if manifest:
        missing_files = sorted(tracked - files)
        if missing_files:
            print(f"\ntracked files absent from the tree: {len(missing_files)}")
            for name in missing_files[:20]:
                print(f"  MISSING  {name}")
            problems.append(f"{len(missing_files)} tracked files missing")

    optional = {folder: by_dir.get(folder, 0) for folder in OPTIONAL_DIRS}
    print("\nplaceholders    : " + ", ".join(f"{folder}={count}" for folder, count in optional.items())
          + "  (informational)")

    missing = [name for name in CRITICAL if name not in files]
    print(f"\ncritical files  : {len(CRITICAL) - len(missing)}/{len(CRITICAL)} present")
    for name in missing:
        print(f"  MISSING  {name}")
        problems.append(f"missing {name}")

    leaked = [
        name for name in files
        if name in FORBIDDEN or (name.startswith("secure_data/") and not name.endswith("README.txt"))
    ]
    if leaked:
        print("\nSECURITY: these must never be committed:")
        for name in leaked[:10]:
            print(f"  LEAK  {name}")
        problems.append("secret/private files committed")

    books = [name for name in files if name.startswith("output/library/") and name.endswith((".pdf", ".epub"))]
    print(f"library books   : {len(books)} in the repository "
          f"({'included' if books else 'not included — git-ignored by design'})")
    if args.strict_books and not books:
        problems.append("output/library missing (--strict-books)")

    print("\ncompleteness    :", "100%" if not problems else "<100%")
    print("verdict         :", "COMPLETE" if not problems else "INCOMPLETE")
    for problem in problems:
        print("  -", problem)
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
