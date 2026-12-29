# TaleForge Studio

A private commercial publishing platform for original children's stories, storybook illustration
systems, coloring books, and market-ready print products.

> **Status:** ten production-hardening phases are documented. The CI/security verification gate is being re-run on an isolated branch; `main` remains unchanged. `python run_server.py`
> → http://127.0.0.1:5000. The mobile-first studio is at `/dashboard` (PIN-protected
> when `TALEFORGE_ACCESS_PIN` is set). Verified with Flask 3.1 on Python 3.11+ (tested
> on 3.11 and 3.13). The full release gate is in `.github/workflows/ci.yml`.

---

## Highlights

| Area | What it does |
|---|---|
| Idea selection | Scores concepts on originality / market / visual / novelty, returns a go-no-go verdict |
| Market research | Historical Kaggle bestseller/catalogue datasets, saturation and competitor signals with explicit confidence; not a live Amazon sales/autocomplete feed |
| Series decision | Seven-dimension property score → `single_book` / `sequel_optional` / `trilogy` / `open_series` |
| Story Director | A hard `StoryBrief`: page count, word budget, 9-beat arc, refrain ×3, style bible, constraints |
| Real writer | Development accepts OpenAI-compatible endpoints or local Ollama; strict production requires the pinned Ollama Gemma 4 31B writer and refuses hosted/offline fallback |
| Editorial gate | Word budget, reading level (Flesch-Kincaid), refrain discipline, safety, beat coverage — pass/fail |
| Scene prompts | Per-engine recipes (SDXL/Flux/Midjourney/DALL·E) with character tokens, CLIP limit, negatives |
| Print prep | Upscale (Real-ESRGAN or Lanczos), fit to bleed page, CMYK, gate |
| Story engine | Story, character bible with consistency tokens, scene outlines persisted in SQLAlchemy |
| Prompt engine | Deterministic scene recipes: style, mood, lighting, camera, palette, safe text area |
| Page layout | One geometry service: trim, bleed, safe area, 9.6 mm KDP gutter, text/image blocks, mm↔px, validation warnings |
| Typography | Bundled Andika + Amiri (OFL), justified setting, hyphenation per language, widow control, auto-shrink, overflow reporting, real Arabic shaping |
| Wrap covers | Back cover + spine + front cover + bleed, spine width from page count/paper, barcode clear area, crop marks, fold guides |
| Colour | CMYK conversion (ICC-managed when a profile is supplied), unsharp mask after downscale, EXIF stripping |
| Measured quality gate | Sharpness (Laplacian variance), contrast, exposure, clipping, saturation, effective DPI — with pass/fail gate |
| Rendering | CMYK/PDF-X interior + wrap cover, size-aware RGB screen PDF and EPUB 3 Fixed-Layout under the 15.5 MB Send-to-Kindle limit; per-page sizes for single / spread / full-bleed |
| Image fitting | Cover/contain fitting with trim, bleed and safe-margin math at 300 dpi + DPI auditing |
| Quality gate | Weighted score with pass/fail, incl. character-consistency minimum |
| Bilingual editions | Two languages on every page (EN-DE, ES-EN): same approved manuscripts, stacked layout, alignment report, localized copyright and front/back matter |
| Market-first writing | A mandatory market brief (demand, saturation, competitors, evidence, confidence) is written before story generation or ingestion |
| Story ingest | Upload `.txt`, `.md`, `.json` or `.docx` (or paste free text) plus character descriptions and one or more character images in the same request; deterministic 24-page split, scene brief per page, per-character reference sheet and LoRA-ready images |
| One-click full auto | Market → story → bilingual alignment → editorial review → Ollama unload → SDXL/LoRA art → PDF/X + EPUB + ZIP → preflight, with live progress |
| Studio resilience | Threaded Flask, Tailscale/proxy-aware cookies, a background watchdog, job progress persisted with a Drive backup hook, and automatic reconnect polling |
| Trade structure | 32 pages = 4 front matter + 24 story pages + 4 back matter; two double-page spreads at the emotional peaks |
| Full-bleed art | Illustrations reach the trim edge on every story page; text sits in a panel strictly inside the safe area |
| Coloring books | Professional line art (contour extraction, crayon-safe weight) + optional SVG vectorisation (VTracer, MIT) per story |
| Ready library | `scripts/produce_library.py` builds 5 editions (EN, DE, ES, EN-DE, ES-EN): picture book + coloring book + wrap cover + RGB screen PDF + EPUB + KDP/Etsy listings + bundle |
| Multilingual | **Product scope: English, German, Spanish** (authored variants). FR/AR packs remain in the code but are disabled — `OUTPUT_LANGUAGES` / `ALLOW_EXTRA_LANGUAGES` control it |
| Metadata | Listing title, description, SEO keywords, KDP primary language, bilingual edition badge and machine-readable metadata JSON |
| Channels | Amazon KDP listing builder + validator, Etsy listing builder + validator |
| Bundles | Print bundle + manifest, export bundle + zip, CMYK interior + cover + RGB screen PDF + EPUB 3 FXL |
| Vector search | FAISS + sentence-transformers when installed, numpy fallback when not |
| Ops | Docker + compose (Postgres/Redis/MinIO), healthcheck, gunicorn, smoke test, pytest, GitHub Actions release gate; Colab restart keeps the venv on `/content` and durable data on Drive |

