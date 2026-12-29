# PRODUCTION ROADMAP STATE

This file is the single source of truth for the ten-phase production-hardening
programme. A phase is marked `DONE` only after its phase test, the full pytest
suite, `ruff check`, and the applicable release/security gates pass on the
candidate being evaluated. The original implementation completed Phases 1–10;
the CI/security regression recorded after Phase 10 has reopened the Phase 6
verification gate and blocks a new release until it passes again.

## Contract

- A trade picture book is **32 pages**: 4 front-matter pages, 24 story pages,
  and 4 back-matter pages.
- Default trim is `US_8_5_X_8_5` (215.9 × 215.9 mm); an explicit per-book trim overrides it.
- Production geometry uses KDP bleed of **3.175 mm per edge** and 300 DPI; generic legacy layout defaults remain available for non-production use.
- `StoryDirectorService.build_trade_brief()` produces the 24-page story brief.
- `BookStructureService` owns the 32-page structure and spread placement.
- `RenderService.render_picture_book_pdf()` renders the full-bleed interior.
- `produce_book.py` and `produce_library.py` consume the same contract.

## Phase Status

| Phase | Scope | Status | Gate |
|---|---|---|---|
| 1 | Unify the 32-page trade contract; fix spread text/scene loss; align spreads to climax/finale; deduplicate coloring pages | `DONE` | Phase test extracts every story text from the rendered PDF, checks 2 spreads on climax/image_of_hope, and checks coloring dedupe |
| 2 | Lock the writer to the approved Gemma 4 production model (currently `gemma4:31b-it-q4_K_M`); add `PictureBookCraftTool`; two-step draft/structure; strict editorial gate (score >= 85) | `DONE` | Model-lock tests, craft-loop tests, JSON extraction tests, weak-text rejection tests |
| 3 | Real image pipeline, character/style reference sheet, seed/reference propagation, measured quality gate with retries | `DONE` | Token/reference propagation tests, ComfyUI payload tests, low-DPI/wrong-ratio/duplicate rejection tests, strict placeholder refusal |
| 4 | Prepress: CMYK/ICC, TIC <= 240%, PDF/X-1a, vector barcode, KDP/IngramSpark geometry, upgraded preflight | `DONE` | Prepress tests, PDF/X OutputIntent test, barcode/ISBN test |
| 5 | EPUB 3 fixed-layout, cover/interior images with alt text, EPUBCheck, screen PDF | `DONE` | EPUB 3 FXL structure/validator tests, optional EPUBCheck when installed, RGB screen PDF test |
| 6 | CI, dependency cleanup, `.env.example`/README updates, single-command production run | `IN_PROGRESS` | Re-run full pytest/Ruff, mypy adapter, Medium/High Bandit, pip-audit with the documented Pillow exception, source inventory, release pack and preflight on the current candidate |
| 7 | Commercial SDXL policy guard, ComfyUI SDXL workflow + chained Style/Character LoRA, hero LoRA dataset/training package | `DONE` | Phase 7 policy/workflow/LoRA-chain/dataset/Kohya-step tests; full pytest; ruff; `verify_upload.py` 100% |
| 8 | Mobile-first Flask studio dashboard: Arabic/English UI, dark/light-ready design, PIN gate, project/manuscript editor, uploads, gallery, sequential jobs, PDF/EPUB/ZIP downloads, Tailscale + Colab launcher | `DONE` | Phase 8 dashboard/PIN/upload/editor/job/download tests; full pytest; ruff; `verify_upload.py` 100% |
| 9 | Studio Pro: market-first generation, story/docx ingest with 24-page split, DE-EN/ES-EN bilingual front/back matter, one-click full auto, upload-first mobile UI, threaded Flask + watchdog + Drive-backed Colab bootstrap + backup hook | `DONE` | Phase 9 market/ingest/bilingual/full-auto/resilience tests; full pytest **118 passed**; ruff; `verify_upload.py` 100% |
| 10 | Automation, Kaggle self-training, Hugging Face artifact mirroring, strict publication gate and release readiness | `DONE` | Phase 10 tests; full pytest/Ruff; Kaggle dry-run + authenticated read-only probe; demo remains `publication_ready=false` |

## Phase 1 Log

### Files changed

- `docs/PRODUCTION_ROADMAP_STATE.md` (this file)
- `app/services/book_structure_service.py`
- `app/services/story_director_service.py`
- `app/services/render_service.py`
- `app/services/quality_service.py` (lint cleanup required for the ruff gate)
- `app/services/image_fit_service.py` (lint cleanup)
- `app/services/amazon_kdp_service.py` (lint cleanup)
- `app/services/bilingual_service.py` (lint cleanup)
- `app/services/kaggle_service.py` (lint cleanup)
- `app/services/niche_service.py` (lint cleanup)
- `app/services/print_image_service.py` (lint cleanup)
- `scripts/write_book.py` (24-story-page trade default)
- `scripts/produce_book.py`
- `scripts/produce_library.py`
- `scripts/verify_upload.py` (lint cleanup)
- `tests/test_app.py` (updated back-matter expectation)
- `tests/test_phase1_trade_contract.py` (new phase gate)

### Phase 1 decisions

1. `BookStructureService` combines the two story pages of a spread into one
   text/scene block on the left page, so the right page remains pure art and no
   manuscript text or scene description is dropped.
2. Spreads are selected from the beat sheet: the first even story index inside
   `climax` and the first even story index inside `image_of_hope`, ensuring the
   pair never spans two different beats.
3. `produce_book.py` now builds the 32-page structure and renders with
   `render_picture_book_pdf()`.
4. `produce_library.py` accepts `--art-dir` for real illustrations and
   `--writer` for single-language editions.
5. `render_coloring_book_pdf()` deduplicates identical image paths.

### Test results

- Phase test: `python -m pytest tests/test_phase1_trade_contract.py -q` -> **3 passed**
- Full pytest: `python -m pytest -q` -> **49 passed**
- Ruff: `python -m ruff check app scripts tests` -> **All checks passed**
- Real manuscript smoke: `write_book.py --demo --no-llm` -> **24 story pages**, editorial **60.0 PASS**
- Real pack smoke: `produce_book.py` -> **32 pages** (4 front + 24 story + 4 back), spreads **[(21, 22), (27, 28)]**, **0 missing story texts**
- Library smoke: `produce_library.py --only en` -> **32 pages**, **2 spreads**, **22 unique coloring pages**, gate **65.0**
- Optional modes: `--writer` and `--art-dir` both produced a 32-page edition.

