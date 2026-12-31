# Production readiness completion — execution plan (2026-12-31)

## Goal
Close the remaining engineering gaps between "passes tests" and "can run a real
Kaggle production test": repair the red PR #10 gate, keep PR #11 limited to its
own hardening, pin the dependency graph, and harden runtime behaviour
(auth throttle, job persistence, run isolation, subprocess/except handling).

## Non-goals
- No GPU run, no LoRA training, no paid provider call, no `workflow_dispatch`.
- No merge to `main`; PRs are prepared for a human merge.
- No weakening of editorial, art, print or publication gates.

## Current evidence (read this session)
- PR #10 head `fe7a02e`, CI run `52777991939` fails at
  "Full local quality and security verification".
- Reproduced locally at `fe7a02e`: 327 tests, 4 failures — 3 are
  Ghostscript-only (CI installs `gs`), 1 is real:
  `tests/test_app.py::test_print_prepare_upscales_and_reports_a_gate`
  → `ValueError: a trusted root is required for image inspection`.
- Root cause: `app/services/print_image_service.py:89` calls
  `QualityService.evaluate_image(final_path, ...)` without `allowed_root`,
  while `QualityService.evaluate_image` (hardened in #10) refuses to inspect
  without a trusted root. Every `PrintImageService.prepare()` caller is broken:
  `/api/print/prepare`, `PrepressService.prepare_image`, `scripts/print_prep.py`.
- PR #11 (`fix/production-hardening-2026-12-31`) is green (run `53000306473`)
  but already contains this repair as part of its root threading.

## Files
- Modify: `app/services/print_image_service.py` (root for its own output),
  `tests/test_print_image_service.py` or `tests/test_app.py` (regression),
  `scripts/print_prep.py`, `app/services/prepress_service.py` (pass config root).
- Then rebase `fix/production-hardening-2026-12-31` onto the repaired #10 head.
- Later tasks: `requirements/locks/*.txt`, `.github/workflows/ci.yml`,
  `scripts/verify_local.py`, `app/services/login_throttle.py`,
  `app/services/job_service.py`, `app/routes/api_routes.py`.

## Tasks
1. T1 — Regression tests for print gating (default root + explicit root refusal);
   watch RED on `fe7a02e`, then implement the minimal fix; full suite.
2. T2 — Push the fix to PR #10, confirm CI green on its own head.
3. T3 — Rebase PR #11 onto the repaired head; confirm its diff contains only
   hardening and CI stays green.
4. T4 — PR housekeeping: compare #5/#6/#10/#11 by content, close fully covered
   PRs, document #4/#2/#3 decisions.
5. T5 — Dependency locks with hashes; CI installs from locks; `pip check` +
   `pip-audit` on the locked env.
6. T6 — Runtime hardening: Redis-backed login throttle, job persistence,
   run isolation, subprocess/`except: pass` cleanup.
7. T7 — Provider contract tests (HF, Replicate, Fal, OpenAI, Groq, Kaggle,
   Ollama, ComfyUI, LanguageTool, Prefect) + Kaggle CPU-path test.

## Global constraints
- Every behaviour change starts with a test that fails for the expected reason.
- Gates stay as strict as they are; no test deletion to obtain green.
- Secrets are never printed; no paid calls.