*Per-stage open-source tool matrix, licences and install commands: **[docs/TOOLCHAIN.md](docs/TOOLCHAIN.md)**.*
*Phases 1–10 and their acceptance criteria: **[docs/PRODUCTION_ROADMAP_STATE.md](docs/PRODUCTION_ROADMAP_STATE.md)**; wider plan: **[docs/MASTER_PLAN.md](docs/MASTER_PLAN.md)**.*
*Workflow orchestration: Prefect tracks Full Auto stages, while JobManager preserves one GPU worker. n8n remains optional for external integrations: **[docs/N8N.md](docs/N8N.md)**.*

### The production chain (one command)

```bash
# Real path: idea -> manuscript -> editorial gate -> art/reference sheet/covers ->
# 32-page structure -> CMYK/PDF-X interior -> wrap cover -> RGB screen PDF ->
# EPUB 3 Fixed-Layout -> preflight + EPUB validation report.
python scripts/produce_full_book.py --idea-json idea.json --out output/book

# Deterministic demo / CI smoke (explicitly non-production):
python scripts/produce_full_book.py --demo --no-llm --out output/demo

# Reuse an existing art folder (provider output, a previous run, or a manual drop):
python scripts/produce_full_book.py --idea-json idea.json --art-dir output/art

# Fast draft without art or CMYK normalisation:
python scripts/produce_full_book.py --demo --no-llm --no-art --no-prepress
```

The report is written to `output/<book>/release_report.json` and the EPUB structural report to
`output/<book>/epub_validation.json`. Without `--art-dir` / `--no-art` the command calls
`scripts/generate_scenes.py` with the configured image provider. `--demo` is the only path that
uses the offline writer + placeholder art, and it is recorded in the report.

The same stages remain individually scriptable:

```bash
python scripts/ideate.py --demo --datasets secure_data/datasets   # idea -> market -> series -> brief
python scripts/write_book.py --demo --out output/book.json        # brief -> manuscript -> editorial gate
python scripts/generate_scenes.py --book output/book.json --engine sdxl
python scripts/print_prep.py --image art.png --trim US_8_5_X_8_5
python scripts/produce_book.py --book output/book.json --scenes output/art
python scripts/preflight.py --pdf output/book/*_interior.pdf
python scripts/produce_library.py                                 # 5 editions -> output/library/
python scripts/verify_upload.py --path .                          # repository completeness
```

Everything runs without keys or a GPU in demo mode; adding `LLM_*` and `IMAGE_PROVIDER` upgrades
the writer and illustrator without changing any later stage. See `docs/TOOLCHAIN.md`.

---

## Mobile-first studio dashboard

Open `http://127.0.0.1:5000/dashboard` (or `python scripts/start_tailscale_ui.sh`
for private Tailscale access). The dashboard is a button-driven workspace:

1. **Upload first** — the first dashboard card is always available: choose a
   project, then upload a story with character descriptions, a Reference Sheet,
   finished scene images, or hero LoRA training images.
2. **New book** — title, age band, language (including DE-EN and ES-EN), LTR/RTL,
   premise, world and characters create `output/studio/<project>/idea.json` plus
   a 24-page scaffold. “Fill real defaults” gives a working example in one tap.
3. **Story ingest** — upload `.txt`, `.md`, `.json` or `.docx`, or paste free
   text. The deterministic splitter keeps the author's sentences, balances them
   across 24 story pages, and writes a concrete scene brief for every page.
4. **Manuscript** — upload 24-page JSON/TXT or edit pages, then run the editorial
   review; bilingual projects get a second-language field per page.
5. **Uploads** — reference sheet, finished scene images, or hero LoRA training
   images. Filenames are sanitized with `secure_filename` and scoped to the
   project directory.