## Phase 2 Log

### Files changed

- `docs/PRODUCTION_ROADMAP_STATE.md` (this file)
- `app/services/llm_client.py` (writer model lock, `/api/tags`, Gemma 4 options, thinking-tag cleanup, JSON extraction)
- `app/services/story_writer_service.py` (two-step draft/structure, Pydantic flat page list, craft loop)
- `app/services/picture_book_craft_tool.py` (new craft direction and critique tool)
- `app/services/editorial_review_service.py` (strict gate, repeated-page detection, critical warnings)
- `app/config.py` (strict production policy and writer defaults)
- `scripts/write_book.py` (strict writer/editor, explicit `--demo` bypass, craft output)
- `.env.example` (Ollama/Gemma writer configuration and strict policy)
- `requirements.txt`, `requirements-lite.txt` (Pydantic 2.10+; PyMuPDF range)
- `tests/test_phase2_writer_craft.py` (new phase gate)

### Phase 2 decisions

1. Story writing is locked to `gemma4:12b-it-q4_K_M` through Ollama. Strict
   production calls `/api/tags` before writing and refuses a different model,
   a missing model, a hosted fallback, or the offline scaffold. `--demo` is the
   only explicit bypass.
2. Gemma 4 sampling uses `temperature=1.0`, `top_p=0.95`, `top_k=64`, and
   `num_ctx` from `LLM_NUM_CTX` (default 16384). The writer never combines
   `think=false` with a JSON schema; it uses a free draft and plain JSON
   extraction instead.
3. Writing is two-step: a free draft with `PAGE N:` markers, then a flat
   Pydantic page list. Nested page/scene objects are rejected and retried up to
   three times with the validation error in the prompt. This avoids Gemma's
   nested-structure failure without falling back to fixed story templates.
4. `PictureBookCraftTool` turns the brief into a 32-page arc, page-turn hooks,
   a 10-30 word working target, a hard 50-word ceiling, a 3-4 refrain contract,
   sensory/scene checks, and page-specific revision notes. It contains craft
   rules only, not fixed sentences.
5. The strict editorial gate requires score >= 85, zero errors, and zero
   critical warnings. Critical warnings are reading-level drift, read-aloud
   sentence length, missing sensory detail, weak sensory coverage, and repeated
   pages. The 24-page trade book uses a 10-30 craft window with a hard 50-word
   ceiling; the editorial total budget uses the same 10-50 bounds. Weak text is
   rejected rather than silently accepted.

### Test results

- Phase test: `python -m pytest tests/test_phase2_writer_craft.py -q` -> **13 passed**
- Full pytest: `python -m pytest -q` -> **62 passed**
- Ruff: `python -m ruff check app scripts tests` -> **All checks passed**
- Strict refusal smoke: `STRICT_PRODUCTION=true write_book.py --no-llm` -> exit 2,
  `STRICT_PRODUCTION refuses the offline scaffold`
- Model-lock smoke: unreachable Ollama -> exit 2, `cannot verify ... via /api/tags`
- Sample: `output/phase2_sample/sample_manuscript.json` -> 24 story pages,
  craft **100.0** (not critical), editorial **100.0 PASS**, **0 errors**,
  **0 warnings**, **0 critical warnings**

## Phase 3 Log

### Files changed

- `docs/PRODUCTION_ROADMAP_STATE.md` (this file)
- `app/services/art_pipeline_service.py` (new: reference sheet first, scenes, covers, retries)
- `app/services/image_prompt_compiler.py` (full character reference strings, reference-sheet compiler, reference/seed fields)
- `app/services/image_engine_service.py` (ComfyUI `/upload/image`, LoadImage/KSampler patch, PuLID/IP-Adapter/ControlNet, cover sizing, measured retry loop)
- `app/services/quality_service.py` (real DPI/aspect/contrast/brightness/sharpness/reference/duplicate gates; optional vision judge)
- `app/services/placeholder_art_service.py` (strict-mode refusal unless explicitly allowed)
- `app/services/story_writer_service.py` (persist the character bible in the manuscript)
- `app/services/render_service.py` (front/back cover art in the wrap cover)
- `app/routes/api_routes.py` (reference image, seed and identity method pass-through)
- `scripts/generate_scenes.py` (real character/token flow, `--generate`, `--covers`, `--reference-sheet`, retries)
- `scripts/produce_book.py` (attach generated cover art to the wrap)
- `scripts/produce_library.py` (strict placeholder guard, `--allow-placeholder`, `--demo`, cover art)
- `.env.example` (ComfyUI identity method/node/strength/reference size)
- `tests/test_phase3_art_consistency.py` (new phase gate)

### Phase 3 decisions

1. `ArtPipelineService.generate_book_art()` always generates the
   character/style reference sheet before the story scenes. The sheet uses the
   same style bible, palette and full character tokens. `--reference-sheet`
   reuses an existing sheet, but the sheet is still the first identity anchor.
2. `scripts/generate_scenes.py` reads the full character list from the
   manuscript (written by `StoryWriterService`), builds one stable identity
   string per character (token + visual summary + hair/outfit/species/etc.),
   and passes it to both `PromptService` and `ImagePromptCompiler`.
3. ComfyUI runs upload the reference sheet through `/upload/image`, patch every
   `LoadImage` node, lock the `KSampler` seed, and patch the selected identity
   node: PuLID on Flux, IP-Adapter FaceID Plus v2 or ControlNet on SDXL. The
   method is auto-detected from the workflow or fixed with
   `IMAGE_IDENTITY_METHOD`; `IMAGE_IDENTITY_NODE` selects a specific node.
4. Front and back covers are generated with the same reference sheet and style
   bible at the 6x9 cover-panel size (1800 x 2700 px, 300 dpi), then embedded in
   the wrap cover by `RenderService.render_wrap_cover_pdf()`.
