# CI, Security, and Publication Gate Repair — 2026-12-30

> **For agentic workers:** Execute task-by-task with test-driven development. Keep all implementation on `feat/taleforge-literary-author-skill`; do not write to `main` or merge a pull request.

**Goal:** Make the current literary-author branch pass a truthful CI and security gate, strengthen the production publication gate so incomplete or stale approvals cannot pass, and update PR #10 with fresh evidence.

**Architecture:** Keep `scripts/verify_local.py --security` as the single CI/local verification entry point. Treat the publication gate as fail-closed: its inputs must prove complete artwork, human approval tied to exact assets, current page-by-page visual review, scene alignment, proofreading, print preflight, and EPUB validity. Preserve the literary-author skill integration and the repository's no-fixed-text rule.

**Tech Stack:** Python 3.13, Flask, pytest/pytest-cov, Ruff, Mypy, Bandit, pip-audit, Pillow, defusedxml, GitHub Actions, Kaggle GPU workflow.

**Spec:** `docs/PRODUCTION_ROADMAP_STATE.md`, `docs/QUALITY.md`, `.agents/skills/taleforge-pipeline/SKILL.md`, `.agents/skills/taleforge-art-direction/SKILL.md`, and the requirements in PR #10.

## Global Constraints

- Never edit `main` directly; use this existing PR #10 feature branch.
- Do not weaken, skip, or downgrade lint, dependency, security, editorial, print, visual-review, or publication checks to obtain green CI.
- Demo and scene-probe runs must remain `publication_ready=false`.
- Production art is generated on Kaggle GPU; never substitute local placeholders.
- Keep credentials out of logs, files, commits, and reports.
- Preserve `tests/test_no_fixed_text_injection.py`.
- Never claim a Kaggle production run succeeded without a completed run and inspected release artifact with `publication_ready=true`.

## Review Focus

1. A visual-review report that omits a page, duplicates a page number, or points at an image that changed after review must fail.
2. An automated reference-quality score must not count as human approval; approval must bind to the exact reference and character assets.
3. A hostile DOCX/EPUB XML payload or unsafe external model URL must not reach untrusted parsers/downloaders.
4. A clean Ruff result must not mask a failing pytest, Mypy, Bandit, or pip-audit result.
5. A CI/demo pack must never be interpreted as a production publication.

---

### Task 1: Restore the unified verification gate

**Files:**
- Modify: `scripts/verify_local.py`
- Modify: `scripts/verify_upload.py`
- Modify: `tests/test_phase6_release_readiness.py`
- Modify: `.github/workflows/ci.yml`
- Modify: `requirements-dev.txt`

**Interfaces:**
- CI must call `python scripts/verify_local.py --security`.
- The verifier must run repository completeness, compileall, font audit, Ruff, a scoped Mypy check, full pytest, pip dependency consistency, Bandit Medium/High gate, and pip-audit. Each result is recorded in `local_verification.json`.
- The repository inventory must be deterministic in a Git checkout and must include the five Literary Author skill reference files in the deployment inventory.

- [ ] Add/update tests proving the CI workflow uses the unified verifier and inventory checks are stable in tracked-only mode.
- [ ] Run the focused release-readiness tests and confirm failures occur only for the reported stale assertions/inventory mismatch.
- [ ] Update the verifier and inventory with the smallest changes that keep all checks mandatory.
- [ ] Run the focused tests and then the complete pytest suite.

### Task 2: Repair security findings at their sources

**Files:**
- Modify: `requirements-lite.txt`, `requirements-dev.txt`, and any affected dependency lock/audit notes.
- Modify: `app/services/ebook_service.py`, `app/services/story_ingest_service.py`, and any other untrusted XML parser call sites.
- Modify: Hugging Face download call sites and their shared revision-resolution helper where the current code permits mutable or unsafe remote references.
- Modify: `tests/test_http_security.py` and targeted regression tests.

**Interfaces:**
- Untrusted XML is parsed with hardened XML APIs.
- External fetches require approved HTTPS hosts, expected ports, bounded timeouts, and redirect handling that cannot bypass validation.
- Production Hugging Face model/data downloads resolve to immutable 40-character commit SHAs.
- Bandit Medium/High findings remain blocking. Low-severity findings remain visible in a retained report.
- pip-audit may carry only a narrow, documented temporary exception if the advisory is verified to affect an unused API and a regression test locks that API out. No broad ignore list.

