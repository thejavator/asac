# CLI reference

Every command is listed in `asac --help` except `portal`, `daemon`, `project`, `verify`, `attest`, `eval` and `registry`, which are described [below](#portal-daemon-and-projects). What is proven and what is not: [Status](../project/status.md).

Every command that reads the project takes `--file/-f <asac.yaml>` (default `./asac.yaml`).

## Setup

| Command | What it does |
|---|---|
| `asac init [path]` | Create `asac.yaml` and `.asac/` (`policies`, `hooks`, `knowledge`, `instructions`), detecting the project's stack. `--template minimal` (default) writes an empty valid manifest and nothing else. `--template feature` writes a two-step feature pipeline (`requirements`, `development`). `--template bugfix-tdd` writes a three-step TDD bugfix Golden Path (`reproduce` → `fix` with `scope.denyWritePaths: ["tests/**"]` → read-only `verify`). `--name` sets the workspace name, `--force` replaces files that already exist |
| `asac doctor` | Check git, opa, node (>= 22.12), srt and claude, and that the project is a clean git repository. Says how to fix each failure; exit 1 if a required one fails |
| `asac validate` | Check the manifest: syntax, unknown or duplicated keys, cross-references, `var.*`, Rego policies, mode and harness compatibility, and conditional graph cycles. Each problem carries a code (`ASAC001` to `ASAC030`; `ASAC028`: a `delegate` step with no `execution.runner`; `ASAC029`: signed governance bundle signature/expiry/strict-merge violation; `ASAC030`: invalid conditional graph target, unsafe `when`, or cycle without `maxVisits`). `--json`, `--vars <file>`, `--bundle <file> --pubkey <pem>` |
| `asac vars check` | Fail (exit 1) if a declared variable without a default has no value. Works before `asac.vars.yaml` exists: each such variable is listed as `missing: <name>` |
| `asac vars diff` | List missing variables (exit 1) and unused ones. Reserved keys are never unused |

## Execution

| Command | What it does |
|---|---|
| `asac plan` | Show the step order, gates and estimated tokens. Changes nothing. `--json` |
| `asac apply` | Create a run, its worktree and its branch `asac/<run>`, then execute the pipeline until a gate or the end. `-p <pipeline>`, `--run-id`, `--harness`, `--request <text\|@file>` (written into the worktree as `REQUEST.md` with its digest in the audit). Exit 2 at a gate: it never waits unless `--watch` |
| `asac apply --resume <run>` | Continue a run where it stopped. `--reopen` first reopens the rejected gate |
| `asac apply --watch [--poll <s>]` | Stay in the foreground and continue after each decision until the run ends |
| `asac apply --enqueue` | Put a new run in the job queue for a worker and run nothing. Prints the job number. Takes `-p`, `--run-id`, `--harness`, `--request`; not combinable with `--watch`, `--resume`, `--reopen` |
| `asac worker` | Take the queued runs and run them, one at a time, until stopped. `--once` handles the jobs that are due and stops; `--poll <s>` is the wait when the queue is empty. See [Delegated steps and the worker](../guides/delegate.md) |
| `asac run [step]` | Create a run and execute it, with the same exit codes as `apply`. With a step name, run only that step, after checking its dependencies and required evidence |
| `asac submit <run>` | Hand back the step you did by hand (no `autorun`). Its checks run; on failure nothing is recorded and the step returns to you with the reason; on success it goes to its gate. `--by <name>` is recorded |
| `asac kill <run>` | Stop a run for good (`run.killed`). The engine checks before every step; it cannot be resumed |
| `asac clean <run>` | Remove the run's worktree and keep its branch. Refused while the run is not finished unless `--force` |

## Decisions and evidence

| Command | What it does |
|---|---|
| `asac gates` | List gates, pending ones first. `--status` filters |
| `asac approve <gate>` | Approve a gate and continue the run. `--by <name>` and `--role <role>` are recorded with the commit sha. `--reject --comment "<reason>"` rejects, and the reason is required. A role the gate does not accept is refused with exit 3. `--no-resume` records the decision only |
| `asac evidence show <run>` | The evidence recorded for a run |
| `asac evidence verify <run>` | Check that every requirement of the run's completed steps is met |
| `asac evidence bootstrap <run> --evidence <id>` | Record a fact produced outside ASAC, such as an imported review. Marked as bootstrapped, never as a step's work |

## Reading a run

| Command | What it does |
|---|---|
| `asac status` | The runs, or `--run-id <run>` for its steps |
| `asac logs <run>` | The audit of one run, in order. `--json` |
| `asac audit` | The whole audit log, as text or `--format csv`. `--run-id` filters. The detail of `sandbox.denied`, `integrity.violated` and `gate.denied` is printed |
| `asac learn <run>` | Write `.asac/proposals/<run>.md`: the list of the run's failures, blocks and escalations (`proposal.written`). Observations only: ASAC applies nothing, you edit the manifest yourself |
| `asac version` | The implementation version and the spec version it targets |

## Portal, daemon and projects

Services, not steps of a run. They answer to their name and are left out of `asac --help`.

| Command | What it does |
|---|---|
| `asac portal` | Serve the web portal and its API. `--local` is for one developer: it serves the project of `./asac.yaml` on this machine, with no sign-in, and refuses any address but `127.0.0.1`. Without it, set `ASAC_OIDC_*` (or `ASAC_ENV=dev` for a trial) and register projects with `--project ID=PATH`, repeatable. `--data`, `--host`, `--port` |
| `asac daemon` | Serve the webhook receiver for Jira, GitHub and GitLab issue events. `ASAC_WEBHOOK_SECRET` checks the signature. `--host`, `--port`, `--file`, `--enqueue` (queue triggered runs for `asac worker`) |
| `asac project add`, `list`, `archive` | Manage the projects of a portal database without the web interface |
| `asac verify <ref>` | Independently verify a branch or commit against the rules from the protected branch (`--base` / `--protected`, default `main`), checking rule tampering, step commits, and replaying `pre_tool` + `post_step` hooks. Optional `--bundle <file> --pubkey <pem>`, `--trace-run <run>`, `--sign-key <pem> --attestation-out <file>`, `--project-id`, `--tenant-id`, `--pipeline`, `--repo`, `--json`. Exits `0` (verified), `3` (violation), or `1` (error) |
| `asac attest verify <file>` | Verify a signed DSSE/in-toto v1 attestation against `--pubkey <pem>` (and optional `--sha`, `--bundle-sha`, `--trace-head`), enforcing P8 replayed evidence for `automated` gates. Exits `0` (valid), `3` (invalid), or `1` (error) |
| `asac eval run` | Run YAML non-regression eval cases (`--dir`) in disposable workspaces and report a verified `eval_pass_rate` summary (`--baseline`, `--min-pass-rate`, `--out`, `--json`). Exits `3` if below threshold |
| `asac registry search\|publish\|install` | Manage content-addressed, SHA-256 verified, and optionally Ed25519-signed skills, hooks, providers, and templates in a local registry (`--registry`, `--kind`, `--sign-key`, `--pubkey`, `--digest`, `--dest`) |

See [Portal and daemon](portal.md), [Central Verification in CI](../guides/verification-ci.md) and [Deployment](../guides/deployment.md).

## Not available

Remote OCI registry push/pull (`asac provider install`, `asac skill publish` aliases) is not built yet; use the local signed registry (`asac registry`). See [Status](../project/status.md).

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Completed |
| `1` | Error |
| `2` | Waiting for a human gate or for manual work. `asac approve`, `asac submit` and `asac evidence bootstrap` continue the run themselves (`--no-resume` to opt out); `asac apply --watch` keeps following it; `asac apply --resume <run-id>` resumes after a crash or a block |
| `3` | Blocked by a policy, a budget, a hook, a role or a kill |