5. `QualityService.evaluate_image()` no longer invents 90.0 scores. It measures
   effective DPI at the print size, aspect ratio, sharpness, contrast,
   brightness, clipping, duplicate hashes, and visual similarity to the reference
   sheet (colour histogram + perceptual hash + edge density, with an optional
   vision judge hook). A failed page is regenerated with a shifted seed; the
   default is the initial attempt plus 3 retries.
6. `STRICT_PRODUCTION=true` refuses `PlaceholderArtService` and refuses a
   provider-less art run. The only exceptions are explicit
   `--allow-placeholder` or `--demo` flags; there is no silent fallback.

### Test results

- Phase test: `python -m pytest tests/test_phase3_art_consistency.py -q` -> **13 passed**
- Full pytest: `python -m pytest -q` -> **75 passed**
- Ruff: `python -m ruff check .` -> **All checks passed**
- Strict placeholder smoke: `STRICT_PRODUCTION=true produce_library.py --only en`
  -> exit 2, `STRICT_PRODUCTION refuses PlaceholderArtService`
- Strict provider smoke: `STRICT_PRODUCTION=true generate_scenes.py --generate`
  -> exit 2, `STRICT_PRODUCTION requires a live image provider`
- Explicit demo smoke: `STRICT_PRODUCTION=true generate_scenes.py --generate --demo`
  -> exit 0, prompts saved, no art invented
- Cover geometry: `ImageEngineService.cover_panel_px("US_6_X_9", 32, dpi=300)`
  -> **1800 x 2700 px**

## Phase 4 Log

### Files changed

- `docs/PRODUCTION_ROADMAP_STATE.md` (this file)
- `app/services/prepress_service.py` (new: ICC CMYK, TIC, PDF/X, print boxes, ISBN-13 helpers)
- `app/services/page_layout_service.py` (KDP constants, outer-edge bleed geometry, spread canvas, wrap cover layout)
- `app/services/render_service.py` (DeviceCMYK vector colours, vector EAN-13, wrap cover, PDF/X output)
- `app/services/text_layout_service.py` (accept CMYK colour objects)
- `app/services/image_fit_service.py` (per-edge bleed placement, sRGB-to-CMYK ICC conversion)
- `app/services/print_image_service.py` (pass per-edge bleed into image fitting)
- `app/services/book_structure_service.py` (RTL physical sides and spread text side)
- `app/services/story_director_service.py` (beat/scene spread scoring, RTL pacing)
- `app/services/art_pipeline_service.py` (spread-canvas art sizing, physical page propagation)
- `app/services/picture_book_craft_tool.py` (spread and reading-direction craft contract)
- `scripts/preflight.py` (page geometry, boxes, crop marks, images, fonts, qpdf, PDF/X, TIC, barcode zone, safe area)
- `scripts/produce_book.py` (prepress, wrap cover, optional embedded barcode, RTL)
- `scripts/produce_library.py` (prepress, wrap cover, optional embedded barcode, RTL)
- `scripts/generate_scenes.py` (attach the same 32-page spread plan used by the renderer)
- `tests/test_phase4_prepress.py` (new phase gate)

### Phase 4 decisions

1. A 32-page 6x9 trade interior uses KDP geometry: 3.175 mm bleed,
   12.7 mm safe margin, 6.35 mm gutter protection. The gutter edge is a trim
   edge, so bleed exists only on the top, bottom and outer edge. Every interior
   page still shares one MediaBox; the TrimBox moves by one bleed on left and
   right pages.
2. The wrap cover is back cover + spine + front cover. Spine width is
   `page_count * paper_thickness_mm`; spine text is suppressed below 100 pages.
   The KDP barcode zone is 50.8 x 30.48 mm, 6.35 mm from the trim edge, on the
   right for LTR books and on the left for RTL books.
3. All vector art is DeviceCMYK. Black text and barcode bars are K-only, so a
   PDF/X conversion does not turn them into rich black. Text panels and cover
   bands are opaque, not transparent, so Ghostscript keeps text and linework as
   vectors instead of flattening each page to an image.
4. Images are colour-managed from sRGB to the configured CMYK ICC profile.
   Per-pixel TIC is clamped by scaling CMY while preserving K, then the PDF is
   measured again with Ghostscript.
5. TIC measurement uses `inkcov` for page metadata and `tiffsep` separations for
   the real per-page maximum. The `tiffsep` output pattern includes `%d`, so
   every page is measured rather than only the first page.
6. PDF/X-1a:2001 is produced by Ghostscript with a generated `PDFX_def.ps`
   OutputIntent and the ICC profile. MediaBox, BleedBox, CropBox and TrimBox are
   written after normalization, because Ghostscript may reset boxes.
7. `barcode_mode="kdp_blank"` draws nothing in the exclusion zone. The
   `embedded` mode validates the ISBN-13 check digit and draws a vector EAN-13
   with K-only bars; strict production refuses placeholder ISBNs.
8. `preflight.py` is the single pre-upload gate for both interior and cover:
   expected size, trim boxes, crop marks, image DPI, embedded fonts, qpdf
   structure, PDF/X OutputIntent, maximum TIC, barcode zone and safe area.
9. RTL books mirror the physical spread side and the barcode side while keeping
   the same page count, trim and spread contract.

### Test results

- Phase test: `python -m pytest tests/test_phase4_prepress.py -q` -> **6 passed**
- Full pytest: `python -m pytest -q` -> **81 passed**
- Ruff: `python -m ruff check app scripts tests` -> **All checks passed**
- Interior smoke: 32-page PDF/X-1a, 155.6 x 234.9 mm, trim boxes consistent,
  fonts embedded, **0 rasterized images**, max TIC **100%** (limit 240%),
  preflight **PASS**
- Cover smoke: 313.0 x 234.9 mm wrap, PDF/X-1a, barcode zone clear in
  `kdp_blank`, vector EAN-13 in `embedded`, preflight **PASS**
- Library smoke: `produce_library.py --only en --no-art --no-prepress --no-market --force`
  -> 32 pages, 2 spreads, 0 skipped
