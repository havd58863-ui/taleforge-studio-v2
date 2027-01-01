# taleforge-studio-v2 — project memory

## Environment quirks (verified 2026-12-31)
- This sandbox exports `TALEFORGE_ACCESS_PIN`, which activates the Studio PIN gate;
  with TestingConfig that turns `GET /dashboard` into a 302. CI has no PIN → 200.
  Never hardcode route statuses that depend on ambient env; derive from `app.config`.
- `pytest.ini` already sets `addopts = -q`; passing `-q` again gives `-qq` and hides the
  "N passed" summary. Use `pytest -o addopts=""` when you need the tally.
- Ghostscript/qpdf/pdffonts/epubcheck are absent locally (no root to install):
  `tests/test_phase4_prepress.py` (3 tests) fails with
  `PrepressError: Ghostscript is required for PDF/X normalization`. CI installs them.
- `gitleaks` is not installed here; use `git grep -E '(sk-[A-Za-z0-9]{20,}|ghp_...)'`.
- Working venv: `/tmp/tf2`. Venv needs `types-PyYAML`, `types-jsonschema`, `actionlint` (`~/.local/bin`).

## Repository shape
- Flask app (`app/`, 27.8k LOC, 103 url rules, blueprints public/api/admin/studio) plus
  `scripts/` CLI pipeline; tests 127 files / 8.9k LOC; `kaggle/jobs` for GPU runs.
- Production flow: `scripts/produce_full_book.py` → write_book → proofreading → structure →
  references → art → produce_book (render/prepress/preflight) → editions → epub →
  `publication_gate_service` → `output/<run>/release_report.json` (`publication_ready`).
- `main` is stale: `d9e70a8` (2026-12-27) is 77 files behind PR #10
  (`feat/taleforge-literary-author-skill`). CI on main failed at
  "Full local quality and security verification" (run 52176999606).
- No lockfile; `requirements-lite.txt` mixes `==` pins with ranges (`pydantic>=2.10,<3`,
  `redis>=8.2,<9`, `mypy>=1.13,<2`).

## Baseline numbers (base commit fe7a02e, before hardening branch)
- mypy `--ignore-missing-imports --follow-imports=silent app` → **69 errors / 28 files**
  (unchanged after hardening: same 69/28, 84 files checked).
- bandit `-r app scripts` → 64 LOW, 0 MEDIUM/HIGH (B603 19, B404 14, B110 12, B105 9,
  B112 6, B607/B311/B101/B107 1 each).
- pip-audit → 1 advisory: pillow 13.0.0 CVE-2026-137940, no fix version; repo accepts it
  via `docs/SECURITY_DEPENDENCY_EXCEPTIONS.md` + `--ignore-vuln`.
- pytest 414 tests: 409 pass, 3 ghostscript, 2 skip; coverage 74% local / 75% CI.

## Done on branch `fix/production-hardening-2026-12-31` (PR #11)
- `app/services/storage_paths.py` (new): `normalize_allowed_roots`, `authorize_existing`,
  `authorize_output`, `authorize_directory`, `safe_child`, `storage_roots`, `PathNotAllowed`
  → 400 `path_not_allowed`. Threaded through print/prepress/render/export/print_bundle.
- `app/services/login_throttle.py`, `app/services/error_reporting.py` (new); 500s return a
  correlation id, not the exception; security headers; local-only `next` redirect.
- `ExportService._authorize_target` → repeated exports no longer rejected.
- Production start-up refuses weak `MINIO_SECRET_KEY`; `.env.example` + compose no longer
  ship `taleforge123` (`${VAR:?}`).
- CI green on run 53000306473 (all steps incl. verify_local --security, pack, preflight/EPUB,
  smoke). PR #11 is stacked on #10 and must be retargeted to main after #10 merges.

