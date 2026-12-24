---
name: taleforge-pipeline
description: This skill should be used when the user asks to "run the TaleForge pipeline", "produce a full book", "fix Kaggle Full Auto", "debug the manuscript or editorial gate", "prepare character references", "build the PDF/EPUB pack", or mentions full-auto, scene probe, release readiness, derived editions, or publication_ready for this repository.
---

# TaleForge Pipeline

Operate the end-to-end picture-book pipeline without bypassing its editorial,
art, print, or publication gates. Use this skill for production runs, Kaggle
Full Auto failures, gate repairs, and release-readiness checks.

## Read first

- `AGENTS.md` for permanent repository rules.
- `scripts/produce_full_book.py` for the executable stage order.
- `app/services/publication_gate_service.py` for the final gate keys.
- `references/guide.md` for detailed commands, failure signatures, and
  automation notes.

## Stage order

1. Market brief and niche selection.
2. Idea and story brief.
3. Manuscript writing and editorial/literary gate.
4. Book structure, page plan, spreads, and text positions.
5. Character reference pack and approval.
6. Color script, scene prompts, and art generation.
7. Scene alignment, visual review, and print super-resolution.
8. CMYK/PDF-X interior, wrap cover, RGB screen PDF, and EPUB 3 FXL.
9. Preflight, EPUB validation, derived editions, and publication gate.

Do not skip a gate to make a run green. A probe may skip publication work, but
a production run must leave `publication_ready=true` only after every gate
passes.

## Hard rules

- Never patch story prose, illustration cues, page turns, or sensory details
  with deterministic stock text. Repairs must come from the writer model.
  `tests/test_no_fixed_text_injection.py` is the regression lock.
- Never print `HF_TOKEN`, `KAGGLE_KEY`, `KAGGLE_API_TOKEN`,
  `TAILSCALE_AUTH_KEY`, or any credential value.
- Never install or start Tailscale in this container.
- Do not generate production art locally. Real art runs on Kaggle GPU.
- Keep probe runs explicit: `TALEFORGE_SCENE_PROBE=true` and
  `scene_probe=true`; do not treat a probe as a publication run.
- Preserve `publication_ready=false` when a required artifact or review is
  missing.

## Commands

Approved manuscript path:

```bash
python scripts/generate_references.py \
  --book assets/manuscripts/luna_and_the_lantern_forest.json \
  --out output/full_book/references --approve

python scripts/produce_full_book.py \
  --manuscript assets/manuscripts/luna_and_the_lantern_forest.json \
  --generate-references --approve-references \
  --out output/full_book
```

Focused checks:

```bash
python -m ruff check app scripts tests kaggle
python -m pytest -q
python scripts/verify_upload.py --path .
```

Kaggle probe:

```bash
gh workflow run kaggle-full-auto.yml --ref main \
  -f scene_probe=true -f exclude_niche=moving_house
```

Read the downloaded artifact and the job report before declaring success.

## Gate expectations

The publication gate must see KDP margins, 300 DPI art, an approved reference
pack, production (non-placeholder) art, character and scene consistency,
visual review, proofreading, EPUB validation, and `demo_excluded=true`.
A missing or false check is a failure, not a warning.

## Additional resources

- `references/guide.md` — detailed stage map, Kaggle failure signatures, and
  current automation notes.
