# TaleForge Studio — agent notes

## Permanent rules

- **No deterministic text patching.** Never add stock prose, fixed page-turn
  clauses, sensory fillers, synonym maps, or automated phrase rewrites. Every
  story or illustration-cue repair must come from the writer model. The
  regression lock is `tests/test_no_fixed_text_injection.py`.
- **Never print secrets.** Do not echo `HF_TOKEN`, `KAGGLE_KEY`,
  `KAGGLE_API_TOKEN`, `TAILSCALE_AUTH_KEY`, or any credential value. Status
  helpers may return booleans or roles only.
- **Never install or start Tailscale in this container.**
- **No local production art.** The container has no GPU; real image generation
  runs on Kaggle GPU through `scripts/kaggle_runner.py`.
- **Keep probes separate from production.** A scene probe must not claim
  `publication_ready=true`; publication requires every gate and artifact.

## Skills

- [TaleForge pipeline](.agents/skills/taleforge-pipeline/SKILL.md) — production
  stages, Kaggle Full Auto, editorial gates, and release readiness.
- [TaleForge art direction](.agents/skills/taleforge-art-direction/SKILL.md) —
  references, SDXL/IP-Adapter, scene consistency, and 300 DPI print art.
- Path-scoped rules live in `.agents/skills/*.paths.md` and apply only when
  editing their listed files.

## Build and test

```bash
python -m pip install -r requirements-dev.txt
python -m ruff check app scripts tests kaggle
python -m pytest -q
python scripts/verify_upload.py --path .
```

## Production entry points

- Approved manuscript:
  `assets/manuscripts/luna_and_the_lantern_forest.json`.
- References:
  `python scripts/generate_references.py --book <manuscript> --out <dir> --approve`.
- Full book:
  `python scripts/produce_full_book.py --manuscript <manuscript> --generate-references --approve-references --out <dir>`.
- Publication gate: `app/services/publication_gate_service.py`; only
  `release_report.json.publication_ready=true` means release-ready.

Detailed operational notes live in each skill's `references/guide.md`.
