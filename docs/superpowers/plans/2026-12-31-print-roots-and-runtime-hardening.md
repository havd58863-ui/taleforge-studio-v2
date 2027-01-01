# Print roots, runtime hardening, provider contracts

Scope: the work that turns the review findings on PR #10/#11 into a mergeable
cumulative candidate, then closes T6 and T7. Every phase lands as its own
commit set with a regression test that failed first.

## P1 — print preparation authorizes each side on its own roots (done)

Problem: `/api/print/prepare` authorized `source_image` and `output_path`
against all storage roots, then handed `PrintImageService.prepare` only
`_root_for(source, roots)`. Artwork in `REFERENCE_DIR` written to
`OUTPUT_DIR` therefore failed with `path_not_allowed`, and the service's
contract said "one root" while callers meant "this request's roots".

Change:
- `PrintImageService.prepare(..., allowed_roots=...)` — one root or a
  sequence; `authorize_existing` for the source and `authorize_output` for the
  page, each against that set.
- `PrepressService.prepare_image` / `prepare_cover_panel`, `RenderService`,
  `scripts/print_prep.py` and the route follow the rename; the route names
  exactly the source root and the page root.
- The quality gate still measures the page's bytes, so no request-derived
  path reaches `QualityService`.

Tests (`tests/test_api_path_safety.py`): cross-root success, target outside
every root, source symlink escaping, target through a symlinked directory,
service-level both-sides authorization. `tests/test_storage_paths.py` covers
the renamed keyword.

## P2 — one cumulative candidate

- #11 retargets `main` and carries #10 + #11 + P1. #10 stays a draft until its
  content is proven present in the candidate (file and commit set comparison).
- CodeQL only runs for PRs based on `main`, so the candidate must be pushed
  after retargeting; a retarget alone does not emit `synchronize`.
- #12 stays stacked on #11 and shows only lockfile changes.

## P3 — remaining `py/path-injection` results

62 results remain after P1, all pre-existing and none in the print/quality
path. Grouped by file, they fall into three shapes:

1. Services that accept a caller-supplied path and call `Path.exists`,
   `open`, `shutil.copy` or an image library on it without re-authorizing
   (`studio_service`, `export_service`, `ebook_service`, `image_engine_service`,
   `prepress_service`, `print_bundle_service`, `story_ingest_service`,
   `coloring_service`, `image_fit_service`, `kaggle_service`,
   `render_service`, `super_resolution_service`).
2. Routes that hand a `safe_child`-built name to a service that resolves it
   again (`render_cover`, `studio_routes`).
3. `storage_paths` itself, whose sanitizer the query cannot see.

Landed: `authorize_existing` and `authorize_directory` now re-derive the path
from directory listings (`_walk_trusted_tree`), so the value the caller opens is
a directory entry and not a request string. Repo-wide `py/path-injection` went
62 -> 59. A probe database confirmed the query accepts only this shape:
`Path(name).name`, a filtered `joinpath`, and a `resolve()` + `startswith`
check are all still reported, so the listing walk is the pattern to extend.

Remaining and still blocking the CodeQL PR check (14 alerts on the cumulative
head: 9 high path-injection, 5 medium exception disclosure):

- `storage_paths.py:175` (`authorize_output`) - the destination may not exist,
  so there is no listing to walk. The fix is a contract change: callers pass an
  authorized directory plus a server-generated name, or the authorizer reserves
  the name atomically (`os.open` with `O_CREAT|O_EXCL`) and returns the listing
  entry. Both need their own tests before they land.
- `export_service.py:34,60,66,71,80` and `print_bundle_service.py:26,32,48` -
  the export directory and zip path arrive from the request. Same contract
  change: resolve the directory first, then join a name the server chose.
- `api_routes.py:494,684,772,888,899` - exception text reaches the response
  body through `public_error_message`, which already returns a fixed fallback
  in production and is covered by
  `tests/test_error_disclosure.py::test_production_does_not_echo_payload_in_error`.
  The safe change is to return a correlation id and log the detail; that is a
  deliberate design decision to revisit rather than an unreviewed patch.

## P4 — T6 runtime hardening (first slice landed)

Redis-backed login throttling with a documented behaviour when Redis is
unreachable, job persistence across restarts using the storage the project
already has, per-run isolation (`run_id`) so two runs cannot share outputs,
and lifecycle handling for failure, cancellation and retention.

## P5 — T7 provider contracts (first slice landed)

Contract tests for the image, language and storage providers: auth shape,
timeouts, status handling, error bodies. A Kaggle CPU smoke path that needs no
GPU and no credit, and tests that prove a missing credential fails loudly.
Production model and library revisions stay pinned to immutable revisions.

### Landed in P4

`app/services/login_throttle.py` now runs one counter algorithm over a
pluggable store: `MemoryStore` (per worker, monotonic clock) and `RedisStore`
(shared sorted-set window with a TTL). `ResilientStore` degrades to memory and
logs once when Redis raises, so an outage narrows the limit to one worker
instead of removing it. The route builds one throttle per app through
`build_login_throttle(get_redis(), ...)`, and CI installs `redis-server` so the
shared-window tests run there instead of skipping.

Still open in P4: job cancellation and retention, and per-run output isolation.

### Landed in P5

`tests/test_provider_contracts.py` pins the provider pre-flight: an
unconfigured LLM refuses before any request, `list_models` stays empty for a
remote provider, only transient statuses are retried, Kaggle refuses to build a
config without credentials and never echoes the key, a `KGAT_` key becomes an
API token without writing a file, and an HF upload without a token reports and
stops. Still open in P5: recorded request/response shapes for the image
provider, and a Kaggle CPU smoke path.
