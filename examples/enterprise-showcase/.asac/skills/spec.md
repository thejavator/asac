# Specification engineering

1. Read the **Request** in your task brief (and `REQUEST.md` at the repo root) carefully.
2. Create the per-run spec file `docs/specs/<run_id>/SPEC.md` (using the `run:` id from the task brief / `$ASAC_RUN_ID`) with:
   - `# <Title>`
   - `## Acceptance criteria` (bullet list of testable behaviors)
   - `## Flagged concerns` (edge cases or risks, if any)
3. Always write the spec for THIS run in `docs/specs/<run_id>/SPEC.md` (do not reuse an earlier run's spec).
4. Do NOT modify files under `app/` or `tests/` (`scope.denyWritePaths` enforces this).
