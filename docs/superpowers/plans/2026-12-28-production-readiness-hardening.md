# Production Readiness Hardening Implementation Plan

> **For agentic workers:** Execute this plan task-by-task with test-driven development. Every behavior change begins with a failing regression test. Keep changes on the feature branch; never modify or merge `main`.

**Goal:** Close the security and orchestration gaps that prevent TaleForge Studio from being a trustworthy single-operator production service and a verifiable Kaggle GPU publishing pipeline.

**Architecture:** Reuse the existing Flask PIN/session model, add one app-wide production request boundary, and constrain image paths to explicit storage roots. Preserve the current Kaggle architecture but make full-auto synchronous, fail-closed on final release evidence, and safe when extracting archives. Start the Studio through Gunicorn in production with a single worker.

**Tech Stack:** Python 3.13, Flask 3.1, pytest, GitHub Actions, Kaggle CLI 2.2.5, Hugging Face Hub, Bash, Gunicorn.

**Spec:** `docs/superpowers/specs/2026-12-28-production-readiness-hardening-design.md`

## Global Constraints

- Preserve the 32-page trade contract: 4 front matter + 24 story pages + 4 back matter.
- Preserve all editorial, character-reference, visual-review, art-quality, print, EPUB, and publication gates.
- A demo, probe, story-only, placeholder-art, or incomplete run must never set `publication_ready=true`.
- Production auth is governed by `APP_ENV=production|prod`, not by `STRICT_PRODUCTION`.
- Do not expose health checks or login; protect all operational API/admin routes.
- Never trust file paths or ZIP entries supplied by a request or remote artifact.
- Never print or commit secrets; use GitHub Secrets only.
- Do not install/start Tailscale in this environment.
- Do not merge the PR without explicit owner approval.

## Review Focus

- Requests that supply absolute paths, traversal, Windows separators, or symlinks to the image-quality endpoint must be rejected.
- An attacker without a Studio session must not reach API or admin operations through a different Flask blueprint.
- A Kaggle kernel that is queued, crashes, produces no report, or writes a failing report must not be reported as a successful publication.
- Malicious ZIP entries must not escape the extraction root, including absolute paths and symlink-like entries.
- Gunicorn deployment must not create multiple independent JobManager instances or silently lose sequential GPU job behavior.

---

### Task 1: Enforce production startup and app-wide operator authentication

**Files:**
- Modify: `app/config.py`
- Modify: `app/__init__.py`
- Create: `tests/test_production_security.py`
- Update: `tests/test_web_dashboard.py` only where the production-config test fixture must be adapted.

**Interfaces:**
- `create_app(config_object=None) -> Flask` remains the application factory.
- Add a production configuration validator called during app creation.
- Add a global `before_request` guard for all non-public `/api/*` and `/admin/*` routes, using the existing `session["studio_authenticated"]` contract.

- [ ] Write tests:
  - `test_production_startup_rejects_default_or_short_secret_key`
  - `test_production_startup_requires_operator_pin`
  - `test_production_api_and_admin_require_operator_session`
  - `test_production_health_and_login_remain_public`
  - `test_operator_login_unlocks_api_and_admin_routes`
- [ ] Run the focused tests on GitHub Actions and confirm they fail for the expected missing production boundary.
- [ ] Implement fail-closed validation: production secret key length >=32, not the development/example default; operator PIN length >=8.
- [ ] Protect all operational API/admin requests; retain public health, login/logout, static and public storefront routes.
- [ ] Run focused security/dashboard tests and the full CI test suite.

### Task 2: Constrain image-quality API file access

**Files:**
- Modify: `app/routes/api_routes.py`
- Create or modify: `tests/test_production_security.py`

**Interfaces:**
- The `POST /api/quality/image` contract becomes `{"root":"output|studio|private|generated|references","image":"relative/path.png"}`.
- Resolve the relative file only beneath the selected configured root; return a stable 400 error for invalid, missing, unsupported, directory, traversal, absolute, or symlink-escaping paths.

- [ ] Write tests:
  - `test_quality_image_accepts_an_image_beneath_an_allowed_root`
  - `test_quality_image_rejects_absolute_and_parent_traversal_paths`
  - `test_quality_image_rejects_symlink_escape`
  - `test_quality_image_rejects_missing_non_image_and_directory_paths`
- [ ] Run those tests and observe the expected failures.
- [ ] Add the root allowlist and resolved-path containment check before calling `QualityService.evaluate_image`.
- [ ] Run focused route/security tests, Ruff, and full CI.

### Task 3: Make Kaggle archive extraction safe and publication evidence mandatory

**Files:**
- Modify: `scripts/kaggle_runner.py`
- Modify: `kaggle/jobs/full-auto/main.py`
- Modify: `tests/test_kaggle_runner.py`

