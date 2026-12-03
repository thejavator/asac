# ASAC — Agentic SDLC as Code

**Declare your software delivery. Let agents execute it.**

ASAC describes a delivery cycle as code (steps, required evidence, who approves, rules for the agent, budget) and runs it with AI agents. Each run works in its own git worktree and ends on a branch, `asac/<run>`, whose every step a person approved on a precise commit. The audit is append-only.

What works, and how we know: [docs/project/status.md](docs/project/status.md).

## Three layers

| Layer | File | Declares |
|---|---|---|
| 1 | `asac.yaml` | What: capabilities, agents, pipelines, evidence, gates |
| 2 | `asac.vars.yaml` | Values: URLs, secret references, tool choice |
| 3 | `.asac/policies/*.rego` | Rules, enforced by OPA |

## Try it

```bash
git clone https://github.com/thejavator/asac && cd asac && uv sync && source .venv/bin/activate
asac doctor                   # git, opa, node, srt, claude
mkdir demo && cd demo && git init -q
asac init --template feature
cp asac.vars.yaml.example asac.vars.yaml
git add -A && git commit -qm base
asac validate && asac apply -p feature
```

The run stops at the first step and tells you where to work. Hand it back with `asac submit <run>`, then decide the gate with `asac approve <gate>`. The [quick start](docs/getting-started/quickstart.md) goes through it; [`examples/real-tools`](examples/real-tools) has a runbook with the real Claude Code.

## Deploy

One image runs the CLI, the portal and the daemon: [docs/guides/deployment.md](docs/guides/deployment.md).

## Documentation

```bash
pip install zensical && zensical serve        # http://127.0.0.1:8000
```

## Examples

| Example | Shows |
|---|---|
| [`payments-service`](examples/payments-service) | The three layers, a quality gate, a policy tested with `opa` |
| [`spring-angular-postgres`](examples/spring-angular-postgres) | Migration step, parallel backend and frontend, API-contract check, MCP server |
| [`mobile-app`](examples/mobile-app) | Different tools per step, accessibility checks, a gate on a real device |
| [`php-ecommerce`](examples/php-ecommerce) | A payment-change pipeline, money-type checks, separation of duties |
| [`real-tools`](examples/real-tools) | A run with the real Claude Code: worktree, sandbox, hooks, a gate |

## Project

[Versioning](docs/project/versioning.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Feedback](FEEDBACK.md) · [Code of Conduct](CODE_OF_CONDUCT.md)

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
