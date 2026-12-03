# Contributing to ASAC

Thank you for helping build an open standard.

## What to contribute

- Fixes and tests for the CLI, the engine, the portal and the daemon.
- Language-spec proposals (RFCs): new resource types, composition patterns, gate-model extensions.
- Skills, providers, harness adapters, Rego policies, examples.
- Documentation fixes and translations.

## Spec changes

The language spec is pre-1.0. **v0.4 is frozen**: only corrections are accepted. New features target the v0.5 backlog (`docs/project/roadmap.md`). Open an issue titled `RFC: <topic>` describing the problem, the proposal, alternatives and the layer(s) affected.

## Before opening a pull request

From the repository root, with `uv sync` done:

```bash
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/mypy --strict src
.venv/bin/python -m pytest -q -n auto
zensical build --strict
```

Run tests with `python -m pytest`, not the `pytest` script: a virtual environment copied from another folder can point `pytest` at another copy of the code.

Tests that spend money or open sockets are skipped unless you ask:

| Test | Switch | Needs |
|---|---|---|
| `tests/test_real_claude.py`, `tests/test_delegate_real.py` | `ASAC_REAL_CLAUDE=1` | `claude` signed in; about 0.1 to 0.4 USD per run (the tool's estimate) |
| `tests/test_notify_live.py` | `ASAC_NOTIFY_LIVE=1` | local sockets only |
| Docker runner and Postgres tests | none | a running Docker daemon |

## Claiming that something works

[docs/project/status.md](docs/project/status.md) rates each component **Proven** (run against the real system), **Works** (test doubles only) or **Absent**. A change moves a component to Proven only with a test that runs against the real system; a test with a fake does not. If you add something that is not implemented yet, mark it as such.

## Style

- English, short sentences, concrete examples.
- No secrets, real URLs or customer data in examples: use `example.com` and `${vault...}` references.
- Do not claim regulatory compliance; documents may *support* auditability.

By contributing you agree your work is licensed under Apache 2.0.