6. **Production** — one **Full auto** button runs market → story/ingest →
   bilingual alignment → review → Ollama unload → art/covers (SDXL + LoRA) →
   PDF/X + EPUB + coloring book + ZIP → preflight. Individual write, art and
   produce buttons remain available. Jobs are persisted under
   `output/studio_jobs/`, show stage progress, and poll every 3 seconds with
   automatic reconnect.
7. **Downloads** — interior PDF, wrap cover, screen PDF, EPUB 3, coloring book
   and the complete ZIP. Path traversal is rejected.

Security:

- Set `TALEFORGE_ACCESS_PIN` to require a PIN for the dashboard and all
  `/studio/api` routes. The session uses Flask's signed `SECRET_KEY` cookie.
- `run_server.py` binds to `127.0.0.1` by default. Use Tailscale Serve, not
  Funnel, for private access.
- `MAX_CONTENT_LENGTH` limits uploads to 64 MB; only PNG/JPEG/WEBP/BMP images
  are accepted for reference/art/training uploads.
- `SESSION_COOKIE_SECURE=0` by default because Tailscale/WireGuard already
  encrypts the tailnet transport. This is required for
  `http://100.x.y.z:5000`; set it to `1` only when serving public HTTPS.
- For direct tailnet-IP access, use `TAILSCALE_DIRECT=1` (binds port 5000 on
  `0.0.0.0`). For the HTTPS hostname, use the default Serve proxy.

### Tailscale (including Colab free tier)

```bash
# Local or VPS with a normal TUN device
export TALEFORGE_ACCESS_PIN='a-long-private-pin'
./scripts/start_tailscale_ui.sh

# Google Colab free tier (15 GB VRAM): userspace networking, no /dev/net/tun.
# One-time setup creates a Drive-backed venv and model folders:
!bash scripts/colab_bootstrap.sh setup
%env TALEFORGE_ACCESS_PIN=2468
!bash scripts/colab_bootstrap.sh start

# Optional: also allow direct http://100.x.y.z:5000 on the tailnet
TAILSCALE_USERSPACE=1 TAILSCALE_DIRECT=1 ./scripts/start_tailscale_ui.sh

# Then from your phone/tablet on the same tailnet:
#   https://<tailscale-host>/dashboard
```

The launcher starts a threaded Flask server on `127.0.0.1`, runs
`tailscale serve --bg 5000`, and starts `scripts/tailscale_watchdog.sh`. The
watchdog restarts `tailscaled`, reconnects `tailscale`, recreates the Flask
process if `/api/health` fails, and re-applies Serve every 15 seconds. Set
`WATCHDOG=0` to disable it. Colab system packages are recreated on each runtime;
the bootstrap reinstalls only missing PDF tools and keeps the venv, Ollama
models, ComfyUI model folders, studio data and backups on Google Drive. Set
`STUDIO_BACKUP_DIR` to a Drive folder to snapshot project/book/job JSON.

---

## Publication run with approved character references

A book is only `publication_ready` when the reference pack is approved. The pack
contains three close-up, three waist-up and three full-body views per character,
a clean reference sheet for scene generation and a labeled sheet for review:

```bash
python scripts/generate_references.py \
  --book assets/manuscripts/luna_and_the_lantern_forest.json \
  --out output/full_book/references --approve

python scripts/produce_full_book.py \
  --manuscript assets/manuscripts/luna_and_the_lantern_forest.json \
  --generate-references --approve-references \
  --out output/full_book
```

`--approve-references` writes `approved: true` only when every view passes the
300 dpi print gate and the sheet passes. Scenes then use the approved sheet as
their identity anchor. The strict gate adds two checks: `reference_approval`
(close/medium/full coverage plus the approved sheet) and `production_art`
(a live provider, never placeholder art).

On Kaggle the production provider is `IMAGE_PROVIDER=diffusers` with SDXL 1.0
Base and IP-Adapter. The `Kaggle Full Auto` workflow runs it on a GPU and fails
unless `release_report.json` says `publication_ready: true`.

---

## SDXL storybook policy + LoRA

Strict production accepts SDXL 1.0 Base, OpenRAIL/OpenRAIL++ and commercial
storybook illustration checkpoints. It rejects FLUX dev, SDXL-Turbo and unknown
licences, and blocks photoreal checkpoints unless explicitly allowed.

```bash
# Commercial SDXL with a Style LoRA (no character LoRA yet)
python scripts/generate_scenes.py \
  --book output/book/manuscript.json \
  --checkpoint sd_xl_base_1.0.safetensors \
  --style-lora secure_data/loras/storybook_style.safetensors \
  --style-lora-strength 0.8 \
  --generate --covers --engine sdxl

# Explicit photoreal override for a deliberate non-storybook experiment
python scripts/generate_scenes.py --book output/book/manuscript.json \
  --checkpoint Juggernaut-XL.safetensors --allow-photoreal-checkpoint
```

