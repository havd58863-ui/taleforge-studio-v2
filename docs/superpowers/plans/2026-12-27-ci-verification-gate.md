# CI Verification Gate Repair Plan

> **For agentic workers:** execute this plan task-by-task with test-driven development. Keep all changes on `fix/ci-verification-gate`; do not merge to `main`.

**Goal:** Restore a trustworthy CI gate that tests the current verification contract, ignores untracked runtime artifacts in Git checkouts, and addresses proven type, security, and dependency failures.

**Architecture:** Keep `scripts/verify_local.py --security` as the single canonical CI quality/security entry point. Fix stale tests and Git inventory semantics first; then repair the checks and vulnerable pins without removing the security gates or changing publication behavior.

**Tech Stack:** Python 3.13, pytest, mypy, Ruff, Bandit, pip-audit, GitHub Actions.

**Spec:** Current merged repository state at `c8e6e5a5b2c0cbea08e17a05c06f289db876e33c`; failing CI run `52133924257`; repository contract in `AGENTS.md`.

## Global Constraints

- Preserve the current strict completeness counts for tracked files and all publication gates.
- Do not alter story generation, production art, or publication-ready behavior in this CI repair.
- Do not skip Bandit, pip-audit, pytest, Ruff, or mypy merely to turn the workflow green.
- Resolve security findings by fixing root causes or using narrowly justified suppressions only for demonstrated false positives.
- Keep dependency changes compatible with Python 3.13 and the production entry points.
- No secrets in logs or commits; no edits to `main`.

## Review Focus

- Untracked files created by tests must not affect the tracked repository inventory.
- Type checking must state its true scope rather than silently analysing dozens of imported files.
- User-uploaded DOCX XML must be parsed with hardened XML handling.
- Hashes used only for cache identifiers or feature hashing must not be misrepresented as security hashes or change vector semantics.
- Hugging Face model/data downloads must resolve to immutable revisions where practical.

---

### Task 1: Restore CI test contract and inventory determinism

**Files:** `tests/test_phase6_release_readiness.py`, `scripts/verify_upload.py`, this plan, and the inventory manifest.

- [ ] Update the workflow contract test to assert the unified verification entry point and that its implementation includes the real checks.
- [ ] Add a failing regression test proving that untracked files in a Git checkout do not enter the strict inventory.
- [ ] Change Git-checkout inventory to enumerate indexed/tracked paths only; retain filesystem fallback outside Git.
- [ ] Add this plan to the critical manifest and adjust only the documented `docs` and core totals for this new file.
- [ ] Run focused tests and full pytest through Actions.

### Task 2: Correct the mypy scope and repair security findings

**Files:** `scripts/verify_local.py`, flagged application/services and HF helper files, relevant tests and dependencies.

- [ ] Reproduce the 72-error import-graph expansion and isolate the explicitly named orchestration adapter check.
- [ ] Write regression tests for any behavior-changing security fix before implementation.
- [ ] Harden XML parsing for uploaded DOCX content.
- [ ] Correct or narrowly explain the two non-cryptographic hash findings without changing vector bucket semantics.
- [ ] Pin Hugging Face downloads to immutable revisions, add request timeouts, and validate allowed URL schemes at the affected boundaries.
- [ ] Triage remaining Bandit findings individually; do not disable rules globally.
- [ ] Verify Bandit and mypy from fresh Actions output.

### Task 3: Upgrade vulnerable direct dependencies and complete CI

**Files:** `requirements-lite.txt`, `requirements-dev.txt`, compatibility tests if required.

- [ ] Upgrade the five direct packages flagged by pip-audit to versions that include the reported fixes.
- [ ] Resolve any resulting dependency conflicts instead of forcing incompatible pins.
- [ ] Verify pip-audit and the complete pytest suite.
- [ ] Confirm CI reaches and passes demo-pack generation, preflight, EPUB validation, and smoke test.
- [ ] Self-review the complete branch diff and open a PR; the repository owner performs the merge.


## Security decisions recorded during execution

- [x] The two B324 findings were resolved without changing cache or vector hashes by marking those digest calls as non-security uses.
- [x] Untrusted DOCX and EPUB XML now use defusedxml, with a malicious-DOCX regression test.
- [x] Hugging Face downloads now resolve repository revisions to immutable commit SHAs.
- [x] Network URL open sites now validate permitted origins/schemes, and explicitly bounded HTTP requests carry a documented Bandit exception.
- [x] Bandit retains the full machine-readable report; Medium/High findings block CI, while Low findings are recorded as non-blocking review items.
- [x] pip-audit has one temporary, explicitly documented exception for Pillow CVE-2026-137940 only. It applies to explicit ImageMath division/modulo on crafted mode-I TIFFs; TaleForge does not use PIL.ImageMath. Remove this exception when upstream Pillow 13.1.0 is available.
