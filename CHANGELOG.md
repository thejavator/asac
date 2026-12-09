# Changelog

Changes to the language specification are in [docs/project/changelog.md](docs/project/changelog.md).

## Unreleased

- Workflow expressivity (Étape 4, L1–L2):
  - Durable checkpoints, `fork_run`, and `rewind_run` (`src/asac/engine/checkpoints.py`): records per-visit checkpoints (`step@n`, commit SHA, evidence, cost/tokens, frozen provider snapshot), forks a new branch with zero copied gate approvals (G1), and rewinds a run branch while invalidating every gate whose commit SHA is no longer an ancestor (`gate.invalidated`, S22).
  - Deterministic conditional graph engine (`src/asac/engine/graph.py`, `NextEdge`/`maxVisits`/`goalGate` in `src/asac/model/manifest.py`, `schemas/asac-manifest-0.4.schema.json`): safe read-only AST `when` evaluator, static validation (`ASAC030`, rejecting cycles without `maxVisits` or unsafe expressions), deterministic weight-ordered edge selection (governance stops `blocked`/`gate_waiting`/`needs_attention` never routed), repeated identical failure-signature breaker into `needs_attention`, and `goalGate` enforcement.
- Enterprise registry and Golden Path templates (Étape 4):
  - Content-addressed, SHA-256 verified, Ed25519 signed `FilesystemRegistry` (`src/asac/adapters/registry_fs.py`) implementing `ports/registry.py`, with immutable published versions, tamper detection, and CLI commands `asac registry search|publish|install`.
  - Shared template rendering (`src/asac/templates/render.py`) and new `bugfix-tdd` Golden Path template (`asac init --template bugfix-tdd`, P3) locking `tests/**` during `fix` and code/tests during `verify`.
- Multi-run concurrency and moving base (Étape 3 bis, L5 bis):
  - `ConcurrencyController` (`src/asac/engine/concurrency.py`, integrated into `src/asac/engine/worker.py`): cascading org/project/pipeline/`perKey` ceilings (strictest wins, G11), execution slot accounting (`gate_waiting` holds 0 slots), aggregated project budget reservation (G5), round-robin project fairness, collision-free tenant+provider run IDs (`make_run_id`), and Git footprint observation + overlap conflict policies (`warn`/`gate`/`serialize`).
  - Moving-base detection and rebase + re-test (`src/asac/engine/rebase.py`, D15): rebases run branch cleanly onto advanced target branch (aborting cleanly on conflict), runs re-test hook, and invalidates the merge gate (`gate.stale`, G1) whenever the commit SHA changes.
- Central verification completion (Étape 3, V2–V5):
  - V2 protected CI verification templates (`src/asac/templates/ci/github-asac-verify.yml`, `gitlab-asac-verify.yml`, `docs/guides/verification-ci.md`) isolating signing secrets from untrusted branch hook execution.
  - V3 commit status support (`CommitStatus`, `set_commit_status`, `list_commit_statuses`, and anti-spoofing `has_trusted_status`) across `ports/forge.py` and all 6 forge adapters.
  - V4 per-run audit hash-chaining (`prev_hash`, `entry_hash` in SQLite and Postgres state stores), `TraceExport`, git trace ref storage (`refs/asac/trace/<run_id>`), anchored head verification (`verify.trace_invalid`), and declared-vs-verified `verify.mismatch` detection (`src/asac/attest/trace.py`).
  - V5 in-toto v1 / DSSE Ed25519 signed attestations (`src/asac/attest/receipt.py`), enforcing P8 replayed evidence on `automated` gate receipts, wired into `asac verify --sign-key --attestation-out --trace-run` and `asac attest verify`.
