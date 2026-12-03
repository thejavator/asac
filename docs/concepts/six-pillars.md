# Six pillars mapping

*Harness engineering* describes what to build around a model to get a reliable agent: **Instructions, Knowledge, Skills, Tools, Orchestration, Control**. This page shows where each pillar lives in ASAC.

> Agent = Model + Harness

| Pillar | Content | ASAC primitive | Since |
|---|---|---|---|
| 1. Instructions | System prompts, `CLAUDE.md`/`AGENTS.md`, output contracts, "never X", escalation rules | `instruction` (+ harness adapter) | v0.4 |
| 2. Knowledge | Structured docs, RAG, graph, memory, freshness, context budget | `knowledge` | v0.4 |
| 3. Skills | Reusable, versioned procedures | `skill` + registry | v0.2; digest and signature v0.4 |
| 4. Tools | System access (MCP), sandbox, human approval as a tool | `provider` (with an `mcp` block) + `execution.sandbox` | v0.2–v0.3 |
| 5. Orchestration | Pipeline, sub-agents, review, iteration limits | `pipeline`, `step`, `agent`, `budget.per_step` | v0.2; budgets v0.4 |
| 6. Control | Hooks, gates, budgets, kill-switch, audit, evals | `gate`, `evidenceType`, `.rego`, `hook`, `budget`, `autonomy` | gates v0.2; rest v0.4 |
