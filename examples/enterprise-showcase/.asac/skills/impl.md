# Implementation with unit tests

1. Read `docs/specs/<run_id>/SPEC.md` (using the `run:` id from the task brief / `$ASAC_RUN_ID`) and `REQUEST.md`.
2. Implement the requested behavior cleanly under `app/`.
3. Add deterministic `unittest` tests under `tests/test_*.py` covering every acceptance criterion.
4. Run `python3 -m unittest discover -s tests -p "test_*.py"` and verify all tests pass.