`assets/workflows/sdxl_storybook_api.json` is the ComfyUI API template:
Checkpoint → Style LoraLoader → Character LoraLoader → CLIP/KSampler, plus
IP-Adapter and ControlNet on the reference sheet. A missing Character LoRA is
bypassed automatically, so the reference-sheet + IP-Adapter path keeps working.

`<lora_base>.metadata.json` can contain:

```json
{"trigger_words": ["storybook_style"], "recommended_strength": 0.8}
```

Prepare a 15–20 image hero dataset and the Kohya command without installing
sd-scripts:

```bash
python scripts/train_character_lora.py \
  --images secure_data/characters/luna \
  --character Luna --prepare-only

# When sdxl_train_network.py is installed:
python scripts/train_character_lora.py \
  --images secure_data/characters/luna --character Luna --execute
```

The package writes a 1024 × 1024 dataset, repeats folder, captions, TOML,
~1500-step plan and `train_command.txt`; `--execute` copies the resulting
`.safetensors` and `.metadata.json` into `LORA_DIR`.

---

## Project layout

```
taleforge-studio/
├── app/
│   ├── __init__.py            # application factory, error handlers
│   ├── config.py              # Config / Development / Production / Testing
│   ├── extensions.py          # db + lazy redis
│   ├── models.py              # Story, Character, Scene, Product, ExportArtifact, VectorDocument
│   ├── routes/
│   │   ├── __init__.py        # blueprint registration
│   │   ├── public_routes.py   # storefront + demo pages
│   │   ├── studio_routes.py   # mobile dashboard, PIN gate + background jobs
│   │   ├── api_routes.py      # JSON API + full demo pipeline
│   │   └── admin_routes.py    # /admin dashboard
│   ├── services/              # idea → layout → typography → prepress → EPUB → export
│   ├── templates/             # base, home, catalog, legacy dashboard, studio_*
│   └── static/                # css + js (studio.css / studio.js)
├── assets/fonts/              # Andika + Amiri (OFL) + licences; drop more TTFs here
├── output/                    # generated PDFs, bundles, zips (git-ignored)
├── secure_data/               # private LoRAs, references, datasets, generated (git-ignored)
├── vector_store/              # FAISS index + metadata (git-ignored)
├── scripts/                   # ideate, write, generate, produce_full_book, preflight, tailscale UI
├── tests/                     # 10 pytest modules, Phase 1 → Phase 10
├── docs/                      # roadmap, master plan, toolchain, quality, upload guide
├── .github/workflows/ci.yml   # ruff + pytest + release pack + completeness + smoke
├── run_server.py  wsgi.py  api_app.py  database.py
├── Dockerfile  docker-compose.yml  .dockerignore
├── requirements.txt  requirements-lite.txt  requirements-dev.txt  requirements-optional.txt
├── .env.example  .gitignore  .gitattributes  .dockerignore
├── LICENSE  SECURITY.md  Makefile  pytest.ini
```

---

## Quick start (local)

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
# choose one:
pip install -r requirements-dev.txt  # lite + Prefect + pytest/Ruff/Hypothesis + local QA tools
# pip install -r requirements.txt      # full stack (optional ML/research/deploy extras)
# pip install -r requirements-lite.txt # smallest production/API set

