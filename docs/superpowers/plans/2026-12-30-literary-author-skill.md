# TaleForge Literary Author Skill — implementation plan

## Goal

Add a production-facing literary craft skill to TaleForge Studio v2 that improves story originality, narrative variety, mystery, wonder, emotional resonance, nostalgia where appropriate, read-aloud quality, and visual storytelling. The skill must complement a supplied account/brand/project identity without replacing it or imposing one plot formula.

## Non-goals

- Do not replace the LLM writer, StoryBrief, picture-book craft checks, editorial review, or publication gates.
- Do not create fixed prose, stock openings/endings, page-turn clauses, sensory fillers, or automatic prose rewrites.
- Do not create a multi-tenant account/authentication system in this change. The current Studio is a single PIN-protected workspace; provide a studio-wide publisher identity JSON profile plus per-request overrides.
- Do not force every story to be mysterious, nostalgic, magical, conflict-led, or to use one structure.

## Existing architecture

- `StoryDirectorService` builds the `StoryBrief` and currently allocates the same nine named production beats.
- `StoryWriterService` calls `PictureBookCraftTool.build_craft_blueprint`, drafts with the configured LLM, and uses existing targeted repair.
- `ProductionLessonsService` stores prior quality findings and successful opening/ending/page-turn patterns.
- `EditorialReviewService` and `ManuscriptQualityService` enforce existing deterministic and model-assisted quality gates.
- `AGENTS.md` forbids deterministic story-text injection and requires a feature branch + PR.

## Selected upstream

Use the method-selection, craft-diagnosis, and revision approach from [nonomnonom/storytelling](https://github.com/nonomnonom/storytelling), an MIT-licensed Agent Skill. Adapt the principles to TaleForge's children’s picture-book production contract; do not import a universal beat sheet or copy its text wholesale. Record attribution in the skill.

## Files

### Create
- `.agents/skills/taleforge-literary-author/SKILL.md`
- `.agents/skills/taleforge-literary-author/references/identity-and-variety.md`
- `.agents/skills/taleforge-literary-author/references/narrative-forms.md`
- `.agents/skills/taleforge-literary-author/references/mystery-memory-emotion.md`
- `.agents/skills/taleforge-literary-author/references/picture-book-craft.md`
- `.agents/skills/taleforge-literary-author/references/revision-and-quality.md`
- `.agents/skills/taleforge-literary-author/THIRD_PARTY_NOTICES.md`
- `app/services/storycraft_skill_service.py`
- `assets/creative_identity.json`
- `tests/test_storycraft_skill.py`

### Modify
- `AGENTS.md` — register the skill.
- `app/services/story_director_service.py` — add backward-compatible narrative-form and creative-identity fields to StoryBrief.
- `app/services/picture_book_craft_tool.py` — add the selected skill guidance to the real writer blueprint.
- `app/services/production_lessons_service.py` — track recent narrative forms as production history.
- `tests/test_phase2_writer_craft.py`, `tests/test_diversity_quality.py`, `tests/test_self_improvement_loop.py` — add focused regression coverage only where needed.

## Ordered tasks and evidence

1. Add the implementation plan and create a dedicated feature branch from the current `main` head.
2. Create the skill and its focused reference library. Validate all local links and ensure its instructions explicitly prohibit a universal story formula or fixed prose.
3. Add the runtime skill service: resolve a supported narrative form, respect explicitly selected forms, avoid recent forms only where a credible alternative fits, normalize optional creative identity, and load only the relevant craft references.
4. Integrate the skill context into StoryBrief and the LLM craft blueprint. Keep the existing nine beat IDs as production page-allocation slots, but clarify that their narrative function can be reinterpreted for the chosen form; do not invent a forced refusal, crisis, antagonist, or moral.
5. Persist each approved book's selected form in production lessons and pass recent-form context to the next writer.
6. Add tests for identity precedence, explicit-form preservation, form variety, nostalgia/mystery guidance, skill reference loading, and compatibility with the legacy brief.
7. Run the focused tests, full pytest suite, Ruff, repository completeness check, and GitHub Actions CI. Inspect the complete diff and open a PR only with fresh evidence.

## Risk controls

- Preserve all existing page-count, age-band, word-budget, language, refrain, image, editorial, and publication contracts.
- The committed studio-wide identity profile is intentionally blank until the publisher supplies their actual voice and values. Per-request identity takes precedence; do not represent the single PIN-protected workspace as a multi-account profile system.
- Treat nostalgia and mystery as available emotional/narrative modes, not mandatory ingredients.
- Do not use a simple keyword score to override a human/user-selected form.
- If a quality check cannot be run in this environment, state that explicitly and do not mark it passed.
