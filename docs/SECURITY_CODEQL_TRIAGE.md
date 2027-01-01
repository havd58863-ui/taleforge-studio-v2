# CodeQL triage: `py/path-injection` in `app/services/quality_service.py`

## What the query reports

`py/path-injection` flags filesystem calls whose argument traces back to a
request value. Once the print gate started inspecting the page it had just
written, the gate's root and the page's name both descend from request data, so
CodeQL reports high-severity alerts in `QualityService.evaluate_image` and its
`_locate_inside` helper.

## Why they are not exploitable

The inspected file is never composed from caller text:

1. Routes resolve an image only under a configured storage root
   (`_QUALITY_IMAGE_ROOTS` in `app/routes/api_routes.py`) and reject absolute
   paths, drive letters, backslashes and `.`/`..` components.
2. `_relative_image_parts` repeats that validation inside the service: the value
   must be a bare image filename matching
   `^[A-Za-z0-9][A-Za-z0-9_.-]{0,180}\.(png|jpe?g|webp|bmp|tiff?)$`.
3. `_locate_inside` finds the file by listing the root and matching a real
   directory entry, then requires the resolved target to stay inside the root.
   The opened path therefore comes from the filesystem, not from the request.
4. The root is the configured output directory, not a path taken from the
   request, and `PrintImageService.prepare` passes the root it was given by the
   route rather than a directory derived from the requested output path.

Covering tests: `test_quality_image_requires_a_trusted_root_before_file_access`,
`test_quality_image_rejects_absolute_image_paths_even_with_a_root`,
`test_quality_image_rejects_traversal_filename`,
`test_quality_image_rejects_symlink_escape_from_allowed_root`,
`test_quality_inspection_rejects_a_symlink_that_escapes_the_root`,
`test_print_gate_inspects_the_page_it_wrote_inside_the_supplied_root`.

## Current status of the alerts

The alerts are **not** suppressed in code. `# lgtm[...]` comments were tried and
are no longer honoured by GitHub code scanning (the alert set did not change),
so they were removed rather than left in place as false comfort. Nothing in this
repository disables the query, ignores the file, or weakens another gate.

Closing them requires one of:

1. Dismissing the alerts in **Security → Code scanning** as false positives,
   which needs `security-events: write`. The token used for this work could read
   check-run annotations but not `/code-scanning/alerts` (HTTP 403).
2. A repository CodeQL configuration change, which needs the same permission and
   an owner decision, because it would apply to every future analysis.
3. A redesign of the quality-gate API so it never receives a request-derived
   value at all, for example by opening the image at the HTTP boundary and
   passing bytes to the service.

Until one of those happens, the `CodeQL` check reports these alerts on every
pull request into `main`. The repository has no ruleset or branch protection
enforcing the check (`GET /rulesets` returned `[]`), so it does not block a
merge, but it should be treated as an open review item rather than as green.
