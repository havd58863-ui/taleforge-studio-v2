# CI and Security Gate Repair — 2026-12-28

## Goal
Restore a truthful, repeatable release-readiness gate on top of the exact current `main` commit (`d9e70a830d22ed114380ec7c11983408520647bd`). Fix the causes of CI failure without weakening checks, editorial policy, art quality, or publication readiness.

## Non-goals
- Do not merge to `main`.
- Do not perform a real commercial book run or generate production artwork as part of CI repair.
- Do not bypass Medium/High security findings, the EPUB/PDF preflight, or publication gates.
- Do not change story prose or deterministic story-repair behavior.

## Evidence and diagnosis
The latest main CI run is `52176999606` (commit `d9e70a8`); CodeQL run `52176999653` passed. CI failed in `scripts/verify_local.py --security`:
1. A Phase 6 test still asserts that legacy standalone Ruff/Pytest commands are written directly in the workflow, although the workflow uses the unified verifier.
2. The completeness test runs after other tests create four untracked root-level files. The initial clean-workspace inventory passes (231 source files), but the later in-process inventory fails (235).
3. Mypy follows imports out of the intended orchestration-adapter boundary and reports unrelated application errors.
4. Bandit finds multiple genuine Medium/High issues: unsafe XML parsing, unpinned Hugging Face downloads, unvalidated URL openers, and weak hashes used only for deterministic cache/vector indexing.
5. pip-audit finds vulnerable pinned dependencies; Pillow 13.0.0 has one separately documented, ImageMath-specific advisory with no patched release at the time of this plan.

## Architecture and ownership
- CI orchestration: `.github/workflows/ci.yml`.
- Unified quality/security runner: `scripts/verify_local.py`.
- Repository inventory: `scripts/verify_upload.py`.
- Phase 6 contracts: `tests/test_phase6_release_readiness.py`.
- Network / XML / Hub download boundaries: `app/services/*`, `scripts/references_hf.py`, `scripts/writer_data_hf.py`.
- Editorial and publication behavior must remain unchanged; `AGENTS.md` and the TaleForge pipeline skill remain authoritative.

## Ordered tasks

### Task 1 — Repair the verification contract
- Update Phase 6 tests to assert the unified verifier entry point and preserved build/preflight assertions.
- Add an explicit tracked-source inventory mode for the Phase 6 completeness assertion; retain the normal clean-checkout inventory behavior.
- Restrict Mypy import following to the declared orchestration adapter boundary without disabling type checking for that target.
- Verify focused Phase 6 tests, inventory checks before and after test side effects, Ruff, then the full suite.

### Task 2 — Harden untrusted XML and external HTTP boundaries
- Parse uploaded DOCX and EPUB XML with `defusedxml`; convert unsafe input into the existing domain/validation errors.
- Replace unsafe `urllib.request.urlopen` uses with bounded, scheme/host-validated HTTP requests. Preserve each service's existing retry and error semantics.
- Add regressions for DTD/entity payloads, unsafe URL schemes/hosts, and request timeouts.

### Task 3 — Pin external model/data revisions
- Resolve Hugging Face dataset/model revisions to immutable commit SHAs in strict production and pass the same resolved revision to each download.
- Keep development defaults explicit; strict production must fail closed if a valid immutable revision cannot be resolved.
- Add tests for configured SHA acceptance, branch-name rejection in strict mode, API resolution, and propagation to Hub calls.

### Task 4 — Close remaining security and dependency findings
- Mark SHA-1/MD5 cache/index hashes as explicitly non-security uses or replace them without changing deterministic outputs.
- Upgrade vulnerable pinned dependencies to compatible patched versions.
- Keep a narrowly documented exception only for the outstanding Pillow ImageMath advisory, guarded by a test that application code never imports/invokes ImageMath.
- Store a full Bandit JSON report and make Medium/High findings blocking; do not suppress a rule globally.
- Add `pip check` to the unified verifier.

### Task 5 — Verification and review
- Run focused regression tests, full pytest, Ruff, compilation, inventory, dependency consistency, Bandit, and pip-audit.
- Build the CI demo pack and confirm EPUB validation, PDF preflight, and smoke test complete; demo must remain `publication_ready=false`.
- Inspect the complete branch diff and all workflow logs/artifacts.
- Open a draft PR only after the exact branch head passes checks. Do not merge without explicit user approval.

## Highest-risk regressions
- Story/manuscript contents, 24-story-page and 32-page trade contract.
- Character-reference identity and human approval; no unreviewed references may enter LoRA training.
- PDF/X output intent, CMYK/TIC, KDP gutter/margins, EPUB 3 Fixed Layout.
- Strict production writer-model lock and Kaggle GPU execution.
- `publication_ready` must remain false for demo/probe output or any missing gate.
- No secrets in logs, commits, workflow artifacts, or test output.

## Completion evidence
Each task is complete only when its focused tests and relevant full verification pass on the feature branch. CI/CodeQL status must be inspected for the exact proposed commit; unrun checks are reported as blocked, not passed.


## Code-review follow-up — immutable LoRA and current-art evidence

The first full diff review found additional cases not covered by the original repair tasks. Track these as required review fixes rather than weakening any production gate:

- Pin remote style, character, and turbo LoRA downloads to configured/resolved immutable Hugging Face commit SHAs. Preserve local LoRA paths without a Hub lookup; strict production must fail closed if a remote revision cannot be resolved.
- Re-check the reference manifest at the publication boundary: every view needs at least three distinct passing image files, and each character needs at least ten distinct passing image contents overall. A manifest's `passed` flag alone is not sufficient.
- Bind every passing visual-review record to the exact current image path and its SHA-256 digest. The publication gate must reject a report when the image path differs or when the image content changes after review.
- Preserve intentional double-page-spread reuse: the same approved spread image may represent both pages of a declared spread. Do not apply a blanket unique-image-per-page rule.
