# Roadmap and v0.5 backlog

## Specification

| Version | Status | Content |
|---|---|---|
| 0.2 | done | Three layers, capability/skill, `evidenceType`, `mode` |
| 0.3 | done | Harness as runtime, adapters, execution model |
| **0.4** | **frozen** | Agent governance: `knowledge`, `instruction`, `budget`, `hook`, `autonomy`, `escalation`, `specLevel` |
| 0.5 | planned | See backlog below |

## Direction

ASAC works in two modes that share one engine, one language (`asac.yaml`) and one set of rules.

| Mode | Who starts a run | Where the agent works | State |
|---|---|---|---|
| **Developer's machine** | The developer, from the command line, in an existing or a new project | Their own machine: by hand with the agent's help (`assist`), or fully delegated to the agent. A local worktree, local Docker, local Kubernetes or the `srt` sandbox | SQLite |
| **Enterprise platform** | A ticket in Jira or another tracker after the repository is pushed, or a person in the portal (including a new project started from the web) | A runner the organisation manages: Docker, then Kubernetes | PostgreSQL |

The platform comes two ways: **self-hosted** (open source, run by the organisation), which is the
one being built, and a **cloud service hosted by us**, which is planned and still under study (see
*Planned, under study* below). A project in the portal starts from a template, as an empty
initialised project, or from a git repository that already exists.

The portal never reaches a developer's machine. A developer's machine sends what it did, outbound
only; the platform starts hosted work from the forge and the tracker.

The flow stops at **the merge request merged into git**, with human gates on the way. Over time the
gates move from a person to a policy that replays the evidence, for low-risk changes; the
organisation's floor, the budget and the separation of duties do not move.

## Reference implementation (no dates promised)

What exists, and how far it is proven: [Status](status.md). What is left, in the order we expect to do it:

1. **From a ticket to a merged merge request** on a hosted runner: the ticket's text reaches the agent, the merge request is opened at the end of the run, the ticket gets its status back. See the next section.
2. **Governance of the merge**: an approval bound to the exact object decided, an organisation floor that projects can only tighten, and no approval by a service account.
3. **Central verification of runs** and **authenticated identity**, so that a proof is no longer only declared.
4. **Workflow expressiveness**: checkpoints and resume, loops and conditions, parallel steps in separate worktrees, model routing.
5. **A project started from the portal** (from a template, empty, or from an existing repository); Kubernetes as a hosted runner in production.
6. **Gates decided by policy** for low-risk changes, with a person only on escalation.
7. **Registry** of skills, hooks and providers, with signatures; a second headless harness proven with the real tool.
8. DORA and cost indicators across projects.

## Planned, under study: a cloud service hosted by us

This is planned, not started, and not in the ordered list above. It is kept on the roadmap so it is
studied before any code assumes otherwise. It is the same platform and the same code as the
self-hosted one; what changes is who operates it and that several customer organisations share it.
**In the cloud, everything is ours**: the repository, the runners, the traces and, later, part of
the ticket management inside the application. A customer who wants to keep its code, or to run its
own runners, chooses the self-hosted platform: a customer that operates a runner already operates
part of the platform.

What the study has to settle:

- **A tenant level above the project.** Today there is one organisation and the isolation is per project. A tenant holds its projects, users, floor, tokens and secrets. Code must not assume "one organisation".
- **Isolation per customer** of data (a database or instance each, rather than a shared schema), of secrets (encrypted at rest per tenant), and of runners (never shared between customers; Docker alone is not enough against a hostile tenant, micro-VMs are the likely answer).
- **Cross-project views become leak surfaces**: the organisation overview, SQL queries, organisation memory and the model catalogue are bounded to the tenant, never only to the project.
- **Identity per tenant**: each customer brings its own OIDC provider.
- **Carrying the customer's code.** It is cloned on our side, in an ephemeral runner isolated per customer, with a short-lived minimal forge token, encryption per tenant, a chosen region, deletion on request, and access by our staff only through a traced, approved action. Micro-VMs are a prerequisite for an open commercial offer; shared Docker is acceptable at most for a pilot with trusted customers. The model provider also sees the code, so only providers with contractual non-retention are used, and a customer may name its own model gateway.
- **Tickets inside the application, later.** Part of the ticket management could live in the cloud product. Not scheduled: whether it is a real tracker or a queue of requests that start runs, whether it exists self-hosted too, and whether it syncs with Jira are still open.
- **Operating a service**: availability, backup, support, compliance.

It comes after the self-hosted platform has a governed merge and central verification.

## Later: after the merge

Everything that follows the merge into git is out of scope for now and is not started: deploying to
staging and production, checking the result after deployment, progressive delivery, rollback,
approvals bound to an image and a manifest, and remediation from production. The existing
continuous-delivery pipeline of the organisation takes over at the merge, as it does today.
Hosted runners are Docker and Kubernetes first; micro-VMs and sandbox clouds (Daytona, Modal) come
after.

## Next: where the request comes from

Today the request an agent works on is a file in the repository (`REQUEST.md` in the example),
read by the spec skill. A run started from the portal or the CLI cannot say what to build. The
main flow should instead start from the tool the product owner already uses. A developer who works
on their own machine does not need this: they type the request. In order:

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
| `canary_healthy`, `post_deploy_verified` | After the merge: out of scope for now (see Later). Needs a progressive-delivery model | Release step |
| `monitor.signal` event | After the merge: out of scope for now. Remediation from production; Monitor → Plan loop | Spec |
| `knowledge` index provider | Semantic/hybrid RAG, graph; only OKF and MCP in v0.4 | Provider |
| `scope.paths` | Feasible in Rego and sandbox today; now also the base of the `bugfix-tdd` template: a fix step that cannot write to `tests/**` | Step |
| Verified evidence types (`review_tally`, `eval_pass_rate`, `plan_doc`) | Counters the platform computes or re-checks, never a file the agent wrote; fills the `findings_count` gap in the Rego input | Spec |
| `asac eval run` | Runs a set of evals on every merge request that changes the configuration (manifest, skills, hooks, routing), and reports the pass rate before merge | CLI |
| Merge-request comment trigger | `@asac` in a comment, or a failing check, brings the agent back on its own merge request; a human still approves the merge | Daemon |
| `arch_conform` | Module-provided evidence (ArchUnit, dependency-cruiser) | Golden Path module |
| Golden Paths | Assembly of existing primitives | Template catalogue |
