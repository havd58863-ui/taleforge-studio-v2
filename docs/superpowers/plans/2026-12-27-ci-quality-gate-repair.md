# CI Quality Gate Repair Implementation Plan

> **For agentic workers:** Execute this plan task-by-task with the repository's mandatory engineering workflow. Checkboxes are updated only after fresh evidence.

**Goal:** Restore an accurate, trustworthy CI release gate without weakening tests, lint, security audits, or publication controls.

**Architecture:** Keep `scripts/verify_local.py` as the single CI entry point. Repair stale contracts and inventory expectations first, then address type-check scope, dependency vulnerabilities, and Bandit findings as separately reviewable changes. Preserve the downstream demo-pack, EPUB, preflight, and smoke-test stages as mandatory release evidence.

**Tech Stack:** Python 3.13, pytest, Ruff, mypy, Bandit, pip-audit, GitHub Actions.

**Spec:** `AGENTS.md`, `.agents/skills/systematic-debugging/SKILL.md`, `.agents/skills/test-driven-development/SKILL.md`, `.agents/skills/verification-before-completion/SKILL.md`.

## Global Constraints

- Do not modify `main`; all work stays on `fix/ci-quality-gate-repair`.
- Do not suppress or disable security checks merely to obtain a green workflow.
- Do not change publication, editorial, art, or release gates.
- Never print credential values.
- Do not merge; request the user's approval only after the PR is ready.

## Review Focus

- The unified CI workflow must remain the canonical full-check entry point.
- Inventory totals must reflect tracked files, not accidental local outputs.
- mypy must check a meaningful, bounded contract rather than silently skipping application errors.
- Dependency upgrades must respect Python 3.13 and the production rendering stack.
- Bandit findings must be individually assessed; real unsafe download or URL handling must be fixed, false positives documented narrowly.
- Security fixes must not break Kaggle Full Auto, EPUB/PDF generation, or the no-fixed-text regression lock.

---

### Task 1: Restore CI test and inventory contracts

**Files:**
- Modify: `tests/test_phase6_release_readiness.py`
- Modify: `scripts/verify_upload.py`

**Interfaces:**
- CI invokes `python scripts/verify_local.py --security`.
- The inventory checker uses exact per-directory expectations and a core-file total.

- [ ] Update the workflow contract test to assert the unified verifier and preserve assertions for demo build, print tools, quality gate, and publication-ready guard.
- [ ] Update the root inventory and core total only to values independently confirmed by the latest CI log: root 27; core 235.
- [ ] Run the focused tests and the complete pytest suite in CI; record all remaining failures without masking them.

### Task 2: Repair mypy's orchestration check

**Files:**
- Modify: `scripts/verify_local.py` only if required by the diagnosed configuration.
- Add/modify: a dedicated mypy config and focused type-contract tests only if needed.
- Inspect: `app/services/prefect_orchestration_service.py` and imported modules.

**Interfaces:**
- Existing CI command is `mypy --ignore-missing-imports app/services/prefect_orchestration_service.py`.

- [ ] Trace why a nominally single-file check traverses 27 application modules.
- [ ] Identify a real adapter boundary and establish a narrow, useful type-check contract.
- [ ] Add a test/config assertion before changing the check.
- [ ] Run mypy and prove the command checks the intended boundary; do not use broad `follow_imports=skip` without evidence.

### Task 3: Resolve dependency vulnerabilities

**Files:**
- Modify: `requirements-lite.txt`, `requirements-dev.txt`, and constraints only when dependency resolution requires them.
- Add/modify: dependency compatibility tests if needed.

- [ ] Reconcile pip-audit advisories with current package metadata and Python 3.13 compatibility.
- [ ] Upgrade Flask, Pillow, pytest, python-dotenv, and requests to supported patched versions, subject to the application's actual APIs and transitive constraints.
- [ ] Resolve the requests/urllib3/charset-normalizer/chardet compatibility warning.
- [ ] Run pip check, pip-audit, pytest, and the PDF/EPUB rendering tests.

### Task 4: Triage and fix Bandit findings

**Files:**
- Modify only the exact source files implicated by confirmed findings.
- Add narrow documented Bandit configuration only for reviewed false positives.

- [ ] Export and classify all 2 High and 23 Medium findings by rule, path, and data flow.
- [ ] Fix confirmed unsafe URL, subprocess, and unpinned remote artifact download paths.
- [ ] Do not blanket-ignore rules or entire directories.
- [ ] Run Bandit and inspect the complete residual report.

### Task 5: Full release verification and review

**Files:**
- No production gate changes.

- [ ] Run `python scripts/verify_local.py --security`.
- [ ] Run the complete CI demo pack, EPUB validation, preflight assertions, and end-to-end smoke test.
- [ ] Inspect all artifacts and the full base-to-head diff.
- [ ] Request independent code review if an available reviewer tool exists; otherwise explicitly report that no separate reviewer was invoked.
- [ ] Open a PR only after all required checks pass. Do not merge without explicit user approval.
