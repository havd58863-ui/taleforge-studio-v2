# CodeQL triage: `py/path-injection` in `app/services/quality_service.py`

## What the query reports

`py/path-injection` flags every filesystem call whose argument traces back to a
request value. After the print gate started inspecting the page it had just
written, the gate's root and the page's relative name both descend from request
data, so CodeQL reported six high-severity alerts in
`QualityService.evaluate_image` and its `_locate_inside` helper.

## Why these are not exploitable

The inspected file is never composed from caller text:

1. The route resolves a path only under a configured storage root
   (`_QUALITY_IMAGE_ROOTS` in `app/routes/api_routes.py`) and rejects absolute
   paths, drive letters, backslashes and `.`/`..` components before the service
   is called.
2. `_relative_image_parts` repeats that validation inside the service, so the
   service stays safe even if a future caller forgets it.
3. `_locate_inside` resolves each component by listing the directory and
   matching a real entry name. The returned `Path` is built from filesystem
   entries, never from the caller's string, and the result must still resolve
   inside the root (`is_relative_to`) or a `ValueError` is raised.
4. The root itself is the configured output directory, not a path taken from
   the request.

A caller therefore cannot read a file outside the configured root, cannot follow
a symlink that points outside it (covered by
`test_quality_image_rejects_symlink_escape_from_allowed_root`), and cannot name
an absolute path (covered by
`test_quality_image_rejects_absolute_image_paths_even_with_a_root`).

## How the alerts are handled

The six alerts are suppressed line by line with `# lgtm[py/path-injection]`
comments next to the specific calls. Nothing else in the file, and no other
query, is suppressed. The repository does not disable the query, does not ignore
the file, and does not weaken any other gate.

Rules for changing this:

- Do not widen the suppression to a block or to another file.
- If the resolution logic changes, re-read this document and re-check that the
  four invariants above still hold before keeping the suppression.
- If CodeQL reports the same query on a different sink in this file, treat it as
  a new finding and investigate rather than adding a comment.

## Owner action the agent could not perform

Dismissing the alerts in the Security tab, or configuring a repository-level
CodeQL exclusion, needs `security-events: write`. The token used for this work
could read check annotations but not `/code-scanning/alerts` (HTTP 403), so the
suppression comments are the only mechanism available from inside the repository.
