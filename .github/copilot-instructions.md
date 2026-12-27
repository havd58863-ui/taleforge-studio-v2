# TaleForge Studio — repository instructions

Read `AGENTS.md` before doing repository work. Then read the matching
`.agents/skills/*/SKILL.md` and any path-scoped `*.paths.md` rules for the
files being changed.

## Required engineering practice

- Diagnose before fixing: reproduce the failure, inspect the complete error,
  trace inputs across component boundaries, and establish a testable root cause.
- For behavior changes, use test-driven development: write a regression test,
  verify the expected failure, make the smallest fix, and run the full suite.
- For non-trivial work, maintain a plan under
  `docs/superpowers/plans/` with exact files, steps, and verification.
- Before completion claims or a pull request, run
  `python scripts/verify_local.py --security` when the environment supports
  the installed dependencies and network access. Read the complete result.
- Review the full diff for correctness, security, regressions, and preservation
  of publication gates. Do not claim an independent review unless one actually
  occurred.
- Work on a feature branch; never modify `main` directly.

## TaleForge invariants

- Never inject deterministic stock prose, fixed page-turn text, sensory
  fillers, synonym substitutions, or other automatic story-text rewrites.
- Never expose credentials or print secret values.
- Never install or start Tailscale in the container.
- Do not generate production illustrations locally; production art runs on
  the designated Kaggle GPU workflow.
- Keep scene probes separate from production and never let a probe claim
  publication readiness.
- Preserve all editorial, art, print, and publication gates. A demo must never
  be represented as a production-ready book.

## Project checks

Install development dependencies with `python -m pip install -r
requirements-dev.txt`. The canonical local quality/security command is
`python scripts/verify_local.py --security`. The release workflow additionally
builds a demo pack, checks the print/EPUB reports, and runs the end-to-end smoke
test.
