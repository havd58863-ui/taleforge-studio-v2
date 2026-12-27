# Test-driven development

Use this skill for every behavior change and bug fix.

## Red → Green → Refactor

1. Identify the user-visible behavior that is wrong or missing.
2. Add the smallest regression test that expresses the required behavior.
3. Run that test and confirm it fails for the expected reason, not because of
   a broken fixture, import, or test setup.
4. Make the smallest production change that satisfies the test.
5. Run the focused test again, then the complete project suite.
6. Refactor only after the tests pass; rerun the relevant checks afterward.

## TaleForge-specific requirements

- Preserve the no-fixed-text regression lock:
  `tests/test_no_fixed_text_injection.py`.
- Test editorial, character identity, scene alignment, print geometry, DPI,
  PDF/EPUB structure, and publication readiness at the service or pipeline
  boundary they belong to.
- A demo or scene probe must never pass as a production release.
- Do not update tests merely to match an implementation that violates the
  accepted behavior.

Configuration-only changes are exempt from writing a behavior test first,
but must be checked for valid syntax, correct paths/permissions, and a fresh
GitHub Actions run.
