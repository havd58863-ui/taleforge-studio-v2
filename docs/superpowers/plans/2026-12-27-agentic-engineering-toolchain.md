# Persistent Agentic Engineering Toolchain — Implementation Plan

> **For agentic workers:** Read the repository's `AGENTS.md` and the relevant
> skills before each task. Use the project workflow and verify each checkbox
> from fresh GitHub evidence.

**Goal:** Make professional engineering guidance and quality/security checks
persistent in the TaleForge repository, so future changes follow a repeatable,
evidence-based workflow.

**Architecture:** Reuse the existing Python verification stack and the existing
`scripts/verify_local.py` entry point. Add repository-level Copilot guidance,
missing project-adapted engineering skills, CodeQL analysis for Python and
GitHub Actions, and Dependabot update configuration. Keep TaleForge production
code and all publication behavior unchanged.

**Tech Stack:** Python 3.13; pytest; Hypothesis; pytest-cov; Ruff; mypy; Bandit;
pip-audit; fontTools; GitHub Actions; CodeQL v4; Dependabot.

**Spec:** User request to use specialist tools throughout work on
`havd58863-ui/taleforge-studio-v2` and keep the process/tools available in the
repository.

## Global Constraints

- Do not modify TaleForge production logic, story-generation behavior, or
  output content in this toolchain change.
- Preserve all existing editorial, art, print, and publication gates.
- Never print, commit, or expose secret values.
- Never install or start Tailscale in the container.
- Never generate production art locally.
- Do all repository changes on
  `chore/agentic-engineering-toolchain`; do not push directly to `main`.
- Do not add duplicate Python quality tools already present in
  `requirements-dev.txt`.
- Distinguish checks that ran from checks that are merely configured.

## Review Focus

- The exact file manifest in `scripts/verify_upload.py` must match the added
  documentation and GitHub configuration files.
- GitHub workflow permissions must be minimal; CodeQL needs read access to
  source and write access to security events only.
- The unified verification command must include app, scripts, tests, Kaggle
  code, type analysis, tests, coverage, and security checks.
- Dev Container settings must use the Ruff extension already installed through
  the project's development dependencies.
- Kaggle workflows and their secret requirements must remain unchanged.

---

### Task 1: Persist agent operating rules

**Files:**
- Modify: `AGENTS.md`
- Create: `.github/copilot-instructions.md`
- Create: `.agents/skills/brainstorming/SKILL.md`
- Create: `.agents/skills/test-driven-development/SKILL.md`
- Create: `.agents/skills/writing-plans/SKILL.md`
- Create: `.agents/skills/requesting-code-review/SKILL.md`

- [ ] Add mandatory read/diagnose/test/plan/verify/review workflow.
- [ ] Add project-specific guidance for future coding agents.
- [ ] Keep existing pipeline and art-direction skills intact.

### Task 2: Enable maintained static analysis and dependency updates

**Files:**
- Create: `.github/workflows/codeql.yml`
- Create: `.github/dependabot.yml`

- [ ] Configure CodeQL for Python and GitHub Actions with least-privilege
  permissions.
- [ ] Configure weekly updates for pip, GitHub Actions, and Docker dependencies.

### Task 3: Use one canonical quality/security gate

**Files:**
- Modify: `.github/workflows/ci.yml`
- Modify: `.devcontainer/devcontainer.json`

- [ ] Replace overlapping CI lint/test steps with
  `python scripts/verify_local.py --security`.
- [ ] Preserve demo-pack, preflight, EPUB, and smoke verification.
- [ ] Upload the local verification report as a CI artifact.
- [ ] Replace obsolete formatter/linter settings with the Ruff extension.

### Task 4: Keep the repository inventory correct

**Files:**
- Modify: `scripts/verify_upload.py`

- [ ] Update exact directory totals for the planned additions.
- [ ] Add every new persistent instruction/configuration file to the critical
  file manifest.
- [ ] Keep secret and private-output detection unchanged.

### Task 5: Verify the branch and report the evidence

- [ ] Inspect the full branch diff and check repository paths.
- [ ] Open a draft pull request to trigger pull-request verification.
- [ ] Inspect CI and CodeQL job conclusions and relevant logs.
- [ ] Report any missing external prerequisites or unresolved findings.
- [ ] Do not merge without explicit user approval.