- Book smoke: `write_book.py --demo --no-llm` + `produce_book.py --no-prepress`
  -> 32 pages, 2 spreads, interior + wrap cover + metadata + bundle

## Phase 5 Log

### Files changed

- `docs/PRODUCTION_ROADMAP_STATE.md` (this file)
- `app/services/ebook_service.py` (EPUB 3 Fixed-Layout builder, validator, optional EPUBCheck)
- `app/services/fonts.py` (registered font file paths for EPUB embedding)
- `app/services/render_service.py` (RGB screen PDF with trim geometry, bookmarks and metadata)
- `app/routes/api_routes.py` (optional cover/pages/images for the EPUB endpoint, 400 on validation failure)
- `scripts/produce_book.py` (screen PDF + EPUB in the product pack and export bundle)
- `scripts/produce_library.py` (screen PDF + EPUB per edition)
- `tests/test_phase5_digital.py` (new phase gate)

### Phase 5 decisions

1. The EPUB is a true EPUB 3 Fixed-Layout package: `rendition:layout`
   is `pre-paginated`, `rendition:orientation` is `auto`,
   `rendition:spread` is `landscape`, and the spine carries
   `page-progression-direction` for LTR/RTL books.
2. Every XHTML document uses one viewport. For the 6x9 trade book the
   viewport is 1200 x 1800 (2:3), which matches the trim ratio without
   distorting illustrations.
3. Spread pairs are split from a single wide illustration. The left page gets
   the left half, the right page gets the right half, and the spine itemrefs
   use `page-spread-left` / `page-spread-right`. The cover and single pages use
   `rendition:page-spread-center`.
4. The cover, navigation document, CSS, page XHTML and all fonts are inside the
   EPUB container. Andika and Amiri are embedded as `font/ttf`; RTL books switch
   to Amiri through CSS. Every image has non-empty alt text.
5. Accessibility metadata is included: access modes, alternative text,
   table of contents, no known hazards, a summary, and EPUB Accessibility 1.1.
6. `EbookService.validate_epub_fxl()` is the normative gate. It checks the
   mimetype, container, OPF, rendition metadata, manifest, spine spread
   properties, viewport consistency, alt text, image/font assets, nav toc and
   landmarks. It also runs EPUBCheck when `epubcheck` or `EPUBCHECK_JAR` is
   available. Strict production refuses a missing real cover or missing
   interior illustration.
7. The screen PDF is a separate RGB path. It uses trim-size pages, no bleed,
   no crop marks, embedded TTF fonts, PDF metadata and one bookmark per page.
   The CMYK PDF/X print path is unchanged.
8. `produce_book.py` and `produce_library.py` now emit both the screen PDF and
   the EPUB and include them in the export bundle.

### Test results

- Phase test: `python -m pytest tests/test_phase5_digital.py -q` -> **5 passed**
- Full pytest: `python -m pytest -q` -> **86 passed**
- Ruff: `python -m ruff check app scripts tests` -> **All checks passed**
- EPUB smoke: 33 spine items, viewport `width=1200, height=1800`, embedded
  Andika/Amiri, cover image, alt text, nav toc/landmarks, validator **PASS**;
  EPUBCheck was not installed in this environment.
- RTL smoke: Arabic EPUB uses `page-progression-direction="rtl"`, `lang="ar"`
  and `dir="rtl"`, validator **PASS**.
- Screen PDF smoke: 33 pages, 432 x 648 pt (152.4 x 228.6 mm), only embedded
  TrueType fonts, no DeviceCMYK, no BleedBox, 33 bookmarks, metadata present.
- Book pack smoke: `write_book.py --demo --no-llm` + `produce_book.py --scenes`
  -> 32 pages, screen PDF, EPUB, wrap cover, metadata and bundle.
- Library smoke: `produce_library.py --only en --no-art --no-prepress --no-market --force`
  -> 32 pages, 2 spreads, digital PDF and EPUB produced, 0 skipped.

## Phase 6 Log

### Files changed

- `docs/PRODUCTION_ROADMAP_STATE.md` (this file)
- `.github/workflows/ci.yml` (new: ruff + pytest + system tools + release pack + completeness + smoke)
- `requirements-lite.txt`, `requirements-dev.txt`, `requirements.txt` (production/CI set)
- `requirements-optional.txt` (new: heavy ML, research and deployment extras)
- `.env.example` (strict production, Ollama/Gemma writer, ComfyUI, ICC/PDF-X, barcode, EPUBCheck)
- `.devcontainer/devcontainer.json` (dev requirements + pytest on create)
- `Dockerfile` (Ghostscript, poppler-utils, qpdf, ICC profiles)
- `scripts/produce_full_book.py` (new: idea -> print + digital + EPUB + report in one command)
- `scripts/produce_book.py` (`--barcode-mode`, keeping `--embed-barcode` compatibility)
- `scripts/generate_scenes.py` (`--max-spreads`, `--reading-direction` propagation)
- `scripts/verify_upload.py` (121-file contract, optional/dependency files, 100% output)
- `app/services/prepress_service.py` (TIC headroom for PDF/X conversion, ICC/PDF-X env)
- `app/services/render_service.py` (safe title/subtitle blocks; configurable PDF/X version)
- `app/services/ebook_service.py` (JAR EPUBCheck detection; CSS direction; spine-only landmark)
- `README.md`, `Makefile` (real command chain, env table, `make produce-full`, `make verify`)
- `tests/test_phase6_release_readiness.py` (new phase gate)

### Phase 6 decisions

1. CI installs Ghostscript, poppler-utils, qpdf, an ICC profile and optional
   EPUBCheck, then installs the lite+test set. It runs `ruff`, the full pytest
   suite, the one-command demo pack, an assertion that preflight/EPUB reports
   are PASS, `verify_upload.py`, and the smoke test.
2. The heavy stack is no longer installed by CI: `faiss`, `sentence-transformers`,
   `opencv`, `kaggle`, `matplotlib`, `pdf2image`, `scikit-image`, Postgres and
   MinIO clients live in `requirements-optional.txt`. `requirements.txt` remains
   the full stack; `requirements-dev.txt` is the CI set.
