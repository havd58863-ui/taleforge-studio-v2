# Production Readiness Hardening — Design

**Date:** 2026-12-28  
**Target:** TaleForge Studio V2  
**Base candidate:** `bfff36ffd90bd9e21325e5734741cf342fe2f92d`

## Intent

Move the current CI-green demo candidate toward a safely operable, single-owner production service and make the final Kaggle GPU run trustworthy. The system must never report a commercial book as ready unless the complete live production report proves that every publication gate passed.

## Goals

- Protect production API and administrative routes with the same private operator session used by the Studio.
- Refuse production startup when session signing or operator access credentials are not configured safely.
- Ensure the image-quality API can only resolve images below explicitly configured TaleForge data roots; path traversal and symlink escapes are rejected.
- Make a full-auto Kaggle dispatch wait for the kernel result, collect the final evidence, and fail unless a full release report explicitly says `status=PASS` and `publication_ready=true`.
- Safely extract Kaggle code/output archives without allowing ZIP path traversal.
- Prevent unattended full-auto GPU production from consuming quota before a manual operator dispatch; retain independent training workflows.
- Run the private Studio through the production WSGI server with one process and controlled thread concurrency so in-memory job coordination is not split across worker processes.
- Keep demo, story-only, and scene-probe runs explicitly non-publishable.

## Non-goals

- No multi-tenant SaaS or public sign-up system.
- No automatic KDP or Etsy account submission.
- No bypass of editorial, art-direction, visual-review, print, EPUB, or publication gates.
- No claim that automated scores alone certify the quality level of a global publishing house. A real book and a documented human editorial/art review are required.

## Approaches considered

1. **Keep the API open and rely on Tailscale network privacy.** Rejected: the network boundary does not protect against accidental exposure, compromised tailnet devices, or direct API calls after the service is reachable.
2. **Add app-wide production session enforcement and path allowlisting.** Selected: it reuses the existing PIN/session design, preserves the public health endpoint, and does not introduce a second identity system.
3. **Move to external OAuth/multi-user authorization now.** Rejected for this release: it is a separate product scope, adds migrations and operational dependencies, and is not needed for the intended single-operator private Studio.

For Kaggle, retain the existing push/launch architecture but make full-auto synchronous and evidence-gated. A new orchestration service would add moving parts without solving the actual failure mode.

## Architecture and contracts

### Production request boundary

- Production is identified by `APP_ENV=production` (or `prod`), independent of `STRICT_PRODUCTION`.
- Production startup requires a non-default `SECRET_KEY` of at least 32 characters and a non-empty `TALEFORGE_ACCESS_PIN` of at least 8 characters.
- `/api/health`, the Studio login/logout endpoints, static assets, and the public storefront remain public.
- All other `/api/*`, `/admin/*`, and Studio endpoints require the existing `studio_authenticated` session.
- Unauthenticated APIs return JSON 401; protected browser pages redirect to the Studio login.
- The current Tailscale transport may continue to use `SESSION_COOKIE_SECURE=0`; public HTTPS deployments must explicitly set it to 1.

### Image quality API

- The request names one of a fixed set of storage roots (`output`, `studio`, `private`, `generated`, `references`) and a relative image path.
- Absolute paths, empty paths, parent traversal, backslash/drive paths, unsupported extensions, missing files, non-files, and symlink escapes are rejected before image evaluation.
- Resolved files must remain beneath the resolved configured root.

### Kaggle execution contract

- A full-auto production dispatch waits up to the documented safe runtime limit, downloads the kernel outputs, and verifies the authoritative `release_report.json`.
- A successful kernel status without a readable release report, a non-PASS report, or `publication_ready != true` is a failed production run.
- Demo, story-only, and scene-probe runs are allowed to finish with `publication_ready=false`; their run type must be explicit.
- ZIP extraction rejects absolute paths, parent traversal, and any member resolving outside the target directory.
- Full-auto publication runs are manual dispatch only until an actual production candidate has passed.
- The workflow uploads compact release, visual-review, proofreading, and job evidence even on failure, without printing credentials.

### Runtime

- In production, Tailscale launcher and watchdog use Gunicorn with one worker and eight threads. One worker preserves the current in-process sequential job manager.
- Development mode may continue using `run_server.py`.
- Tailscale remains private; Funnel is not used and Tailscale is not installed or started from this environment.

## Acceptance criteria

- Production startup refuses default/missing session secrets.
- Production API/admin routes reject unauthenticated requests while health and login remain reachable.
- A valid operator session unlocks protected routes.
- Image-path tests cover valid in-root files, outside paths, traversal, symlink escape, and missing/non-image paths.
- Kaggle runner tests cover archive traversal and fail-closed publication evidence.
- The full-auto workflow cannot return success solely because the Kaggle kernel was queued or completed; it must collect and verify final output.
- Demo/probe flows remain explicitly non-publishable.
- Full CI and CodeQL pass on the exact final branch head.
- A live Kaggle GPU run and Hugging Face write check remain a separate final acceptance step after the repository secrets are configured.

## Operational constraints

Never commit or print `KAGGLE_KEY`, `KAGGLE_API_TOKEN`, `HF_TOKEN`, `SECRET_KEY`, Tailscale auth keys, or their values. The owner adds credentials through GitHub repository Secrets. A final production run must archive its non-secret reports and preserve failed outputs for diagnosis.

## Output privacy and review policy

The GitHub repository is public. Therefore, raw book content, manuscripts, prompts, reference images, generated scenes, detailed visual-review reports and failed production packs must never be uploaded as GitHub Actions artifacts. Full diagnostics belong in a private Hugging Face dataset with write access restricted to the owner. GitHub may retain only a redacted run summary (run type, pass/fail, check names, durations and non-sensitive identifiers).

A scene probe is not a publication run. Its private reference images and three scene images must be retained for the owner to inspect. A successful machine review is not a substitute for the owner's visual approval of character identity, recurring props, style and scene composition before a complete book is generated.
