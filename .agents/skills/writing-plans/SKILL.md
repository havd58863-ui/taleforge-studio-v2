# Implementation planning

Use this skill before any non-trivial repository change.

## Plan location and required content

Save plans as
`docs/superpowers/plans/YYYY-MM-DD-short-description.md`. Each plan must state:

- Goal and non-goals.
- Existing architecture and the files that own the behavior.
- Exact files to create, modify, or leave untouched.
- Ordered, independently verifiable tasks.
- Commands and expected evidence for each task.
- Global constraints and the highest-risk regression cases.

## Execution rules

- Read the relevant source and existing tests before writing the plan.
- Split work by independently testable behavior, not by arbitrary file count.
- Prefer minimal diffs and established project conventions.
- Mark tasks complete only after the corresponding change and verification
  have actually occurred.
- Record blocked checks and external prerequisites explicitly; never convert
  an unrun check into a pass.

For production pipeline work, include the relevant TaleForge gates and
project-specific skill in the plan.
