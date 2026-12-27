# CI Quality Gate Repair — Execution Record

> Evidence-driven execution record. No task is called complete solely because code was changed; final CI must pass on the exact proposed commit.

**Goal:** Restore a trustworthy CI release gate and close the identity, security, and dependency gaps discovered during repository review.

**Branch:** `fix/ci-quality-gate-repair-final`  
**Base:** `c8e6e5a5b2c0cbea08e17a05c06f289db876e33c`

## Constraints

- Keep production work off `main`; the base-to-main tree comparison is empty.
- Do not suppress security checks to obtain a green run.
- Do not weaken editorial, art, prepress, or publication gates.
- Do not merge; request user approval only after a reviewed PR is ready.
- Preserve a full Bandit report and document the single pip-audit exception.

## Completed implementation

### 1. CI contracts and repository inventory

- [x] Align the release-readiness tests with the unified `scripts/verify_local.py --security` entry point.
- [x] Preserve the commercial demo build, PDF/EPUB checks, preflight assertions, and end-to-end smoke test.
- [x] Reconcile the tracked-file inventory against CI evidence: **240 source files**, with app **97**, scripts **36**, docs **17**, and root **24**.
- [x] Keep generated output folders informational rather than counting local artifacts as source files.

### 2. Type-check and dependency integrity

- [x] Diagnose the mypy import-graph issue and use `--follow-imports=silent` rather than the broad `skip` mode; this retains imported type information while keeping the contract bounded to the orchestration adapter.
- [x] Add `pip check` to the security verification path.
- [x] Update Flask, Pillow, pytest, python-dotenv, and requests within the Python 3.13 dependency set.
- [x] Run dependency consistency successfully; document the one remaining Pillow advisory exception in `docs/SECURITY_DEPENDENCY_EXCEPTIONS.md`.

### 3. Security triage and hardening

- [x] Preserve full Bandit JSON evidence and fail CI on Medium/High findings.
- [x] Fresh report observed **0 High, 0 Medium, 68 Low**; low-severity findings remain visible and are classified by pattern in `docs/SECURITY_BANDIT_TRIAGE.md`.
- [x] Pin Hugging Face model downloads to immutable commit revisions in strict production.
- [x] Parse untrusted EPUB and DOCX XML through `defusedxml.ElementTree`.
- [x] Run both Ghostscript PDF-inspection commands with `-dSAFER`, protected by a regression test.
- [x] Retain only the narrowly documented B113 exception for a request that already has an explicit 15-second timeout.

### 4. Image identity and reference approval

- [x] Forward IP-Adapter masks through Diffusers `cross_attention_kwargs`; pin Kaggle Full Auto to Diffusers 0.43.0.
- [x] Remove the TypeError fallback that silently discarded the identity reference.
- [x] Separate automated image-quality success from explicit human approval.
- [x] Record reviewer identity, timestamp, method, and a SHA-256 fingerprint of reviewed image bytes and character identity metadata.
- [x] Invalidate approval if any reviewed asset changes.
- [x] Keep unreviewed generated references out of LoRA training data; export only after human approval and explicit opt-in.
- [x] Add a dedicated approval CLI and human-review procedure.

## Final verification — pending

- [ ] Run the latest `release-readiness` workflow on the exact final branch head.
- [ ] Confirm Ruff, mypy, pytest, pip check, Bandit, and pip-audit all pass.
- [ ] Confirm the demo pack, EPUB Fixed Layout validation, PDF preflight, and smoke test pass.
- [ ] Inspect the final evidence artifacts and full base-to-head diff.
- [ ] Squash the reviewed file tree into a clean single-commit PR branch.
- [ ] Open a PR only after the exact PR head passes CI. Do not merge without explicit user approval.

**Important limitation:** The CI demo deliberately uses placeholder artwork and must report `publication_ready=false`. Real image-provider/Kaggle GPU generation and human visual approval remain required before any actual book can be publication-ready.