3. `scripts/produce_full_book.py` is the single production entry point. It
   requires real provider art unless `--art-dir`, `--no-art` or `--demo` is
   explicit; it records demo mode, art coverage, preflight codes and EPUB
   validation in `release_report.json`. A failing stage stops the command with
   a non-zero exit code.
4. The old six-command chain remains available, but README and Makefile now lead
   with the one-command path and its output contract.
5. `.env.example` is a strict-production template: `STRICT_PRODUCTION=true`,
   the locked Gemma 4 writer, ComfyUI workflow/identity settings, a CMYK ICC
   path, 240% TIC, PDF/X version and the KDP barcode policy. No placeholder-art
   switch exists; placeholder use is only an explicit demo/CLI exception.
6. `verify_upload.py` now counts git-tracked plus untracked non-ignored source
   files (so it works before the commit and in a fresh clone), includes the new
   CI/dependency/phase files as critical, and prints `completeness: 100%` and
   `verdict: COMPLETE`.
7. Prepress leaves 12% TIC headroom at the image level because the Ghostscript
   PDF/X conversion can lift measured tiffsep coverage; the final PDF/X gate
   still enforces 240%. Title-page text now uses the same safe-area block as
   story text, so long subtitles wrap instead of entering the margin.
8. Debian/Ubuntu install EPUBCheck as a JAR symlink, not a shell wrapper. The
   validator now detects a ZIP/JAR executable and runs it with `java -jar`.
   EPUBCheck also exposed two real EPUB issues: a prohibited CSS `direction`
   property and a landmark pointing at `nav.xhtml` (not a spine item). Both are
   fixed; direction is carried by the XHTML `dir` attribute.

### Test results

- Phase test: `python -m pytest tests/test_phase6_release_readiness.py -q` -> **5 passed**
- Full pytest: `python -m pytest -q` -> **91 passed**, 2 third-party warnings
- Ruff: `python -m ruff check app scripts tests` -> **All checks passed**
- Completeness: `python scripts/verify_upload.py --path .` -> **121 source files**,
  **90/90 critical files**, `completeness: 100%`, `verdict: COMPLETE`
- Unified demo pack with placeholder art + CMYK prepress:
  interior **32 pages**, PDF/X-1a, trim boxes consistent, fonts embedded,
  safe area clear, max TIC **236.86%**, preflight **PASS**; wrap cover preflight
  **PASS** (max TIC **232.94%**); EPUB FXL validator **PASS** with **33 spine items**;
  release report **PASS**.
- EPUBCheck 4.2.6 run with OpenJDK 21 (Debian JAR): **0 fatals / 0 errors /
  0 warnings**, validator **PASS**.
- CI-equivalent local sequence: ruff, full pytest, one-command demo pack,
  report assertions, `verify_upload.py`, and `smoke_test.py` all pass. The
  workflow itself runs on the first push/PR; system packages and the lite
  dependency set were exercised in a clean virtual environment.

## Phase 7 Log

### Files changed

- `docs/PRODUCTION_ROADMAP_STATE.md` (this file)
- `app/services/image_engine_service.py` (commercial SDXL policy, checkpoint/LoRA patch chain, metadata trigger words, photoreal opt-in)
- `app/services/image_prompt_compiler.py` (LoRA trigger-word priority inside the CLIP budget)
- `app/services/prompt_service.py` (trigger words in scene recipes)
- `app/services/art_pipeline_service.py` (style/character trigger propagation)
- `app/services/lora_trainer_service.py` (new: dataset validation, 1024px crops, repeats/captions, Kohya TOML/step plan, direct training)
- `scripts/generate_scenes.py` (`--checkpoint`, `--allow-photoreal-checkpoint`, `--style-lora*`, `--character-lora*`, `--lora-dir`)
- `scripts/train_character_lora.py` (new: prepare-only/dry-run and execute CLI)
- `assets/workflows/sdxl_storybook_api.json` (new: SDXL + IP-Adapter + ControlNet + two chained LoraLoader nodes)
- `.env.example` (SDXL checkpoint/policy, Style/Character LoRA, LoRA dir, Kohya script)
- `README.md` (SDXL + LoRA usage and training path)
- `scripts/verify_upload.py` (125-file contract at Phase 7; now 136 files with Phase 8)
- `tests/test_phase7_sdxl_lora.py` (new phase gate)

### Phase 7 decisions

1. Strict production accepts SDXL 1.0 Base, OpenRAIL/OpenRAIL++ and custom
   commercial illustration checkpoints. It rejects FLUX.1-dev/FLUX.2-dev,
   SDXL-Turbo, non-commercial markers and unknown licences. Juggernaut XL,
   RealVisXL and other photoreal checkpoints are blocked unless
   `--allow-photoreal-checkpoint` or `IMAGE_ALLOW_PHOTOREAL=1` is explicit.
   `QualityService` and `max_retries=3` remain unchanged.
2. The ComfyUI template chains `CheckpointLoaderSimple` → Style `LoraLoader`
   → Character `LoraLoader` → CLIPTextEncode/KSampler, with IP-Adapter and
   ControlNet on the reference sheet. The service can inject the checkpoint,
   both LoRA names and strengths, and bypass the character node cleanly when no
   hero LoRA exists yet; the reference sheet + IP-Adapter path remains active.
3. `<lora_base>.metadata.json` supplies `trigger_words` and recommended
   strengths. The compiler keeps trigger words in its high-priority CLIP
   segments, and character LoRAs can be auto-discovered from `LORA_DIR` by the
   hero name, id or metadata trigger token.
4. `LoraTrainerService.prepare_dataset()` accepts 10–20 images (15–20 target),
   rejects duplicates, corrupt/small/blurry inputs, crops to 1024 × 1024, records
   close/medium/full shot coverage, and writes the Kohya repeats folder plus one
   `.txt` caption per image. The package targets ~1500 steps with rank 32
   (16–64), AdamW8bit and LR 1e-4; `--prepare-only`/`--dry-run` work without
   sd-scripts, and `--execute` copies the resulting `.safetensors` and metadata
   into `LORA_DIR` when `sdxl_train_network.py` is available.

### Test results