cp .env.example .env               # then edit SECRET_KEY / ICC path
# The template is strict production. For a local demo only:
#   STRICT_PRODUCTION=false  (or run produce_full_book.py --demo)
python scripts/init_db.py          # create tables
python scripts/seed_demo.py        # demo story + products + vector index
python run_server.py               # http://localhost:5000
```

### Useful commands

```bash
make install       # venv + requirements
make run           # dev server
make seed          # demo data + index
make produce       # build cover + interior + metadata + zip into output/
make produce-full  # one-command manuscript -> print + digital + EPUB + report
make test          # pytest (Phase 1-8)
make verify        # repository completeness gate
make smoke         # end-to-end test-client checks
make docker        # docker compose up --build
```

---

## Endpoints

### Pages
| Method | Path | Purpose |
|---|---|---|
| GET | `/` | Storefront hero + idea score card |
| GET | `/catalog` | Product catalogue |
| GET | `/dashboard` | Mobile-first studio dashboard (PIN-gated when configured) |
| GET | `/story-demo` | Character bible + scene prompts |
| GET | `/admin` | Admin dashboard |

### JSON API
| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | Liveness + redis state |
| GET | `/api/ideas` | Ranked story concepts with scores |
| GET/POST | `/api/stories` | List / create stories |
| GET | `/api/stories/<id>` | Story with characters + scenes |
| POST | `/api/stories/<id>/scenes` | Add a scene (prompt auto-generated) |
| POST | `/api/prompt` | Preview a scene prompt recipe |
| POST/GET | `/api/layout` | Page layout spec (trim, bleed, safe area, text/image blocks) |
| GET | `/api/layout/trim-sizes` | Available trim sizes |
| POST | `/api/render/cover` | Front cover PDF (trim/bleed aware) |
| POST | `/api/render/wrap-cover` | Full paperback wrap: back + spine + front + barcode area |
| POST | `/api/layout/cover` | Cover wrap geometry + spine width + KDP warnings |
| POST | `/api/text/fit` | Typography preview: justification, hyphenation, widows, overflow |
| POST | `/api/images/cmyk` | CMYK conversion (ICC-managed when a profile is given) |
| POST | `/api/quality/image` | Measured quality gate on a real illustration |
| POST | `/api/render/story` | Interior PDF (optional images per page) |
| POST | `/api/export/bundle` | Bundle + zip |
| POST | `/api/export/print-bundle` | Print bundle + manifest |
| GET | `/api/products` | Products |
| POST | `/api/metadata` | Listing metadata (title, description, keywords) |
| POST | `/api/channels/kdp` | KDP listing + validation warnings |
| POST | `/api/channels/etsy` | Etsy listing + validation warnings |
| GET | `/api/languages` | Supported languages |
| POST | `/api/story/multilingual` | Original variants per language |
| POST | `/api/coloring/page` | Line-art extraction from an illustration |
| POST | `/api/ebook` | EPUB 3 export |
| POST | `/api/quality/evaluate` | Quality gate score |
| POST | `/api/images/fit` | Fit image to page + DPI audit |
| GET | `/api/search?q=` | Vector search |
| POST | `/api/search/reindex` | Re-index stories |
| GET | `/api/kaggle/status` | Kaggle credentials present? |
| POST | `/api/kaggle/download` | Download a dataset |
| POST | `/api/pipeline/demo` | **Full chain**: prompts → cover → interior → metadata → KDP/Etsy → zip |

### Try it

```bash
curl -X POST localhost:5000/api/pipeline/demo | python -m json.tool
curl -X POST localhost:5000/api/prompt -H 'Content-Type: application/json' \
  -d '{"title":"Lantern Bloom","summary":"Luna watches lanterns bloom at sunrise."}'