- Central verification and signed governance bundles (Étape 3, V1 & P1):
  - `asac verify <ref>` (`src/asac/engine/verify.py`): reads rules (`asac.yaml`, `asac.vars.yaml`, `.asac/`) strictly from the protected branch via `git archive`, flags any modification to protected rule files on the branch under review, validates the manifest (and optional signed bundle), checks per-step commits (`asac: <step> (run <id>)`), and replays `pre_tool` + `post_step` hooks in a clean workdir (exit `0` verified, `3` violation, `1` internal error; supports `--json`, `--protected`, `--pipeline`, `--bundle`, `--pubkey`).
  - Ed25519 signed governance bundles (`src/asac/governance/bundle.py`): `GovernanceBundle`, `SignedBundle`, `generate_keypair`, `sign_bundle`, `verify_bundle` (digest + Ed25519 signature + expiry with `fail-closed` or `warn` offline mode), `merge_strict` (hard violation on any project attempt to weaken mandatory capabilities, gate types/roles, hooks, budgets, or denied domains), `cache_bundle` / `load_cached_bundle`, integrated into `asac validate --bundle --pubkey` (`ASAC029`), `asac verify --bundle --pubkey`, and `integrity.snapshot` (`bundle_cache`).
- Typed verified evidence, write-scope boundaries, and harness evals (Étape 2 bis, P1/P2/P3/P5):
  - Platform-verified typed evidence (`src/asac/governance/evidence.py`): Pydantic schemas and verifiers for `intent_doc`, `spec_doc`, `plan_doc`, `plan_diff_match`, `review_tally`, and `eval_pass_rate` (`assurance="verified"`), with `policy_inputs_from_evidence` feeding only platform-verified fields into Rego policy evaluation.
  - Per-step write restrictions (`scope.denyWritePaths` in `src/asac/model/manifest.py` and `schemas/asac-manifest-0.4.schema.json`): enforced both in the OS sandbox (`SandboxPolicy.deny_write` -> `filesystem.denyWrite`) and by the engine on step diff (`scope.violated`, exit 3).
  - Non-regression eval harness (`src/asac/engine/evals.py`, `asac eval run`): detects agent config changes (`CLAUDE.md`, `.asac/instructions/`, `.asac/skills/`, `.asac/hooks/`, `.asac/policies/`, `asac.yaml`) and runs YAML eval cases in disposable workspaces, producing a verified `eval_pass_rate` payload with baseline delta.
- Merge governance (Étape 2, engine lot L0 / portal milestone G0):
  - Generalized action digests (`src/asac/governance/digest.py`: `spec_digest`, `commit_digest`, `mr_digest`), approval expiration (`expires_at`), `StateStore.invalidate_gate` (SQLite and Postgres migrations), and `gate.stale` / `gate.expired` handling: if an MR receives a new commit or a spec changes after approval, the approval is invalidated back to `pending` and audited.
  - Organisation floor & project gate profile (`src/asac/governance/floor.py`, G11): `effective_mode = max(org_floor, project_profile, run_context)` with mandatory gates (`pr_merge` by default), sensitive path escalation (`deploy/`, `auth/`, `policy/`, `**/migrations/**`), and diff line ceiling (`400` by default). Portal endpoints `GET/PUT /api/v1/governance/floor` and `GET/PUT /api/v1/projects/{pid}/governance` refuse HTTP 422 when a project tries to weaken the floor.
  - Automated gates (`type: automated`, `src/asac/governance/gates.py`): approved by policy with actor `policy:<name>`, digest and evidence list when allowed by floor/context and all required evidence exists; otherwise escalated to a human gate (`gate.escalated`), never silently waved through.
  - Separation of duties & service-account refusal (G12, G6): engine `decide_gate` and portal `POST /api/v1/projects/{pid}/gates/{gate_id}/decision` refuse bearer service tokens and service-account actors (HTTP 403 + `gate.denied`), enforce optional four-eyes (run initiator ≠ approver), and ship default Rego policy `src/asac/governance/policies/sod.rego`.