- Phase test: `python -m pytest tests/test_phase7_sdxl_lora.py -q` -> **8 passed**
- Full pytest: `python -m pytest -q` -> **99 passed**, 2 third-party warnings
- Ruff: `python -m ruff check app scripts tests` -> **All checks passed**
- Completeness: `python scripts/verify_upload.py --path .` -> **125 source files**,
  **94/94 critical files**, `completeness: 100%`, `verdict: COMPLETE`
- Policy smoke: SDXL Base/OpenRAIL accepted; SDXL-Turbo, FLUX.1-dev and
  photoreal checkpoints rejected in strict mode; photoreal accepted only with
  the explicit override.
- Workflow smoke: 15-node API graph; two `LoraLoader` nodes chained; CLIP from
  node 11; IP-Adapter + ControlNet present; trigger words injected into prompts.
- Trainer smoke: 15 images -> 15 × 1024px PNG + 15 captions; 15 × 10 × 10 / 1
  = **1500 steps**; TOML contains AdamW8bit, rank 32 and total_steps.

At this point in the historical log, Phases 1–7 were closed. Phases 8–10 and
the post-Phase 9 production fixes are documented below.

## Phase 8 Log

### Files changed

- `docs/PRODUCTION_ROADMAP_STATE.md` (this file)
- `app/routes/studio_routes.py` (new: `/dashboard`, `/studio`, project workspace, PIN gate, JSON API, safe downloads)
- `app/services/studio_service.py` (new: project folders, idea/book JSON, manuscript parser, page editor, uploads, gallery, downloads, write/art/produce runners, Ollama unload, coloring book + ZIP)
- `app/services/job_service.py` (new: persisted, sequential one-worker job manager)
- `app/services/art_pipeline_service.py` (`only_pages` for per-page regeneration)
- `scripts/generate_scenes.py` (`--only-page` for targeted regeneration)
- `app/templates/studio_base.html`, `studio_login.html`, `studio_dashboard.html`, `studio_project.html` (new mobile UI)
- `app/static/css/studio.css`, `app/static/js/studio.js` (new responsive dark cockpit + 3-second job polling)
- `app/routes/__init__.py`, `app/routes/public_routes.py` (register studio blueprint; old dashboard kept at `/legacy-dashboard`)
- `app/config.py`, `app/__init__.py`, `.env.example` (PIN, studio/job directories, demo-job switch)
- `run_server.py` (default `127.0.0.1`; Tailscale-only exposure)
- `scripts/start_tailscale_ui.sh` (new: normal TUN + Colab userspace Tailscale launcher)
- `scripts/verify_upload.py` (136-file contract, Phase 8 critical files)
- `README.md` (dashboard, Tailscale, Colab, endpoints)
- `tests/test_web_dashboard.py` (new phase gate)

### Phase 8 decisions

1. Projects are filesystem-scoped JSON workspaces under `output/studio/<slug>-<id>/`:
   `project.json`, `idea.json`, `book.json`, `art/`, `pack/`, `uploads/`,
   `training/`. No database migration is required, and the existing scripts keep
   their JSON contracts.
2. The dashboard is mobile-first and RTL by default with Arabic labels and
   English production terms. It uses a dark, high-contrast theme, large touch
   targets, a sticky section nav, and a light/dark-ready CSS variable palette.
3. `TALEFORGE_ACCESS_PIN` protects `/dashboard`, `/studio`, all `/studio/api`
   and `/api/studio` routes. API requests without a session receive `401
   pin_required`; browser requests redirect to `/studio/login`. The PIN compare
   uses `hmac.compare_digest`, and `next` is restricted to local paths.
4. Uploads use `secure_filename`, per-project folders, extension allowlists,
   Pillow verification, unique names, and `Path.is_relative_to()` checks.
   Download routes resolve and reject any path outside the project.
5. Jobs are persisted JSON records with a full log and a 120-line tail. A single
   `ThreadPoolExecutor(max_workers=1)` serializes writer, SDXL/LoRA and
   CPU prepress jobs on a 15 GB Colab GPU. The dashboard polls every 3 seconds.
6. The write job runs `scripts/write_book.py`, then calls Ollama
   `/api/generate` with `keep_alive: 0` to unload Gemma before SDXL. The art job
   runs `scripts/generate_scenes.py` with the saved reference sheet; the produce
   job runs `scripts/produce_book.py`, builds a coloring PDF, and creates the
   complete ZIP.
7. `--only-page` regenerates one page (the left page when the target is a spread
   right half) while reusing the project reference sheet and skipping covers.
8. `run_server.py` now binds to `127.0.0.1`. `scripts/start_tailscale_ui.sh`
   auto-detects Colab and starts `tailscaled --tun=userspace-networking`, then
   `tailscale serve --bg 5000`; it never uses Funnel.

### Test results

- Phase test: `python -m pytest tests/test_web_dashboard.py -q` -> **6 passed**
- Full pytest: `python -m pytest -q` -> **107 passed**, 2 third-party warnings
- Ruff: `python -m ruff check app scripts tests` -> **All checks passed**
- Completeness: `python scripts/verify_upload.py --path .` -> **136 source files**,
  **105/105 critical files**, `completeness: 100%`, `verdict: COMPLETE`
- API smoke: create project -> 24-page scaffold -> manuscript upload -> page edit
  -> approve -> noop background job -> downloads listing -> safe download.
- Security smoke: PIN redirect/401; malicious `../../evil.png` upload saved as
  `evil.png` inside `uploads/references/`; `../` download rejected.
- Tailscale launcher: `bash -n scripts/start_tailscale_ui.sh` -> OK.

### Post-Phase 8 login fix

The first Tailscale deployment exposed a cookie-only login failure: a correct
PIN returned `302 /dashboard`, but the next request redirected back to login.
`ProductionConfig` forced `SESSION_COOKIE_SECURE=True`; browsers silently drop
that cookie on `http://100.x.y.z:5000`, so the session never reached the
dashboard. The HTTPS Serve hostname was unaffected.

- `SESSION_COOKIE_SECURE` is now configurable and defaults to `0`, because
  Tailscale/WireGuard encrypts the tailnet transport. Set it to `1` only for a
  public HTTPS deployment.
