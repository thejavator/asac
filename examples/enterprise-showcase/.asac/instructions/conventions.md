# Project conventions

- Keep Python modules typed (`from __future__ import annotations`) and free of external dependencies.
- Write `unittest` unit tests under `tests/test_*.py` covering every acceptance criterion in `docs/specs/<run_id>/SPEC.md`.
- Never commit secrets or credentials.
