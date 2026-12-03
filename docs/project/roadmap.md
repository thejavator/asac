# Roadmap and v0.5 backlog

## Specification

| Version | Status | Content |
|---|---|---|
| 0.2 | done | Three layers, capability/skill, `evidenceType`, `mode` |
| 0.3 | done | Harness as runtime, adapters, execution model |
| **0.4** | **frozen** | Agent governance: `knowledge`, `instruction`, `budget`, `hook`, `autonomy`, `escalation`, `specLevel` |
| 0.5 | planned | See backlog below |

## Reference implementation (no dates promised)

What exists, and how far it is proven: [Status](status.md). What is left, in the order we expect to do it:

1. **Start a run from a ticket**, open the merge request at the end of a run, and trigger the existing deployment: see the next section.
2. **Central verification of runs**: replay the checks on the pushed commit with the protected rules, so that a proof is no longer only declared.
3. **Authenticated identity** for approvals made on the command line.
4. **Registry** of skills, hooks and providers, with signatures.
5. A second headless harness proven with the real tool; parallel steps proven in a real run.
6. DORA and cost indicators across projects.

## Next: where the request comes from

Today the request an agent works on is a file in the repository (`REQUEST.md` in the example),
read by the spec skill. A run started from the portal or the CLI cannot say what to build. The
main flow should instead start from the tool the product owner already uses. In order:

| # | Item | What exists | What is missing |
|---|---|---|---|
| 1 | **Run from a ticket** (main flow). The product owner creates a ticket in Jira, Monday or another tracker; the ticket starts the run, and its text is the request. | Webhooks for Jira, GitHub and GitLab start a run with a stable id (`run_<pipeline>_<key>`), HMAC check, label and type filters. Tracker adapters read an issue (Jira, GitHub, GitLab). | The ticket's title and description never reach the agent: the webhook keeps only the key. Monday (and other trackers) have no adapter. Status is not written back to the ticket. The daemon returns HTTP 500 when the project is not a git repository. |
| 2 | **Request typed at launch.** A field in the portal's launch form (and `asac apply --request`), for runs that do not start from a ticket. | The portal can start a run (`POST /runs`, pipeline only). | A request field; writing it into the run's worktree where the spec skill reads it; the audit records who wrote it and its digest. |
| 3 | **Conversation with the agent.** A chat in the run page to clarify the request before or during a step. | Rejection with a reason relaunches the agent with that reason (under autorun), which is a one-shot form of it. | A thread per run and step; each message appended to the agent's feedback and to the audit; a design for when a message relaunches the agent and when it waits for a gate. |

Rule for all three: the request is an input of the run, like the commit it starts from. It is
recorded once, with its source (ticket key, portal user, chat author) and a digest, so a gate
approves work against a request that cannot change behind it.

## v0.5 backlog

| Item | Reason deferred | Destination |
|---|---|---|
| Multi-agent orchestration (agents that call or hand off to other agents, a planner that delegates; frameworks such as LangGraph, CrewAI, AutoGen) | ASAC orchestrates the steps of the cycle and their guarantees; each agent organises its own work (Claude Code and Codex do it internally). A framework would move the process into Python code and bypass the harnesses. Revisit only if a need appears that steps and gates cannot express | Engine, if needed |
| Durable workflow engine (Temporal, Prefect, Hatchet) | Only if runs must survive worker crashes over long timers, many hosts or many concurrent runs; SQLite state, resume and `SKIP LOCKED` cover the small case | Engine |
| `routing` (multi-model) | Routing by capability, sensitivity and cost with fallback; design undecided | Layer 2 |
| `critic` pattern | "QA ≠ dev" exists as policy; the declared pattern does not. The most aligned with ASAC's promise: a second agent, ideally from another provider, that cannot approve its own work | Step |
| `integration_green`, `e2e_green` | Extensions of `tests_green`; just evidence types | Spec or module |
| `canary_healthy`, `post_deploy_verified` | Needs a progressive-delivery model | Release step |
| `monitor.signal` event | Remediation from production; Monitor → Plan loop | Spec |
| `knowledge` index provider | Semantic/hybrid RAG, graph; only OKF and MCP in v0.4 | Provider |
| `scope.paths` | Feasible in Rego and sandbox today; declarative comfort | Step |
| `arch_conform` | Module-provided evidence (ArchUnit, dependency-cruiser) | Golden Path module |
| Golden Paths | Assembly of existing primitives | Template catalogue |
