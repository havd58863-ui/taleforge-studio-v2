# TaleForge Studio — agent notes

## Permanent rules

- **No deterministic text patching.** Never add stock prose, fixed page-turn
  clauses, sensory fillers, synonym maps, or automated phrase rewrites. Every
  story or illustration-cue repair must come from the writer model. The
  regression lock is `tests/test_no_fixed_text_injection.py`.
- **Never print secrets.** Do not echo `HF_TOKEN`, `KAGGLE_KEY`,
  `KAGGLE_API_TOKEN`, `TAILSCALE_AUTH_KEY`, or any credential value. Status
  helpers may return booleans or roles only.
- **Never install or start Tailscale in this container.**
- **No local production art.** The container has no GPU; real image generation
  runs on Kaggle GPU through `scripts/kaggle_runner.py`.
- **Keep probes separate from production.** A scene probe must not claim
  `publication_ready=true`; publication requires every gate and artifact.

## Skills

- [TaleForge pipeline](.agents/skills/taleforge-pipeline/SKILL.md) — production
  stages, Kaggle Full Auto, editorial gates, and release readiness.
- [TaleForge art direction](.agents/skills/taleforge-art-direction/SKILL.md) —
  references, SDXL/IP-Adapter, scene consistency, and 300 DPI print art.
- [TaleForge literary author](.agents/skills/taleforge-literary-author/SKILL.md) —
  story-form selection, identity-preserving literary craft, narrative variety,
  mystery, memory, emotional resonance, and picture-book writing.
- Path-scoped rules live in `.agents/skills/*.paths.md` and apply only when
  editing their listed files.

## Build and test

```bash
python -m pip install -r requirements-dev.txt
python -m ruff check app scripts tests kaggle
python -m pytest -q
python scripts/verify_upload.py --path .
```

## Production entry points

- Approved manuscript:
  `assets/manuscripts/luna_and_the_lantern_forest.json`.
- References:
  `python scripts/generate_references.py --book <manuscript> --out <dir> --approve`.
- Full book:
  `python scripts/produce_full_book.py --manuscript <manuscript> --generate-references --approve-references --out <dir>`.
- Publication gate: `app/services/publication_gate_service.py`; only
  `release_report.json.publication_ready=true` means release-ready.

Detailed operational notes live in each skill's `references/guide.md`.


## Mandatory engineering workflow

- Before changing a file, read this document and the matching skill under
  `.agents/skills/`; also read any path-scoped rules that match the file.
- For a defect or unexpected result, follow
  `.agents/skills/systematic-debugging/SKILL.md`: reproduce, trace the data
  flow, compare working paths, and establish the root cause before proposing
  a fix. Never guess at a fix.
- For behavior changes, follow
  `.agents/skills/test-driven-development/SKILL.md`: add a regression test,
  observe it fail for the expected reason, implement the smallest correction,
  then run the focused and complete test suites. Configuration-only changes
  may use configuration validation and GitHub Actions instead.
- For non-trivial changes, write and maintain a task-by-task plan in
  `docs/superpowers/plans/` before implementation.
- Before claiming completion, committing, or opening a pull request, follow
  `.agents/skills/verification-before-completion/SKILL.md` and obtain fresh
  verification evidence. Use `python scripts/verify_local.py --security`
  when the development dependencies and network access are available.
- Before merging, follow
  `.agents/skills/requesting-code-review/SKILL.md`: inspect the complete
  diff, automated checks, security findings, and the review checklist. Never
  claim that a separate reviewer or agent ran unless an actual reviewer tool
  was invoked.
- Make repository changes on a dedicated feature branch and submit a pull
  request. Do not push implementation changes directly to `main`.
- Do not weaken tests, lint rules, security checks, editorial gates, or
  publication gates merely to obtain a green workflow.

## Engineering skills

- [Brainstorming and design](.agents/skills/brainstorming/SKILL.md)
- [Test-driven development](.agents/skills/test-driven-development/SKILL.md)
- [Implementation planning](.agents/skills/writing-plans/SKILL.md)
- [Code review](.agents/skills/requesting-code-review/SKILL.md)
- [Systematic debugging](.agents/skills/systematic-debugging/SKILL.md)
- [Verification before completion](.agents/skills/verification-before-completion/SKILL.md)

The project-specific TaleForge pipeline and art-direction skills remain
mandatory for their respective production areas.
