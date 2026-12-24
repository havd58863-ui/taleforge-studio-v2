# TaleForge Pipeline Reference

Detailed operational notes for the `taleforge-pipeline` skill.

## Production chain

`scripts/produce_full_book.py` is the source of truth. It runs:

1. Market and idea preparation (or accepts `--manuscript`).
2. Story writing, editorial review, and manuscript quality gates.
3. Book structure and page planning.
4. Character reference generation and approval.
5. Art direction, scene prompts, art generation, scene alignment, and visual review.
6. Print image preparation and super-resolution.
7. CMYK/PDF-X interior, wrap cover, RGB screen PDF, and EPUB 3 FXL.
8. Preflight, EPUB validation, derived editions, and `PublicationGateService`.
9. `release_report.json` with `status`, `publication_ready`, artifacts, checks, and timings.

## Manuscript and editorial rules

- The writer model is the only source of repaired prose.
- A rejected manuscript must be written to `rejected_manuscript.json` and
  recorded in production lessons; do not silently replace it.
- The editorial gate may repair only the pages it flags. If the writer refuses
  after its repair rounds, surface the rejection.
- A final-page action hook may be a deliberate series hook; static secrets and
  mid-book unresolved mysteries still fail `open_mystery`.
- Derived editions must pass proofreading and fidelity checks. Names, labels, or
  summaries are not valid page translations.

## Kaggle Full Auto

- Workflow: `.github/workflows/kaggle-full-auto.yml`.
- Runner: `scripts/kaggle_runner.py`; job: `kaggle/jobs/full-auto/main.py`.
- Probe mode sets `TALEFORGE_SCENE_PROBE=true`, skips publication-only stages,
  and returns a scene-probe report.
- The credential preflight calls `scripts/kaggle_sync.py --status` and expects
  stdout to be JSON only. Kaggle SDK warnings must go to stderr.
- A probe result is not a publication result. Inspect `job_report.json`,
  `scene_probe_report.json` or `text_report.json`, and the log artifact.

### Common failure signatures

- `text/edition preparation failed` — inspect `editions_report.json` and
  `proofreading.json`; check fidelity and page word ratios.
- `write_book.py` exit 1/2 — inspect `rejected_manuscript.json` and
  `writer_feedback.jsonl`; the writer refused or the editorial gate rejected.
- `page ... needs a concrete illustration scene` — the scene cue is a generic
  caption; repair it through the writer path, never with stock prose.
- `open_mystery` — a mystery phrase has no later resolution. A final-page
  concrete action hook is allowed; static or mid-book mysteries are not.
- `Kaggle is not configured` or JSON parse error from `kaggle_sync.py` —
  credential preflight output is contaminated or credentials are missing.

## Automation

- `.github/workflows/kaggle-full-auto.yml` runs publication mode on Kaggle GPU
  and fails unless `release_report.json.publication_ready` is true.
- `.github/workflows/train-lora.yml` runs weekly, downloads the newest approved
  reference pack, trains character LoRAs, and uploads weights.
- `.github/workflows/train-writer.yml` trains the writer adapter.
- Both GPU workflows allow long runs; the Kaggle GPU quota itself is limited to
  six hours per session.

## Current operational notes

- The private Ollama shelf dataset is
  `<kaggle-user>/taleforge-ollama-gemma4-12b`; set
  `TALEFORGE_OLLAMA_SHELF_DATASET`.
- Kaggle loses executable bits and symlinks on read-only mounts;
  `prepare_model_tree()` stages a writable copy before starting Ollama.
- `KaggleService` prefers `KAGGLE_API_TOKEN`; a legacy read-only `KAGGLE_KEY`
  cannot upload datasets or push kernels.
- `verify_upload.py` checks the expected source tree. Update its counts only
  when the core file inventory genuinely changes.