- Parcours C end-to-end delivery (Étape 1):
  - Structured run requests (`src/asac/engine/request.py`) with typed source (`jira`, `github`, `gitlab`, `web`, `cli`, `internal`), immutable SHA-256 digest (`request.recorded` in audit), `REQUEST.md` written into the isolated worktree and included in Claude Code briefs. Exposed via `asac apply --request <text|@file>`, `POST /api/v1/projects/{pid}/runs` (`request` field), and daemon webhooks (extracting Jira summary + plain/ADF description, GitHub title/body, GitLab title/description). Run IDs from webhooks include the provider (`run_<pipeline>_<provider>_<key>`) to avoid cross-forge collisions.
  - `Forge` port and all 6 adapters (`git`, GitHub, GitLab, Gitea, Bitbucket, Azure DevOps): added credential-safe `checkout`, `push_branch` (env-only `http.extraHeader`, never written to `.git/config`, rejects non-fast-forward as `Conflict`), `merge_change_request` (with `expected_head_sha` check against stale approvals), and callable short-lived token support.
  - `Tracker` port and Jira (Cloud ADF & Data Center), GitHub, GitLab adapters: added `Issue.description`, `comment`, and `set_status` write-back (best-effort, audited `tracker.updated`/`tracker.failed`, tokens never leaked).
  - Platform delivery lifecycle (`src/asac/engine/delivery.py`, enabled via `deliver: true` / `ASAC_DELIVER=1`): pushes branch outside the sandbox (`branch.pushed`), opens MR/PR (`cr.opened`), opens a human merge gate bound to the pushed commit SHA (`gate_<run>__merge`), merges on approval (blocking on `Conflict` if head moved), and updates the ticket.
  - Daemon `--enqueue` mode (with thread-safe `SqliteJobQueue`) and HTTP 422 instead of 500 when the project is not a git repository; worker supports `RunRequest` with structured request, repo checkout via `prepare_checkout`, `project_id`, and `tenant_id`; portal `RunDetail` exposes `request` and `change_request`.
- Documentation: one status page ([docs/project/status.md](docs/project/status.md)) says what is proven, what only works with test doubles and what is absent; the README, the home page, the CLI reference, `SECURITY.md` and `CONTRIBUTING.md` link to it instead of repeating a status. Internal planning documents moved to `docs/internal/` and are no longer published. The portal gained an organisation overview (`GET /api/v1/overview`).
- Providers take an optional `mcp` block (layer 2, spec v0.4 unchanged): validator codes `ASAC024` and `ASAC025`, and for Claude Code a `.mcp.json` per step with only that step's servers, an allow list and a `tools.exposed` audit entry.
- The portal's sign-in screen is its home page, fed by `GET /api/v1/login-options`.

- Delegated steps run for real (`mode: delegate` + `execution: { runner: docker }`): the real
  `claude` ran in the real container, 0.35 USD. The engine now books the cost from the tool's
  report, loops on a failing check, relaunches after a reasoned rejection (no `autorun` needed),
  and sends the agent the check's output or the rejection reason. Before, a delegated step ran but
  its cost was never recorded, its loop never turned and a rejection did not relaunch it.
  `runner.started` records the network. A report with no cost is an unknown cost, never zero.
- `asac apply --enqueue` and `asac worker [--once]`: a run put in the job queue is taken by a worker
  that runs it. A job ends done when the run completes, waits at a gate or is blocked; an engine
  error puts it back with its reason, up to 5 attempts. The `JobQueue.claim` port takes an optional
  `kind`, in both adapters (SQLite and Postgres), so a worker leaves other kinds of jobs alone.
- Guide: delegated steps, the container's mounts, what the network does not do, the worker.
- Security: the commit ASAC makes at the end of a step no longer trusts the worktree's own `.git`
  file. An agent that can write its worktree could rewrite that file to point at a repository it
  made, whose configuration names a command (`core.fsmonitor`, `core.hooksPath`, `core.pager`), and
  ASAC's git, run on the host outside the sandbox, ran it. ASAC now reads the real git directory
  from the main repository and runs git with those settings off. The portal's file list follows
  the same rule. Reproduced under `srt` before the fix.
- The Docker runner (`mode: delegate`) gives the container one folder, the run's worktree,
  writable at `/work`. The main checkout and the state folder are not mounted. A run without a
  worktree is refused, never given the project. The default image is `asac-agent:<version>`
  (Claude Code, git, python3); `asac doctor` says if it is missing and how to build it, and
  checks a `runner_network` you name.