curl 'localhost:5000/api/search?q=forest'
```

---

## Print geometry (what "print-ready" means here)

All of these numbers live in **one** place: `app/services/page_layout_service.py`.
`render_service` and `image_fit_service` read from it, so nothing can drift.

* Trim sizes: `US_8_5_X_8_5` (default), `US_7_X_10`, `US_8_X_10`, `US_8_5_X_8_5`,
  `US_8_5_X_11`, `SQUARE_8`, `A5`, `A4`
* Bleed: 3.175 mm (0.125") for KDP production added on every side of the PDF page
* Safe margin: 12 mm (0.5") inside the trim — the text zone returned by
  `PromptService.text_area_for_page()`
* Guides: dashed trim box drawn only when `guides: true` / `include_guides=True`
* Page types: `single` (image 60% + text), `spread` (double width + gutter),
  `full_bleed` (artwork past the bleed line, text inside the safe area)
* Validation: `PageLayoutService.validate()` flags KDP bleed < 3.175 mm, dpi < 300,
  text blocks outside the safe area, artwork that misses the bleed
* Images: 300 dpi, `Pillow` LANCZOS resampling, `ImageFitService` keeps the **full page**
  (it never crops the margins away) and can audit effective DPI
* Colours: sRGB; convert to the printer's ICC profile at proofing time

## Publishing-grade output

Full checklist with measurements: **`docs/QUALITY.md`**. Short version:

* **Type**: Andika (literacy-optimised Latin) + Amiri (Naskh Arabic), embedded and subset.
  Justified setting, real hyphenation per language, widow control, 9 pt floor,
  and overflow returned as text instead of being silently clipped.
* **Geometry**: 3.175 mm KDP bleed, 12 mm safe margin, per-page sizes for single / spread /
  full-bleed, crop marks, trim guides.
* **Wrap cover**: spine width = `pages × 0.0572 mm` (white) or `× 0.0635 mm` (cream),
  barcode clear area 2 × 1.2 in, spine text blocked below 100 pages.
* **Colour**: CMYK conversion (ICC-managed on request), unsharp mask after downscale,
  EXIF stripped, effective-DPI audit at 300 dpi.
* **Gate**: `POST /api/quality/image` measures sharpness/contrast/exposure/clipping/DPI and
  returns pass/fail per criterion. Anatomy and character consistency are **not** measurable
  from pixels and are flagged as estimated — never faked.

## Fonts / Arabic

ReportLab's built-in fonts are Latin-1 only. Drop a Unicode TTF
(`DejaVuSans.ttf`, `NotoSans-Regular.ttf`, `Amiri-Regular.ttf`, `Cairo-Regular.ttf`)
into `assets/fonts/` and it is embedded automatically. For correct Arabic shaping and
RTL ordering also install:

```bash
pip install arabic-reshaper python-bidi
```

Without those, Arabic renders as unshaped, left-to-right glyphs — the text is stored
correctly, only the PDF shaping degrades. The EPUB export is unaffected (`dir="rtl"`).

---

## Kaggle research data

Credentials belong in **GitHub Secrets** (or your server env), never in the repo. Prefer a write-enabled `KAGGLE_API_TOKEN`; legacy `KAGGLE_USERNAME` + `KAGGLE_KEY` is also supported.

```bash
python scripts/kaggle_sync.py --status
python scripts/kaggle_sync.py --search "children book illustration"
python scripts/kaggle_sync.py --download owner/dataset-name
```

Downloads land in `secure_data/datasets/<owner__dataset>/` with a `_manifest.json`
(file count, size, timestamp) so every reference asset is traceable. The API exposes
`GET /api/kaggle/status`, `GET /api/kaggle/search?q=` and `POST /api/kaggle/download`.
Kaggle is optional: the platform boots and works without it.

### Kaggle batch jobs (no notebook cell)

`scripts/kaggle_runner.py` uploads the source as a private Kaggle dataset, pushes
`kaggle/jobs/full-auto`, waits for completion, downloads the output, and can mirror
it to a private Hugging Face dataset:

```bash
python scripts/kaggle_runner.py --job full-auto --dry-run
python scripts/kaggle_runner.py --job full-auto --wait --download-dir kaggle_output
python scripts/kaggle_runner.py --job full-auto --wait --hf-repo owner/taleforge-outputs
```

The GitHub Actions workflows are:

- `.github/workflows/kaggle-full-auto.yml` — **manual dispatch only**. Production is never scheduled automatically; run the scene probe, approve references, then launch a full book.
- `.github/workflows/train-lora.yml` — weekly at 05:00 UTC on Sunday plus manual dispatch: trains character LoRAs from `training/characters/<hero>/` and uploads the weights to a private Hugging Face model repo.
- `.github/workflows/train-writer.yml` — weekly at 06:00 UTC on Monday plus manual dispatch: updates writer feedback and adapter artifacts.

The batch workflows accept `KAGGLE_API_TOKEN` or legacy `KAGGLE_USERNAME` + `KAGGLE_KEY`; production full-auto additionally requires `HF_TOKEN` and `TALEFORGE_OLLAMA_SHELF_DATASET`. Hugging Face repositories default to `auto`, resolving under the authenticated account; explicit repository IDs can be supplied through Secrets. Every run validates the real `kaggle.api` authentication before pushing a kernel. Kaggle kernels are batch workers: use
Colab or a persistent VM for the Flask dashboard.

### Publication quality gate

`scripts/produce_full_book.py` writes `quality_gate.json` and sets
`publication_ready` in `release_report.json`. A book is only publication-ready
when KDP preflight (trim, bleed, gutter, safe area), 300 dpi artwork,
character/scene consistency against the reference sheet, and EPUB 3 FXL all pass.
Demo packs may build successfully but are never publication-ready.

## Docker

```bash
cp .env.example .env
docker compose up --build
# API      → http://localhost:5000
# Postgres → localhost:5432
# Redis    → localhost:6379
# MinIO    → http://localhost:9000 (console :9001)
```

The API container waits for Postgres to be healthy and overrides `DATABASE_URL`,
`REDIS_URL` and `MINIO_ENDPOINT` to point at the compose services.

---

## Environment variables

Everything lives in `.env` (see `.env.example`). Never commit it.

| Key | Purpose |
|---|---|
| `SECRET_KEY`, `APP_ENV`, `PORT`, `STRICT_PRODUCTION` | Flask basics + production refusal rules |
| `DATABASE_URL` | `sqlite:///...` locally, `postgresql+psycopg2://...` in Docker |
| `REDIS_URL` | Cache/queue (optional at boot) |
| `MINIO_*` | Object storage for generated assets (optional) |
| `KAGGLE_API_TOKEN` or `KAGGLE_USERNAME` + `KAGGLE_KEY` | Research datasets (optional) |
| `EMBEDDING_MODEL`, `VECTOR_DB_PATH`, `VECTOR_METADATA_PATH` | Vector search (optional) |
| `OUTPUT_LANGUAGES`, `ALLOW_EXTRA_LANGUAGES` | Product language scope (EN/DE/ES by default) |
| `LLM_PROVIDER`, `LLM_BASE_URL`, `LLM_MODEL`, `LLM_THINK` | Writer; strict production locks `gemma4:31b-it-q4_K_M` on Ollama |
| `IMAGE_PROVIDER`, `IMAGE_BASE_URL`, `IMAGE_WORKFLOW`, `IMAGE_MODEL` | Illustrator / ComfyUI or another provider |
| `IMAGE_CHECKPOINT`, `IMAGE_ALLOW_PHOTOREAL` | SDXL checkpoint and photoreal opt-in (blocked by default) |
| `IMAGE_STYLE_LORA`, `IMAGE_STYLE_LORA_STRENGTH` | Storybook Style LoRA and strength |
| `IMAGE_CHARACTER_LORA`, `IMAGE_CHARACTER_LORA_STRENGTH` | Hero Character LoRA and strength |
| `IMAGE_IDENTITY_METHOD`, `IMAGE_REFERENCE_STRENGTH`, `IMAGE_REFERENCE_SIZE` | Character identity + reference sheet |
| `LORA_DIR`, `KOHYA_TRAIN_SCRIPT` | Hero LoRA output folder and optional `sdxl_train_network.py` path |
| `PREPRESS_CMYK_ICC`, `PREPRESS_TIC_LIMIT`, `PREPRESS_PDFX_VERSION` | CMYK, PDF/X and total-ink limits |
| `BARCODE_MODE`, `ISBN` | `kdp_blank` or vector `embedded` barcode |
| `EPUBCHECK_JAR` | Optional EPUBCheck jar; the built-in validator always runs |
| `PRIVATE_DATA_DIR`, `LORA_DIR`, `REFERENCE_DIR`, `DATASET_DIR`, `GENERATED_DIR` | Private assets |
| `OUTPUT_DIR` | Generated artifacts |
| `STUDIO_DIR`, `STUDIO_JOB_DIR` | Project workspaces and persisted background jobs |
| `STUDIO_BACKUP_DIR` | Optional Drive folder for project/book/job JSON snapshots |
| `STUDIO_DEMO_JOBS` | Allow explicit placeholder art / demo production jobs |
| `SESSION_COOKIE_SECURE` | `0` for Tailscale HTTP, `1` only for public HTTPS |