- The login route strips surrounding whitespace from the configured and
  submitted PIN and logs accepted/rejected attempts without logging the PIN.
- `TAILSCALE_DIRECT=1` binds Flask to `0.0.0.0` so raw tailnet-IP access works;
  the default remains `127.0.0.1` for the Serve proxy.
- Regression tests cover production HTTP login, whitespace-tolerant PIN entry,
  and wrong-PIN rejection.
- Post-fix gate: `python -m pytest tests/test_web_dashboard.py -q` -> **8 passed**;
  full pytest -> **107 passed**; `ruff check app scripts tests` -> clean.

## Phase 9 Log

### Files changed

- `docs/PRODUCTION_ROADMAP_STATE.md` (this file)
- `app/services/story_ingest_service.py` (new: TXT/MD/JSON/DOCX extraction, 24-page balanced split, scene briefs)
- `app/services/market_research_service.py` (mandatory pre-writing brief: demand, saturation, competitors, evidence, basis, confidence, bilingual keywords)
- `app/services/book_structure_service.py` (localized copyright/back matter for EN/DE/ES + bilingual front/back matter)
- `app/services/metadata_service.py` (bilingual pair, listing title, SEO keywords, language-secondary metadata)
- `app/services/story_writer_service.py` (page-aligned second-language translation with a safe fallback contract)
- `app/services/studio_service.py` (market-first write, ingest, bilingual alignment, full-auto pipeline, preflight, backup hook)
- `app/services/job_service.py` (stage progress persistence + optional backup mirror)
- `app/services/bilingual_service.py`, `app/services/picture_book_craft_tool.py` (pair codes; market brief injected into the craft blueprint)
- `app/routes/studio_routes.py` (ingest/market APIs, full-auto job action, explicit DE-EN/ES-EN options)
- `app/templates/studio_dashboard.html`, `studio_project.html`, `app/static/js/studio.js`, `app/static/css/studio.css` (upload-first UI, fill defaults, full auto, stage progress, heartbeat/reconnect)
- `app/config.py`, `app/__init__.py`, `.env.example`, `run_server.py` (backup dir, ProxyFix, threaded server, no reloader)
- `scripts/produce_book.py` (explicit demo-only editorial-warning flag; bilingual front/back matter)
- `scripts/write_book.py` (market brief before writing)
- `scripts/start_tailscale_ui.sh`, `scripts/tailscale_watchdog.sh` (new watchdog), `scripts/colab_bootstrap.sh` (new persistent Colab setup)
- `scripts/verify_upload.py` (140-file contract, Phase 9 critical files)
- `tests/test_phase9_studio_pro.py` (new phase gate)
- `README.md`

### Phase 9 decisions

1. **Strict non-regression:** every Phase 1–8 contract is preserved. The SDXL
   commercial policy, 6.35 mm heel/safe protection, PDF/X-1a + TIC ≤ 240%,
   EPUB 3 FXL, PIN lock and Tailscale transport are untouched. Phase 9 only adds
   services, routes, UI controls and orchestration around them.
2. **Market before writing:** `StudioService.write`, `ingest` and `full_auto`
   call `MarketResearchService.build_brief()` first and persist
   `market_brief.json` in the project. The brief is evidence-labelled
   (`basis`, `confidence`, `before_writing`), so a dataset-free run is never
   presented as market truth.
3. **Ingest is deterministic:** the splitter keeps the author's sentences,
   balances long sentences at clause/word boundaries, returns exactly 24 pages,
   and writes a concrete scene brief per page. Empty pages are only possible when
   the uploaded story is shorter than 24 pages; the warning is stored.
4. **Bilingual editions are explicit:** `de-en` and `es-en` are first-class
   project language codes. Front/back matter is localized in DE/ES/EN, story
   pages carry `text_secondary`, and metadata produces bilingual listing titles,
   keywords and `bilingual_pair`. When the LLM is unavailable, demo mode mirrors
   the primary text and records a visible notice; production raises instead.
5. **Full auto is one sequential pipeline:** market → story/ingest → bilingual
   alignment → editorial review → Ollama unload → SDXL/LoRA art/covers → PDF/X +
   EPUB + coloring book + ZIP → preflight. It emits stage percentages to the
   persisted job record. Demo mode may continue past editorial findings only
   through the explicit `--allow-review-warnings` flag; production still refuses.
6. **Mobile resilience:** uploads are visible on the first dashboard screen;
   defaults fill in one tap; the job panel shows stage text; polling survives
   network drops and reconnects; a heartbeat banner reports offline state.
7. **Colab persistence:** `scripts/colab_bootstrap.sh` keeps Ollama models,
   ComfyUI model folders, studio data and backups on Google Drive. The Python
   venv stays on Colab's fast `/content` disk because a venv on Drive causes
   `Input/output error` and very slow imports. `scripts/tailscale_watchdog.sh` keeps
   `tailscaled`, `tailscale serve` and the threaded Flask process alive.

### Test results

- Phase test: `python -m pytest tests/test_phase9_studio_pro.py -q` -> **8 passed**
- Full pytest: `python -m pytest -q` -> **115 passed**, 2 third-party warnings
- Ruff: `python -m ruff check app scripts tests` -> **All checks passed**
- Completeness: `python scripts/verify_upload.py --path .` -> **140 source files**,
  **109/109 critical files**, `completeness: 100%`, `verdict: COMPLETE`
- Smoke: `python scripts/smoke_test.py` -> **SMOKE TEST: ALL PASSED**
- Real demo full auto: market → ingest → 24 pages → review → placeholder art →
  PDF/X draft + EPUB + coloring book + ZIP → preflight in ~85 s on CPU; the demo
  preflight reports expected warnings because prepress is explicitly skipped.
- Watchdog/bootstrap syntax: `bash -n scripts/start_tailscale_ui.sh`,
  `bash -n scripts/tailscale_watchdog.sh`, `bash -n scripts/colab_bootstrap.sh`
  -> OK.

## Post-Phase 9 Log — production fixes

### What changed

- Character images can be uploaded in the same story-ingest request as the
  manuscript (`character_images`, `character_names`). Each image is linked to a
  character, mirrored into `training/characters/`, saved under
  `uploads/characters/<slug>/`, and assembled into `reference_sheet.png`.
  `full_auto` reuses that reference sheet for scene and cover generation.
