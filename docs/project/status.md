# Status

What works today, and how we know. This page is the only place that states it: other pages link here.

| Level | Meaning |
|---|---|
| **Proven** | Run against the real system, by a test that can be re-run |
| **Works** | Implemented and tested with test doubles; never run against the real system |
| **Absent** | Not in the code |

Version: CLI and engine 0.1.0, language specification v0.4 (frozen).

## Command line and engine

| Component | Level | Evidence |
|---|---|---|
| `init`, `validate`, `plan`, `apply`, `run`, `submit`, `approve`, `gates`, `status`, `logs`, `audit`, `evidence`, `learn`, `kill`, `clean`, `doctor`, `vars`, `version` | Works | Test suite with the fake harness; `tests/functional/` replays four scenarios the same way |
| Manual steps (`submit`), hooks, Rego policies, gate bound to a commit | Works | `tests/test_submit.py`, `tests/test_run_e2e.py` |
| Claude Code, assisted and automatic (`autorun`) | Proven | `tests/test_real_claude.py` (real `claude`) |
| Delegated step: loop until checks pass, relaunch after a rejection | Proven | `tests/test_delegate_real.py` (real `claude`, real container) |
| Loop and relaunch on the automatic path (`autorun`) | Works | `tests/test_loop.py`, stand-in tool |
| OS sandbox `srt` (macOS) | Proven | `tests/test_adversarial.py` (tools that really attack) |
| Integrity check of the rules (and cached governance bundles) | Works | `tests/test_integrity.py`, `tests/test_verify_and_bundles.py`, stand-in tool that tampers |
| Typed verified evidence (`intent_doc`, `spec_doc`, `plan_doc`, `plan_diff_match`, `review_tally`, `eval_pass_rate`), `scope.denyWritePaths`, and `asac eval run` | Works | `tests/test_evidence_evals_scope.py` (disposable workspaces, stand-in runner) |
| Central run verification (`asac verify`), CI templates (V2), forge commit status (V3), audit hash-chaining & trace refs (V4), DSSE/in-toto signed attestations (`asac attest verify`, V5), and Ed25519 signed governance bundles (`--bundle`/`--pubkey`, P1) | Works | `tests/test_verify_and_bundles.py`, `tests/test_verification_v2_v5.py`, `tests/conformance/test_forge.py` (real git repos, offline keypairs, simulated forge REST) |
| Multi-run concurrency (L5 bis: cascading ceilings, execution slot accounting, `perKey` dedup, project budget reservation, round-robin fairness, Git footprint overlap detection, moving-base rebase + re-test + gate invalidation) | Works | `tests/test_concurrency_l5bis.py` (real git repo, SQLite queue/state; never load-tested with multiple workers on Postgres) |
| Enterprise registry (`FilesystemRegistry`, `asac registry search\|publish\|install` with SHA-256 digest & Ed25519 signature verification) and Golden Path template `bugfix-tdd` | Works | `tests/test_registry_and_templates.py` (local filesystem registry, offline keypair; no remote OCI server yet) |
| Workflow expressivity (L1–L2: durable checkpoints, `fork`/`rewind` with G1 gate invalidation, conditional `next`/`when`/`maxVisits`/`goalGate` graph engine, `ASAC030` validation) | Works | `tests/test_checkpoints_and_graph.py` (real git repo, SQLite state store) |
| Delegated step in a Docker container | Proven | `tests/test_delegate_real.py`, `tests/test_runner_docker_real.py` (real container) |
| `worker` and the job queue | Works | `tests/test_worker.py`: real queue and engine, fake agent |
| Job queue on SQLite and on Postgres | Proven | `tests/conformance/test_jobs.py` (real Postgres in a container) |
| Notifications: signed webhook, Slack, Teams, SMTP | Proven | `tests/test_notify_live.py` (real sockets, receiver in another process) |
| State in Postgres | Proven | `tests/conformance/test_state_store.py` (real Postgres in a container) |
| Parallel steps (`parallel`) | Works | No real run |
| MCP servers per step (Claude Code) | Works | `tests/test_claude_code.py`, fake MCP server |
| Kubernetes runner | Works | `tests/test_runner_k8s.py`, no cluster |
| Codex and Cursor, delegated | Works | The command is built; the real tool was never launched |
| Bob, Copilot, Antigravity | Works, assist only | They mount files; no headless command |

## Portal and daemon

| Component | Level | Evidence |
|---|---|---|
| Web portal and API in development mode (`ASAC_ENV=dev`) | Works | `tests/test_api.py`, `tests/test_overview.py`; started once by hand in Docker with Postgres, a CLI run approved from the portal (not a repeatable test) |
| Portal with a real sign-in (OIDC) | Works | `tests/test_oidc_flow.py`, fake identity provider |
| Daemon and Jira, GitHub, GitLab webhooks (sync or `--enqueue` to `JobQueue`) | Works | `tests/test_daemon.py`, `tests/test_parcours_c.py` |
| End-to-end delivery (Parcours C: ticket → `REQUEST.md` → forge checkout/push → MR → human merge gate → merge → tracker write-back) | Works | `tests/test_parcours_c.py`, `tests/test_request.py` (real bare git remote, SQLite queue/state and portal API; simulated forge/tracker REST and stand-in runner) |
| Merge governance (L0 / G0: `actionDigest`, expiry & `gate.stale`, org floor & project profile G11, `automated` gates, server-side service-account refusal & four-eyes G12/G6) | Works | `tests/test_governance_l0_g0.py` (SQLite state/admin stores, engine, portal API; default `sod.rego` shipped in package) |
| Forges (git, GitHub, GitLab, Gitea, Bitbucket, Azure DevOps: read, commit, checkout, push, open/merge MR, commit statuses + source verification), tracker (read, comment, status), wiki | Works | `tests/conformance/test_forge.py`, `tests/conformance/test_tracker_wiki.py` (real bare git remote; simulated REST servers) |
| Docker image, Compose (`compose.yaml`, `compose.docker-e2e.yaml` zero-CLI queue stack) and Kubernetes manifests | Works | `tests/test_deploy.py`, `tests/test_docker_e2e_stack.py` (queue handoff, DooD path translation, non-root runner, real git repo with fake harness; not yet run on a cluster) |

## Absent

- Remote OCI registry server for skills, hooks and providers (local signed `FilesystemRegistry` exists; OCI transport is not built yet).
- Authenticated identity on the command line: `--by` and `--role` are declared, not verified.
- Deploying after merge (staging/prod, canary, post-deploy verification).

## Known limits

- **Identity.** An approval proves the role that was declared, not the person.
- **Cost.** It is the tool's own estimate; behind a gateway it is not an invoice.
- **Sandbox.** `srt` is a preview, tested on macOS only. It covers the automatic path, not manual work.
- **Container network.** Off by default. A network you name is open as a whole: there is no filtering by domain, and refusals are not audited.
- **Rego input.** Policies read fields that the Claude Code harness does not produce today (`findings_count`, `coverage`, `sast_high_count`).
- **Rate limiting** by client address is unreliable behind a reverse proxy.
- **Runs started from the portal in Docker.** Supported via `portal --enqueue` + the isolated `worker` service (`compose.docker-e2e.yaml`), which holds `git` and spawns ephemeral `asac-agent` containers while keeping `portal` read-only with no `docker.sock`. The minimal 3-service `compose.yaml` (without a worker) still keeps `/project:ro`.