`requirements-lite.txt` is the production/CI set; `requirements-optional.txt` holds the heavy
ML/research/deployment extras (torch, faiss, opencv, Kaggle, Postgres/MinIO clients).

### GitHub Actions secrets
Not required for default CI demo mode: `SECRET_KEY` (production deploy), `DATABASE_URL` (production),
`HF_TOKEN` (private Hugging Face operations), and `KAGGLE_API_TOKEN` or legacy
`KAGGLE_USERNAME` / `KAGGLE_KEY` (optional research).

---

## Testing

```bash
ruff check app scripts tests        # style gate
python -m pytest -q                 # Phase 1-9 unit + integration tests
python scripts/verify_local.py      # local verification; never invokes GitHub Actions
python scripts/produce_full_book.py --demo --no-llm --out output/ci
python scripts/verify_upload.py --path .
python scripts/smoke_test.py        # end-to-end checks through the test client
```

Expected: ruff clean, all tests pass, `release_report.json` verdict `PASS`, EPUB FXL `PASS`,
`verify_upload.py` reports 100% complete, and `SMOKE TEST: ALL PASSED`.

The same sequence runs in `.github/workflows/ci.yml`; CI installs Ghostscript, poppler-utils,
qpdf, an ICC profile and optional EPUBCheck before installing `requirements-dev.txt`.

---

## Security notes

* `.env` is git-ignored; `.env.example` contains placeholders only
* `secure_data/`, `vector_store/` and `output/` content is git-ignored (folders kept via README files)
* Kaggle credentials are written to `~/.kaggle/kaggle.json` with `0600` permissions at use time
* Set `APP_ENV=production` to enable secure cookies and disable debug
* The Studio has a single-operator PIN gate and private Tailscale deployment; it is not a multi-user service.
  Do not expose it directly to the public internet. Multi-tenant accounts and RBAC remain future work.

## Repository hygiene

* `.gitattributes` normalises line endings (LF) and marks binaries
* `.gitignore` keeps `output/`, `secure_data/`, `vector_store/`, `.env`, `*.db` out of git
  while keeping the folders (each has a `README.txt`)
