# Brainstorming and design

Use this skill before adding a feature, changing product behavior, or making
an architectural decision.

## Required sequence

1. Read `AGENTS.md`, the relevant project skill, path-scoped rules, and the
   code that owns the requested behavior.
2. Describe the current behavior and the user outcome in concrete terms.
3. Identify real alternatives and their trade-offs. Recommend the smallest
   approach that preserves the existing architecture and production gates.
4. Record non-trivial design decisions in the implementation plan before
   changing code. Ask only for a decision that cannot be inferred from the
   repository or the user's stated requirements.
5. Keep unrelated cleanup out of the change.

## TaleForge constraints

- Preserve the Market → Brief → Writer → Editorial → Art → Prepress → Release
  stage order and existing service boundaries.
- Never invent or inject fixed story prose to repair model output.
- Never weaken a quality/publication gate to make a sample pass.
- Separate diagnostics and probes from production artifacts.

A design is not implementation evidence. Do not report a feature as delivered
until its tests and verification checks have run.
