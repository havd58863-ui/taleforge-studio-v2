# Code review and merge readiness

Use this skill after a meaningful implementation and before merging.

## Review the complete change

1. Read the requirements/plan and inspect the entire base-to-head diff.
2. Check for behavior regressions, unhandled inputs, data loss, unsafe file
   paths, secret exposure, dependency risks, and accidental scope expansion.
3. Confirm the tests exercise the intended behavior and do not merely mirror
   implementation details.
4. Confirm that no editorial, art, print, or publication gate was bypassed.
5. Read all automated check results and investigate every failure or warning
   that affects the change.
6. Report findings by severity with file paths and evidence. Distinguish
   blockers from non-blocking observations.

## Evidence and honesty

- Do not infer a passing test from a green lint result.
- Do not infer that CodeQL or Dependabot ran merely because configuration
  files exist; inspect their workflow or alert/PR results.
- Do not claim a separate reviewer or sub-agent was used unless an actual
  reviewer tool was dispatched and its output inspected.
- Do not merge a pull request without the user's explicit instruction.