- KDP inside margin is now **9.6 mm** (0.375 in) for 24–150 page bleed books;
  the heel/inside edge has no bleed and the wrap cover is unchanged. Preflight
  rejects a smaller gutter and explains the KDP rule.
- EPUB and RGB screen PDF now adapt JPEG quality and dimensions to stay under
  the 15.5 MB Send-to-Kindle limit. Both record `size_bytes`, `size_mb` and
  `within_send_to_kindle_limit` in their validation reports.
- Bilingual metadata exposes `kdp_language`, `bilingual_edition`, `cover_badge`
  and a `cover` object, with a visible `Bilingual Edition · DE-EN` badge string
  in the listing copy.
- `scripts/colab_bootstrap.sh` no longer creates or syncs a virtualenv on Drive.
  Runtime Python lives in `/content/taleforge-venv`; durable data, models,
  projects, outputs and JSON backups stay in `MyDrive/TaleForge_Books`.

### Verification

- Phase 9 gate: **11 passed** (including character-image upload, KDP gutter,
  EPUB/screen size, bilingual metadata and Colab bootstrap assertions).
- Full suite: **118 passed**.
- `ruff check app scripts tests`: all checks passed.
- `scripts/verify_upload.py`: 109/109 critical files, completeness 100%.
- Real art smoke with two uploaded character images produced 24 scene images
  and a reusable `reference_sheet.png`; the `generate_scenes.py` command
  included `--reference-sheet`.

## Phase 10 Log — automation, self-training and the publication gate

### What changed

- `app/services/kaggle_service.py`: readiness now imports
  `kaggle.api.kaggle_api_extended.KaggleApi` instead of trusting
  `find_spec("kaggle")`. The local `kaggle/` job folder can no longer produce a
  false "installed" result. `probe(live=True)` authenticates and makes one
  read-only API call; `scripts/kaggle_sync.py --status` prints the probe.
- `app/services/market_data_service.py` + `app/services/kaggle_service.py`:
  Kaggle intake now reports the real parsed-title count (`rows`) and full file
  paths in provenance; the previous manifest lookup always returned zero.
- `app/services/publication_gate_service.py` (new) + `scripts/quality_gate.py`
  (new): strict publication gate for KDP preflight, 300 dpi artwork,
  character/scene consistency and EPUB 3 FXL. `produce_full_book.py` writes
  `quality_gate.json` and `publication_ready`; demo runs are never
  publication-ready. Studio `full_auto` raises in production when the gate fails.
- `kaggle/jobs/train-lora/` (new) + `.github/workflows/train-lora.yml` (new) +
  `scripts/upload_lora.py` (new): weekly GPU LoRA self-training from
  `training/characters/<hero>/`, with weights uploaded to a private Hugging Face
  model repo.
- `.github/workflows/kaggle-full-auto.yml`: validates required secrets and the
  real Kaggle authentication before pushing, and defaults the Hugging Face mirror
  to `auto` when `HF_TOKEN` is present.
- `scripts/verify_upload.py`: updated file contract (156 source files,
  124 critical files).

### Verification

- `python -m pytest -q` -> all tests passed.
- `ruff check app scripts tests` -> all checks passed.
- `scripts/verify_upload.py --path .` -> 156/156 source files, 124/124 critical,
  completeness 100%, verdict COMPLETE.
- `scripts/produce_full_book.py --demo --no-llm --out output/e2e` -> pack PASS;
  preflight interior/cover PASS; EPUB PASS; quality gate FAIL as expected for
  demo art; `publication_ready = false`.
- `scripts/kaggle_sync.py --status` -> `configured: true`, `auth_ok: true`,
  `live_ok: true` (20 datasets returned).
- `scripts/kaggle_runner.py --job full-auto --dry-run` and
  `--job train-lora --dry-run --gpu` -> staging and metadata OK.
- Private Hugging Face upload -> `youssine/taleforge-outputs` (private dataset),
  93 files, including `release_report.json` and `quality_gate.json`.


## Post-Phase 10 — CI and security gate remediation (2026-12-28)

### Trigger and scope

- The last pre-remediation `main` candidate was `d9e70a830d22ed114380ec7c11983408520647bd`.
- GitHub Actions CI run `52176999606` failed in the unified verification step; CodeQL run `52176999653` passed.
- The regression was in the release/verification tooling, not a demonstrated failure of the book-rendering pipeline. Phase 6 is reopened until the complete candidate gate passes.
- All work is isolated on `fix/ci-quality-security-gates-2026-12-28`; `main` has not been changed.

### Remediation implemented on the branch

- Align the Phase 6 test with the unified `verify_local.py --security` workflow instead of checking removed legacy command lines.
- Give the inventory test an explicit Git-tracked-only mode so temporary root files produced by earlier tests cannot alter the repository completeness count. The branch inventory is recalculated from the tracked tree.
- Restrict the orchestration-adapter mypy check from following unrelated application imports; retain type checking of the adapter itself.
- Save the complete Bandit JSON report as a CI artifact and make Medium/High findings blocking.
- Add `pip check`, upgrade the pinned core dependencies, and scope the one remaining Pillow ImageMath advisory exception to `CVE-2026-137940`; the exception and source-level regression guard are documented separately.
- Replace unsafe XML parsing for uploaded EPUB/DOCX content with `defusedxml` and add DTD/entity regression tests.
- Replace unsafe URL opener usage with validated HTTP(S) clients, explicit timeouts, no automatic redirects, and destination validation.
- Resolve Hugging Face dataset/model revisions to immutable 40-character commit SHAs in strict production, propagate the SHA to every related listing/download, and add tests that reject branch-name revisions.

### Verification still required

- GitHub Actions must pass for the final branch head, including the full test suite, Ruff, mypy adapter, Bandit Medium/High gate, pip-audit, demo release build, preflight/EPUB assertions and smoke test.
- The CodeQL workflow must pass on the draft pull request.
- No merge or publication-readiness claim is made by this remediation log. Demo output remains `publication_ready=false`.