* `LICENSE` = proprietary / all rights reserved; `SECURITY.md` = reporting + baseline
* Push instructions: `docs/UPLOAD_GUIDE.md`

## Private production acceptance (Kaggle + Hugging Face)

A green CI run verifies the code and a demo package; it does not certify a commercial book. The first live GPU acceptance is deliberately split into a probe, a human approval, and a full production run.

### GitHub Actions secrets

Add these under **Settings → Secrets and variables → Actions**. Never put values in this repository, issues, workflow inputs, or chat.

| Secret | Purpose |
|---|---|
| `KAGGLE_API_TOKEN` | Kaggle API token with permission to push kernels and create/update datasets. The runner prefers this over the legacy `KAGGLE_KEY`. |
| `KAGGLE_USERNAME` | Recommended explicit Kaggle account name used to name private datasets. |
| `HF_TOKEN` | Hugging Face token with write permission for private datasets. |
| `TALEFORGE_OLLAMA_SHELF_DATASET` | Kaggle dataset ID containing the pinned Gemma/Ollama model shelf used by the GPU kernel. |
| `TALEFORGE_KAGGLE_SECRETS_DATASET` | Optional private Kaggle dataset containing `secrets.json` for kernel-side HF uploads in LoRA/writer training; not required for full-auto book acceptance. |

Optional: `HF_REFERENCES_REPO` selects the private dataset for pending and approved reference packs; without it, the workflow uses `<HF username>/taleforge-references`. `HF_REPO_ID` selects the private dataset for successful production output; without it, the runner uses its TaleForge output dataset default. Training jobs that mirror artifacts from inside Kaggle need a private `<Kaggle username>/taleforge-secrets` dataset with a `secrets.json` containing `HF_TOKEN`, or an explicit `TALEFORGE_KAGGLE_SECRETS_DATASET` secret. This is separate from the full-auto book workflow, which uploads its private evidence from GitHub Actions.

Do not substitute a read-only legacy Kaggle key for `KAGGLE_API_TOKEN`: the acceptance run must publish a private approved-reference dataset before starting the production kernel.

### Required order

1. Run **Kaggle Full Auto** with `scene_probe=true`, `demo=false`. This generates the character-reference views and three probe scenes, but marks the pack as pending human review. The reports and images are uploaded only to the private Hugging Face dataset.
2. Open the private probe path printed in the workflow log. Inspect every character view (identity, clothing, proportions and style) and all three scene images (story action, framing, recurring props and style).
3. Run **Approve TaleForge Reference Pack** with that exact `probes/<timestamp>` source path and confirm both human-review checkboxes. The workflow binds your GitHub actor, timestamp and the exact SHA-256 digests of the reference and scene images. It prints the resulting 64-character reference fingerprint.
4. Run **Kaggle Full Auto** with `demo=false`, `scene_probe=false` and that exact `reference_fingerprint`. The runner downloads the private approved pack, checks the fingerprint again, creates a private Kaggle reference dataset, and the kernel revalidates the references and scene-probe report before using the GPU.
5. A production run is successful only when both `release_report.json` and `job_report.json` confirm `status=PASS`, `status=complete`, and `publication_ready=true`. Failed and probe outputs remain in private Hugging Face storage. Public GitHub Actions artifacts contain only a redacted run-status summary.

A machine pass is not a publishing-house quality certification. Review the manuscript, the full set of generated pages, the cover, print proofs and digital edition before approving commercial release.

### Private Colab Studio

The Colab bootstrap stores the Flask signing key and TaleForge database/vector paths under the persistent Drive workspace. Set `TALEFORGE_ACCESS_PIN` privately in the Colab runtime before launching production; it must contain at least eight characters. Do not add it to GitHub Secrets or commit a local `.env`. Production starts with Gunicorn (one worker, eight threads) so the in-process sequential GPU job manager is not split across worker processes.

## Roadmap

Phases 1–5 and 7–10 had been closed; Phase 6 is reopened for full CI/security
revalidation after a verification regression. The authoritative state and acceptance
evidence live in `docs/PRODUCTION_ROADMAP_STATE.md`. Future work:

* Auth + multi-tenant projects
* Direct KDP/Etsy upload via their APIs (listing builders and validators exist; submission does not)
* Additional product languages after EN/DE/ES are re-enabled deliberately

How a story is planned and produced, stage by stage: `docs/STORY_PIPELINE.md`.
Audit of the original spec draft: `docs/AUDIT.md` (evidence + measurements).
File-by-file change log: `docs/FIXES.md`. Push instructions: `docs/UPLOAD_GUIDE.md`.
