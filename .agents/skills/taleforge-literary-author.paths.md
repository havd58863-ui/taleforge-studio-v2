---
paths:
  - app/services/storycraft_skill_service.py
  - app/services/story_director_service.py
  - app/services/picture_book_craft_tool.py
  - app/services/production_lessons_service.py
  - app/services/idea_service.py
  - tests/test_storycraft_skill.py
  - tests/test_phase2_writer_craft.py
  - tests/test_diversity_quality.py
  - tests/test_self_improvement_loop.py
  - assets/creative_identity.json
---

# Literary author skill path rules

- Preserve the supplied creative/account identity as voice, values, audience,
  and boundaries; do not transform it into a mandatory plot, genre, lesson,
  character type, recurring prop, opening, or ending.
- A user-selected narrative form is authoritative. Recent form history is a
  soft anti-repetition signal, not a ban.
- Keep TaleForge's stable beat IDs for page planning, but adapt their meaning
  to the selected story form. Do not force refusal, antagonist, danger, crisis,
  moral, twist, or transformation where the concept does not need one.
- Preserve age, language, word-count, refrain, character, art-direction,
  editorial, and publication contracts.
- Never add deterministic prose, stock hooks, sensory fillers, or automated
  text repairs. All story prose and scene-cue repairs come from the writer
  model and must pass the existing gates.
- Keep the skill self-contained, link every reference from SKILL.md, and keep
  its runtime loader resilient when an optional reference cannot be read.
- Use the existing StoryBrief and writer pipeline; do not create a parallel
  writer or bypass editorial gates.