## 2026-12-31 session (TaleForge Studio v2, repo `havd58863-ui/taleforge-studio-v2`)
- Stack: PR #10 `feat/taleforge-literary-author-skill` -> `main` (base of the stack), #11 `fix/production-hardening-2026-12-31` -> #10, #12 `chore/dependency-locks` -> #10. All three green on `release-readiness` (8m54s / 6m48s / 7m50s).
- CodeQL `py/path-injection` is the only red check on #10: 6 alerts in `app/services/quality_service.py`. `# lgtm[...]` comments are NOT honoured any more (verified: alert set unchanged). Dismissal needs `security-events: write`; the token gets 403 on `/code-scanning/alerts`. `GET /rulesets` -> `[]`, so the check does not block merges. Rationale in `docs/SECURITY_CODEQL_TRIAGE.md`.
- Sandbox lacks `gs`, `bandit`, `semgrep`, `gitleaks`, `kaggle` CLI. `pip-audit` 2.10.1 is present via `/tmp/tf2/bin/pip-audit`. The 3 `tests/test_phase4_prepress.py` failures are `PrepressError: Ghostscript is required for PDF/X normalization` and pass in CI.
- Measured suites: #10 326 passed / 3 failed / 2 skipped, #11 414 passed / 3 failed / 2 skipped, #12 327 passed / 3 failed / 2 skipped.
- `QualityService.evaluate_image(image_path, allowed_root=...)` takes a **bare filename** and finds it by listing the root (`_locate_inside`); `PrintImageService.prepare` gates the page in its own directory only after that directory is inside an authorized root (`PathNotAllowed("output_outside_allowed_root")`).
- `scripts/verify_upload.py` now derives its expectation from `git ls-files` (`git_manifest`), so no constant needs bumping per branch; `local_files()` filters the index by disk presence, so a deleted-but-staged file is reported as missing. `--remote` still uses the static baseline.
- `requirements/locks/{lite,dev}.txt` are hashed pip-compile artefacts; `scripts/check_locks.py` guards drift; CI installs with `--require-hashes`. `pip-audit -r requirements/locks/lite.txt` -> only `CVE-2026-137940` (pillow 13.0.0, no fix).
- `git push --force-with-lease=<branch>:<sha>` fails with "stale info" until the remote-tracking ref is refreshed: `git fetch origin '+refs/heads/<b>:refs/remotes/origin/<b>'` first.

## CodeQL path-injection: the only shape the query accepts (probed 2026-12-31)

Built a throwaway DB (`/tmp/pi/m.py`) with four sanitizer shapes and ran
`python-security-and-quality`. Reported: `ROOT / Path(name).name`, a filtered
`joinpath(*parts)`, and `resolve()` + `startswith(root + os.sep)`. Clean: a
dict lookup over `ROOT.iterdir()`. So the fix pattern is a **listing walk** —
walk from the trusted root one component at a time and return the directory
entry. `storage_paths._walk_trusted_tree` implements it; repo-wide
`py/path-injection` went 63 -> 59. `authorize_output` cannot use it (the
destination may not exist) and needs a contract change: a server-chosen name,
or `os.open(O_CREAT|O_EXCL)` reserving the name and then listing it.

## PR stack (2026-12-31 session)

- `#11` (`fix/production-hardening-2026-12-31`) is retargeted at `main` and is
  the cumulative candidate; its history was squashed once (4 commits:
  `4a5485a` feature, `602f802` docs, `f458c9a` print roots, `ef17c0a` throttle
  + contracts, `01ccf61` listing walk). `#10` stays draft with the old
  pre-squash history — it is NOT an ancestor any more, so rebase anything based
  on it (that is what bit `chore/dependency-locks`).
- `#12` (`chore/dependency-locks`) is stacked on `#11`, 9 files, rebuilt with
  `git checkout <base> -- ...` + a fresh commit after `git fetch`; a stale
  remote-tracking ref silently built it on the pre-squash base the first time
  (`merge-base` was `426e000`, not the base head). Always `git fetch` and
  `git merge-base --is-ancestor <base> HEAD` before pushing a stack.
- The `CodeQL` PR check compares to `main`, which never contained the studio /
  export code, so every pre-existing sink in a changed file is labelled "new".
  It fails on 12 high + 5 medium; the branch lowers the repo-wide count.

## Login throttle is Redis-capable now

`app/services/login_throttle.py` = one algorithm over `MemoryStore` /
`RedisStore` / `ResilientStore` (degrades to memory, logs once).
`build_login_throttle(get_redis(), ...)` per app in `studio_routes`.
`tests/test_login_hardening.py` starts a real `redis-server` on a free port and
skips when the binary is absent; CI installs `redis-server` so they run there.
- Login throttle: one Redis namespace per process, so any test that saturates the
  window blocks later tests. `build_login_throttle(prefix=...)` +
  `STUDIO_LOGIN_THROTTLE_PREFIX`, and an autouse `tests/conftest.py` fixture give
  each test its own window. Reproduce CI locally by running a real
  `redis-server` on 6379 (the image has `/usr/bin/redis-server`).
- `requirements-dev.lock.txt` must resolve on **3.11** and 3.13. `pip download
  --python-version` ignores markers, so verify with a real 3.11 venv
  (`uv python install 3.11`) and `pip install --dry-run --require-hashes`. Pins
  that broke it: networkx 3.7, rpds-py 2026.12.2 (no cp311 wheels), plus
  pendulum/tzdata which only prefect-on-3.11 needs. Last hash line of a block
  carries no trailing backslash.
- `actionlint 1.7.7` → exit 0 on all workflows. Semgrep is advisory only (not in
  `verify_local.py`/CI); verdicts live in `docs/SECURITY_SEMGREP_TRIAGE.md`.
