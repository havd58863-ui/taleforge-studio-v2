# Semgrep triage

Semgrep is an advisory scan, not a blocking gate: it needs a rule download and
the pinned toolchain does not include it, so `scripts/verify_local.py` and CI
stay offline-capable. Findings are reviewed by hand and recorded here.

Scan: `semgrep --config p/python --config p/security-audit app scripts`.
Result at commit `927a8cc`: five findings, listed below in the order the scan
reports them.

## 1-2. `dangerous-subprocess-use-tainted-env-args`

`app/services/ebook_service.py:880` and `app/services/proofreading_service.py:92`.

**Verdict: accepted risk, no code change.**

Both sites run an external validator:

- `EPUBCHECK_JAR` (an optional override) or `shutil.which("epubcheck")`, run as
  `[java, "-jar", <jar>, <epub>]`;
- `LANGTOOL_BIN` (an optional override), run as `[<binary>, "check", "--json",
  ...]`.

The "taint" is the environment variable itself, not request data. No HTTP
parameter, uploaded filename, or manuscript field reaches the argv: the only
variable element is the EPUB path, which is passed as a separate list item, and
neither call uses `shell=True`. Replacing the environment of a running
container already grants code execution, so the variable adds no capability an
attacker with that access does not already have.

Both calls are wrapped in `try/except` that degrades to "validator unavailable",
so a bad path cannot take down the request. `EPUBCHECK_JAR` and `LANGTOOL_BIN`
are documented operator settings, not user input.

Revisit if either path ever accepts a value from a request, a job payload, or an
uploaded archive.

## 3. `insecure-hash-algorithm-sha1`

`app/services/render_service.py:1272`.

**Verdict: false positive, no code change.**

The digest names a screen-preview JPEG cache file:
`sha1(f"{image_path}:{width}x{height}:{quality}", usedforsecurity=False)`. It is
not a signature, password hash, or integrity check, and the call already carries
`usedforsecurity=False`, which is the documented CPython opt-out for exactly
this case.

## 4. `dangerous-subprocess-use-tainted-env-args` (third report)

`scripts/preflight.py:313` — the third subprocess finding. `qpdf` comes from
`shutil.which("qpdf")` and is run as `[qpdf, "--check", <path>]`. `preflight.py`
is an operator CLI for a local PDF, not a web entry point, and the argument list
carries no shell.

**Verdict: accepted risk, no code change.**

## 5. `var-in-href`

`app/templates/studio_project.html:265` renders `href="{{ item.url }}"` for the
download list. `item.url` is built in `studio_service.downloads()` as
`f"/studio/download/{project_id}/{relative}"`, so the scheme is always a
relative path the server produced; a project file cannot inject `javascript:`.
Jinja autoescaping covers the quote case.

**Verdict: false positive, no code change.** Revisit only if `item.url` ever
starts carrying a value read from a manifest or a request.

## Re-running

```bash
semgrep --config p/python --config p/security-audit app scripts --error
```

Any new finding must be triaged here before release, and a finding that becomes
reachable from request data must be fixed rather than accepted.
