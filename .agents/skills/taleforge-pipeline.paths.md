---
paths:
  - scripts/produce_full_book.py
  - scripts/write_book.py
  - scripts/kaggle_runner.py
  - scripts/kaggle_sync.py
  - kaggle/jobs/full-auto/main.py
  - app/services/publication_gate_service.py
  - app/services/edition_service.py
  - app/services/story_writer_service.py
  - app/services/manuscript_quality_service.py
---

# TaleForge pipeline path rules

- Preserve the stage order and every gate; never skip a gate to force a pass.
- Never add deterministic stock prose, page-turn clauses, sensory fillers, or
  synonym rewrites. Repairs must come from the writer model.
- Keep `publication_ready=false` when an artifact, review, or validation is
  missing.
- Keep probe-only behavior behind `TALEFORGE_SCENE_PROBE`; never let a probe
  claim publication readiness.
- Run `python -m ruff check app scripts tests kaggle` and the focused pytest
  files after changing pipeline code.
