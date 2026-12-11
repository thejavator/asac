---
description: ASAC pre-push CI parity checks (ruff, mypy, full pytest -n auto).
---

# ASAC Pre-Push Checks

Before pushing any branch of `asac` to `origin`, run the full local CI verification suite from the repository root and confirm 0 failures:

1. `.venv/bin/ruff check .`
2. `.venv/bin/ruff format --check .`
3. `.venv/bin/mypy --strict src`
4. `GIT_CONFIG_GLOBAL=/dev/null .venv/bin/python -m pytest -n auto --ignore=tests/test_wheel_install.py -p no:cacheprovider` (or `uv run pytest -n auto`)

Do not push if any check or test fails. When `web/` is modified, also run `npm test`, `npx tsc --noEmit`, and `npm run build` in `web/` before pushing.