**Interfaces:**
- Add a reusable-in-file safe extraction helper to both the GitHub runner and Kaggle kernel bootstrap.
- Add `_require_publication_ready(folder: Path) -> dict` in the runner. It must inspect an authoritative `release_report.json` and require `status == "PASS"` and `publication_ready is True`.
- Only a real full-auto publication run requires `publication_ready=true`; demo, story-only, and scene-probe runs remain non-publishable and may complete with `false`.

- [ ] Write tests:
  - `test_safe_archive_extraction_rejects_parent_and_absolute_paths`
  - `test_safe_archive_extraction_keeps_all_members_under_destination`
  - `test_full_auto_requires_a_passing_release_report`
  - `test_demo_probe_and_story_only_do_not_require_publication_ready`
- [ ] Run tests and verify the expected failures.
- [ ] Implement safe extraction; reject absolute paths, `..`, and resolved targets outside the extraction root.
- [ ] Enforce final release-report requirements after output download and before a production runner returns success.
- [ ] Preserve the failed output directory and diagnostic reports when the release gate fails.
- [ ] Run focused Kaggle tests, Ruff, and full CI.

### Task 4: Make full-auto workflow synchronous, manual, and evidence-producing

**Files:**
- Modify: `.github/workflows/kaggle-full-auto.yml`
- Modify: `tests/test_phase6_release_readiness.py`

**Interfaces:**
- Full-auto remains `workflow_dispatch` only; remove the daily production schedule until a real release has passed.
- The dispatch waits for the kernel, with a 5.5-hour Kaggle wait ceiling and a six-hour GitHub job ceiling.
- Upload only a minimal redacted status summary to GitHub Actions artifacts. Keep manuscripts, prompts, reference sheets, generated images, detailed review reports and failed book outputs in a private Hugging Face diagnostics/reference dataset.
- LoRA and writer training schedules remain separate from full-auto book publication.

- [ ] Replace the existing fire-and-forget test with:
  - `test_full_auto_workflow_is_manual_and_waits_for_publication_result`
  - `test_training_workflows_remain_independent_from_book_publication`
  - `test_full_auto_uploads_failure_and_release_evidence`
- [ ] Run Phase 6 tests and observe the expected failures.
- [ ] Remove full-auto `schedule` and `--no-wait`; set bounded timeouts; upload final reports/logs with `if: always()`.
- [ ] Run Phase 6 tests, Ruff, workflow syntax validation, and full CI.

### Task 5: Use the production WSGI server in private deployment

**Files:**
- Modify: `scripts/start_tailscale_ui.sh`
- Modify: `scripts/tailscale_watchdog.sh`
- Modify: `scripts/colab_bootstrap.sh` if persistent production key generation is required by the new startup guard.
- Modify: relevant shell/bootstrap tests.

**Interfaces:**
- Production server command: `gunicorn --bind HOST:PORT --workers 1 --threads 8 --timeout 0 wsgi:app`.
- Development mode may continue to use `python run_server.py`.
- The watchdog restarts the same selected server type.
- Persist a generated `SECRET_KEY` in the private Colab persistence area if the operator has not supplied one; never print or commit it. The operator still supplies their PIN privately at runtime.

- [ ] Write tests for production/development launch selection and shell syntax.
- [ ] Observe expected failing assertions.
- [ ] Implement the production WSGI selection and consistent watchdog restart.
- [ ] Verify the Colab bootstrap preserves the key across runtime restarts without exposing it.
- [ ] Run shell syntax and CI checks.

### Task 6: Update operator documentation and perform final branch review

**Files:**
- Modify: `.env.example`
- Modify: `README.md`
- Modify: `docs/PRODUCTION_ROADMAP_STATE.md`
- Modify: `docs/superpowers/plans/2026-12-28-production-readiness-hardening.md` only to record evidence/status.

- [ ] Document required private production settings and GitHub Secrets names; distinguish Kaggle API-token write access from legacy read-only credentials.
- [ ] Document manual probe-first then full-auto sequence and the report evidence that decides success.
- [ ] Require the owner to inspect the private reference/scene-probe assets before authorizing the full-book run; machine review is not a substitute for visual approval.
- [ ] Run full pytest, Ruff, Mypy gate, Bandit Medium/High, pip-audit, CI pack build, PDF preflight, EPUB validation and smoke tests on the exact final head.
- [ ] Inspect all workflow logs and artifacts on that head, not a previous commit.
- [ ] Perform a separate read-only self-review of the complete diff if no independent reviewer tool is available; state that limitation honestly.
- [ ] Leave the PR as draft and leave `main` unchanged. Do not merge.

## Live acceptance blocked on owner secrets

Once the owner adds repository secrets, run a Kaggle GPU **scene probe first**. Only after reference generation and the three contrasting scene reviews pass should a full-auto production book run be dispatched. The final acceptance must inspect the release report, reference manifest, visual review, art manifest, proofreading/edition reports, PDF preflight, EPUBCheck output, and the actual artifacts. A green GitHub workflow alone is not publisher-quality evidence.