- `init`, `run`, `vars` and `learn` are in `asac --help`. `asac init --template feature` writes a
  project that validates with no warning and reaches its first gate (two skills, an instruction,
  three hooks, a values example, a `.gitignore`); `--template minimal` writes only an empty
  `asac.yaml`. The templates ship in the wheel.
- `asac vars check` and `asac vars diff` work before `asac.vars.yaml` exists: they list each
  variable without a default as `missing: <name>` (exit 1) instead of "not found".
- The live notification test now starts: its receiver imported modules removed from Python 3.12.
  Signed webhook, Slack, Teams and SMTP are checked with real sockets and a receiver in another
  process (`ASAC_NOTIFY_LIVE=1`). A failed send names the kind of failure and never the address.
- Documentation: the CLI reference lists every command with its real options; the quick start runs
  `init`, `vars check`, `validate`, `plan`, `apply`, `submit`, `approve`; `init --mode observe`
  (an option that does not exist) is gone from the docs.

- `asac validate` refuses a `mode: delegate` step with no `execution.runner` (`ASAC028`), where it used to fail only when the run reached the step. `runner_kind: fake` gives the in-memory runner for offline tests.

- `tests/test_real_claude.py`: the real `claude` on a project that is not the example, skipped unless
  `ASAC_REAL_CLAUDE=1`. See the contributing guide.

- The sandbox's refusals are in the audit: `sandbox.denied` with the file or host the tool was
  refused, read from the tool's own output and srt's log, capped at 20 per step. `asac audit` prints
  the detail of `sandbox.denied`, `integrity.violated` and `gate.denied`.

- `asac validate` warns (`ASAC027`) about keys it accepts but 0.1 does not apply: `knowledge`,
  `specLevel` and a provider's `config.model`. Before, they were accepted without a word.

- `asac submit <run>`: hand back the step you worked on. Its checks run first; its evidence is
  recorded only if they pass. A failed check returns the step to you with the reason.
- `asac apply` says where to work (the run's worktree) and how to hand the step back.
- Fixed: `asac evidence bootstrap` used to record a step's evidence before its hooks ran, so a
  `tests_green` evidence existed while the tests failed, and `evidence verify` said ok.

- Hooks per step: `steps.<id>.hooks.pre_tool` and `.post_step` list the declared hooks a step runs,
  after the global ones. A step no longer has to guard its script by step name.
- `asac validate` refuses a duplicated key in a manifest instead of keeping only the last one.
- The audit records when a hook ran (`pre_tool` or `post_step`), and the portal shows it.
- A run started from the portal now gets its own worktree, like one started by the CLI.
- `asac portal --local` for a developer, `asac portal --project ID=PATH` for a shared portal.

## 0.1.0 (2026-11-21): first supported path

Version 0.1 supports one path end to end: `doctor`, `validate`, `apply`, `approve`, `gates`,
`status`, `logs`, `audit`, `evidence`, `clean`, `kill`, with Claude Code as the only tool.

- Each run works in its own git worktree on branch `asac/<run>`; the main checkout is never
  written. ASAC makes the commit of each step and the human gate is bound to that commit.
- Hooks run in the worktree but are read from the main checkout; a step that changes a rule
  (`asac.yaml`, `asac.vars.yaml`, `.asac/`) is blocked and audited (`integrity.violated`).
- `step.loop`: retry the agent with the reason its work was rejected, with a mandatory cap.
- OS sandbox (`srt`, `ASAC_SANDBOX=1`): write only in the worktree, no secrets, listed hosts only.
- Real cost from `claude -p --output-format json`; an unknown cost blocks a cost budget.
- `asac doctor` and `asac clean`.

Known limits at the time: the sandbox reaches the model API only; approval identity is declared on the command line; macOS only. Where each component stands today: [docs/project/status.md](docs/project/status.md).

## Repository

- Initial public release of the v0.4 specification documentation, example project and tooling.