- [ ] Add regression tests for hostile XML, URL validation, redirect behavior, and immutable revisions.
- [ ] Run those tests and verify the expected failure before changing the implementation.
- [ ] Apply the minimal security fixes and update dependencies to patched supported versions.
- [ ] Run focused security tests, full pytest, Bandit, pip-audit, and pip check.

### Task 3: Make publication approval fail closed

**Files:**
- Modify: `app/services/publication_gate_service.py`
- Modify: `scripts/approve_reference_pack.py` and `.github/workflows/approve-reference-pack.yml` where needed.
- Modify: `scripts/produce_full_book.py` where report fields must be propagated.
- Modify: `tests/test_publication_gate.py`, `tests/test_reference_approval.py`, and `tests/test_release_report_guard.py`.

**Interfaces:**
- A non-demo release needs complete expected story-page art, front/back covers, an approved reference manifest with a human attestation bound to the exact asset fingerprint, real non-placeholder provider art, measured DPI/consistency, an existing validated style bible, a validated shot plan with no portrait risks, scene alignment, a passing visual review covering exactly pages `1..N` with current image paths and SHA-256 hashes, proofreading, passing KDP preflight, and passing EPUB validation.
- Missing, duplicate, stale, malformed, or mismatched evidence fails closed.
- Demo and probe outputs remain non-publishable.

- [ ] Add regression tests for missing/duplicate review pages, stale image hashes, changed reference assets, automated-only approval, incomplete covers, missing style/shot/scene reports, and production-proofreading bypass attempts.
- [ ] Confirm the regression tests fail against the current behavior.
- [ ] Implement the smallest fail-closed corrections and keep old-book compatibility only where it cannot weaken production.
- [ ] Run focused gate tests and full pytest.

### Task 4: Consolidate the literary-author branch and PR #10

**Files:**
- Preserve all Literary Author skill files and runtime integration.
- Modify the implementation plan and PR #10 body with accurate scope and current evidence.
- Modify `AGENTS.md` only if the final repository instructions need the unified verifier/skill registration updated.

- [ ] Inspect the complete branch diff against its base and ensure every required skill reference is present in `scripts/verify_upload.py`.
- [ ] Run the complete branch CI after all repairs.
- [ ] Record exact run IDs, commit SHA, and outcomes in PR #10.
- [ ] Request an independent review where repository tooling and permissions allow; do not self-report an independent review.

### Task 5: Production GPU validation (external prerequisite)

**Files/workflows:**
- `.github/workflows/kaggle-full-auto.yml`
- `scripts/kaggle_runner.py`
- `kaggle/jobs/full-auto/main.py`

- [ ] Verify that the required Kaggle, Hugging Face, secret-dataset, and Ollama-shelf settings are present using boolean status only; never print credential values.
- [ ] Run the real full-auto job on Kaggle GPU after the repository gates pass and required secrets/datasets are available.
- [ ] Inspect the kernel result, full artifact manifest, reference approval, page-by-page visual review, print preflight, EPUBCheck report, and `release_report.json`.
- [ ] Accept production readiness only when the release report contains `publication_ready=true` and every required gate is true. A CI demo, Kaggle scene probe, or missing artifact is not production evidence.

## Verification commands and acceptance evidence

```bash
python -m ruff check app scripts tests kaggle
python -m pytest -q
python scripts/verify_upload.py --path . --tracked-only
python scripts/verify_local.py --security
python scripts/smoke_test.py
```

The workflow must also build and validate its non-publishable demo pack, including interior PDF, wrap cover, screen PDF, EPUB 3 FXL, KDP preflight, and EPUB validation. Any failed command remains a recorded blocker. Kaggle production validation is a separate gate and is not satisfied by these CI commands.

## Current baseline evidence (before implementation)

- PR #10 head: `af0a782c27c5ace59ab3a941058a021171488213`.
- PR CI run: `52752366025`; CodeQL run: `52752365951`.
- The PR CI run had Ruff and completeness pass, but Mypy reported 72 errors, pytest reported two failures, Bandit reported 2 High and 23 Medium findings, and pip-audit reported 82 known vulnerabilities in 5 packages. The demo-pack and end-to-end steps were skipped because verification failed.
- Kaggle workflow logs on 2026-12-30 reported required credentials/datasets unset. No real production GPU result has been verified yet.
