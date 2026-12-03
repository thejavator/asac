# ASAC — Agentic SDLC as Code

**Declare your software delivery. Let agents execute it.**

ASAC describes a delivery cycle as code (steps, required evidence, who approves, rules for the agent, budget) and runs it with AI agents. Each run works in its own git worktree and ends on a branch whose every step a person approved on a precise commit.

| Domain | Declarative tool | What you declare |
|---|---|---|
| Infrastructure | Terraform | Resources |
| Containers | Kubernetes | Desired state |
| Software delivery | **ASAC** | Capabilities, agents, pipelines, gates, evidence |

What works today, and how we know: [Status](project/status.md).

## The problem

Teams adopt AI coding tools one by one, with no shared conventions and no way to check what agents did.

| Without ASAC | With ASAC |
|---|---|
| Each developer has their own AI workflow | `asac.yaml` is the team's single description of the cycle |
| Nobody knows an agent touched the code | Every step produces **evidence** |
| "The agent wrote it" is not an audit answer | The audit records who approved which commit, and when |
| The agent can edit the checks that judge it | The rules are read from the main checkout; a change is blocked and audited |
| Switching tools breaks everything | Change `var.dev_harness`; the pipeline is unchanged |
| "QA agent ≠ dev agent" is a convention | It is a policy, enforced by OPA |

## A minimal taste

```yaml
capabilities:
  implementation:
    evidence: [tests_green]
agents:
  dev:
    skill: java-impl
    provider: llm
    harness: var.dev_harness   # resolved in layer 2
pipelines:
  feature:
    steps:
      development:
        capability: implementation
        agent: dev
        mode: delegate
        execution: { runner: docker }
        gate: { type: human, role: product_owner }
```

## Design principles

1. **Separate what from how.** A *capability* says what must be achieved; a *skill* says how.
2. **Three layers, three audiences.** Manifest, runtime values, policies.
3. **Nothing without evidence.** A step starts only when the evidence it requires exists.
4. **Plan before apply.** Preview what agents will do before they do it.
5. **Assist before delegate.** Prove you can assist before you delegate.

## Where to go next

- New here: [Concepts](concepts/index.md), then the [Quick start](getting-started/quickstart.md).
- Evaluating: [Agent governance](concepts/governance.md), [Maturity levels](guides/maturity.md), [Status](project/status.md).
- Running it for a team: [Deployment](guides/deployment.md).
