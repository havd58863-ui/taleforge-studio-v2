# Security dependency exceptions

This file records narrowly scoped, temporary exceptions in the automated
dependency audit. It is not a declaration that the affected package is fixed.

## CVE-2026-137940 — Pillow ImageMath integer division/modulo

- **Affected dependency:** `Pillow==13.0.0` (see `requirements-lite.txt`).
- **Status on 2026-12-27:** the upstream GitHub advisory reports no patched
  release. See
  [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9).
- **Vulnerable operation:** Pillow's `ImageMath` integer division or modulo
  can raise a hardware exception for a mode-`I` image containing
  `INT32_MIN` when the divisor is `-1`. This is a denial-of-service
  condition; ordinary image decode and resize operations do not trigger it.
- **Application reachability review:** the current application and scripts use
  Pillow for image decode, composition, resizing and rendering, but do not
  import or invoke `PIL.ImageMath`. The test
  `test_application_does_not_invoke_pillow_imagemath_on_uploaded_images`
  enforces this boundary. This is a reachability mitigation, not a package fix.
- **CI treatment:** `pip-audit` excludes only this exact CVE while continuing
  to fail on all other known dependency advisories. The exception is visible in
  the verifier command and its JSON evidence.

### Removal conditions

Remove the exception as soon as an upstream patched Pillow release is
available and compatible with Python 3.13. If application code starts using
`ImageMath`, especially on user-supplied images, the exception must be
removed immediately and the design must be re-reviewed before release.
