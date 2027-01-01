# Dependency vulnerability exceptions

## Pillow — CVE-2026-137940 (temporary, narrowly scoped)

As of 2026-12-28, Pillow 13.0.0 is pinned to include the available security
fixes. The remaining advisory affects a narrow `PIL.ImageMath` integer
division/modulo operation on mode-I images for an integer overflow edge case.
The supported TaleForge image pipeline uses normal image decoding, resizing,
compositing, color conversion, and export; it does not import or call
`PIL.ImageMath`.

The CI dependency audit therefore excludes only `CVE-2026-137940`, not the
Pillow package or any other advisory. A regression test scans application and
script source for ImageMath imports/calls. This exception must be removed as
soon as a patched Pillow release is available, and it must be reconsidered
immediately if ImageMath use is proposed.

Sources:
- GitHub Security Advisory GHSA-rr9w-vmjp-9cg9:
  https://github.com/advisories/GHSA-rr9w-vmjp-9cg9
- Pillow release history:
  https://pypi.org/project/pillow/#history

This is an accepted, temporary dependency risk; it is not a claim that the
installed Pillow version is free of all known vulnerabilities. The exact
exception and the full pip-audit output are retained in CI verification
evidence.
