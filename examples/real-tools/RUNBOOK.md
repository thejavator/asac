# Runbook: run a two-step pipeline with Claude Code

About 15 minutes. ASAC launches `claude -p` for each step inside its own git worktree, checks the
result with hooks, and stops at a human gate. Nothing moves forward until you approve.

**What this proves, and what it does not.** With the sandbox on, the agent cannot rewrite the
hooks or the manifest, delete the audit, read your SSH keys or reach a domain you did not list.
If it tries to change a rule anyway, the step is blocked and the audit says which file. It does
not prove the agent's work is good: you still review it at the gate.

## 0. Prerequisites

```bash
git clone <this repository> && cd <this repository>/asac
uv sync                       # or: pip install -e .
asac doctor -f examples/real-tools/asac.yaml
```

`asac doctor` says what is missing and how to install it. You need `git`, `opa`, `node` 22.12 or
newer, `srt` and `claude` (logged in, or with `ANTHROPIC_API_KEY`).

## 1. Make a scratch project

The run starts from the last commit, so the project must be a clean git repository.

```bash
export WORK="$(mktemp -d)/real-tools"
cp -R examples/real-tools "$WORK" && cd "$WORK"
cp vars/claude-code.yaml asac.vars.yaml
git init -q && git add -A && git commit -qm "start"
export ASAC_STATE="$WORK/.asac-state"   # where ASAC keeps its state: the default, written out
asac doctor
asac validate
```

## 2. Turn the sandbox on

```bash
export ASAC_SANDBOX=1
export ASAC_SANDBOX_DOMAINS="<host of your model API, e.g. api.anthropic.com>"
```

Only the hosts you list are reachable. Other hosts are refused; so is everything else the agent
has no business touching (see *Limits*).

## 3. Run

```bash
asac apply -p feature --run-id demo --request @REQUEST.md
```

Passing `--request @REQUEST.md` records the immutable request digest (`request.recorded`), archives
`REQUEST.md` as a run artifact, and copies it into the worktree so the agent always sees the task.

Expected: exit code 2, `waiting for gate gate_demo_requirements`. ASAC created the worktree
`$ASAC_STATE/worktrees/demo` on branch `asac/demo`, launched Claude Code there, ran the
hooks, and made a commit. Look at what it produced and at the commit the gate is about:z

```bash
asac gates                    # the commit the gate approves is shown as commit=<sha>
git -C "$ASAC_STATE/worktrees/demo" show --stat HEAD
cat "$ASAC_STATE/worktrees/demo/SPEC.md"
```

## 4. Decide

If the spec is good, approve. This records the evidence `spec_reviewed` and starts `development`:

```bash
asac approve gate_demo_requirements --role product_owner --by you
```

If it is not, reject with a reason. The reason is part of the audit, and with `autorun` (on in
this example) ASAC sends it back to the agent:

```bash
asac approve gate_demo_requirements --role product_owner --by you --reject --comment "criteria are vague"
asac apply --resume demo
```

What happens:

- The rejection is recorded, but the run still shows `gate_waiting` until the next `apply --resume`.
  That resume is what relaunches the agent. It is not automatic.
- The agent is launched again in the same worktree. Its prompt contains a section
  `Rejected by the reviewer` with your reason, so it can address it.
- The new result goes back to the same gate, `gate_demo_requirements`, on its new commit. Check it
  again with `asac gates` and `git -C "$ASAC_STATE/worktrees/demo" show --stat HEAD`.
- A rejection is answered by at most **two relaunches** (three attempts in total). The cap is the
  step's `loop.max_iterations` when the step has a `loop`. Each relaunch is audited as
  `rejection.handled` and `attempt.after_rejection`; a relaunch that is blocked by a hook counts too.
- After the cap, the next rejection ends the run (`failed`). The branch `asac/demo` keeps what was
  produced, for you to look at.
- **Known defect:** a later `asac apply --resume demo` on that failed run relaunches the agent and
  reopens the gate, without a decision from you. Do not resume a failed run; start a new run with
  `--run-id demo2` instead. This is being fixed (see the open points below).

Without `autorun` (`ASAC_AUTORUN=0`) ASAC does not relaunch anything. A rejection ends the run as
before, and the reason is only in the audit. To retry, run `asac apply --resume demo --reopen` (the
same gate, the same commit) or start a new run with `--run-id demo2`.

Open points, **not decided yet**, and not covered by the behaviour above:

- Without `autorun`, the reason is not put in the brief you read, and a resume can stop on a hook
  before you have had a chance to act. Use `asac logs demo` to read the reason.
- A relaunch that a hook blocks is retried on the next `apply --resume`, without a new decision
  from you. Watch the number of attempts in `asac logs demo`.
- A step blocked by a hook is also relaunched on each `apply --resume`, whether or not a rejection
  happened. A narrow fix for failed steps was tried and reverted: it broke the escalation and
  policy paths.

The `development` step runs next, and stops at `gate_demo_development`. Its `tests-green` hook
ran the project's real tests in the worktree before the gate opened: a failing test blocks the
step (exit 3) instead of reaching you as finished work.

```bash
asac approve gate_demo_development --role product_owner --by you
```

## 5. Follow the run in the portal (optional)

The portal shows the same runs and gates as the CLI, and you can decide from it. On your own
machine, one command, from the project folder:

```bash
asac portal --local            # http://127.0.0.1:8080/
```

In the portal you can:
- Inspect every committed deliverable (`SPEC.md`, `app/*.py`, tests) and stored artifact (`REQUEST.md`,
  runner logs) inline with the **View** button in **Deliverables**, **Steps → Files**, and
  **Decision Room → What this step changed**.
- Click **Resume run** directly on a `failed` or `blocked` run once you fix a configuration or hook
  issue, without losing already completed steps or approved gates.

`--local` registers the project of `./asac.yaml`, reads the state the CLI writes, and needs no
sign-in: you pick a role (`po`, `dev`, `auditor`, `admin`) on the
login page. It listens on `127.0.0.1` only and refuses any other address, because anyone who can
reach it can decide a gate. Its own data lives in `~/.asac/portal/`, never in your repository.

**The portal and the CLI must read the same state.** By default both use `.asac-state/` in the
project, so you set nothing, as in this runbook. The portal prints the folder it reads and how many
runs it found. If it says `0 runs` and you know you started one, the state is somewhere else:
you set `ASAC_STATE_DIR` in the shell where you ran the CLI. Export the same value in the shell
where you start the portal, then restart it. (`.asac-state/` is ASAC's own folder: add it to your
`.gitignore`, though `asac doctor` does not count it as uncommitted work.)

Without `--local`, `asac portal` starts with **no project**: the portal has its own database and a
project must be registered in it. Use `--project ID=PATH` (see the deployment guide), or create it
in **Administration**. If you see an empty portal, this is why.

## 6. Look at the result

```bash
asac status
asac logs demo                # every decision, in order
asac evidence verify demo
git -C "$WORK" log --oneline asac/demo
```

The work is on the branch `asac/demo`. Review and merge it yourself, then free the worktree:

```bash
asac clean demo
```

## Retry until the checks pass (automatic checks)

A step can loop: when its checks fail, ASAC relaunches the agent with the reason, up to a hard
cap. In `asac.yaml`, on the step:

```yaml
loop: { until: [tests-green], max_iterations: 3 }
```

Each turn is audited as `step.iteration`. If the checks never pass, the step fails; it is never
validated. Unlike a rejection, a failing check relaunches the agent by itself, without a `resume`.

## Limits you should know

- **The sandbox only reaches the model API.** `srt` re-signs TLS; hosts other than the model
  gateway fail certificate checks. The agent therefore cannot download dependencies.
- **Identity is declared.** `--by` and `--role` are not authenticated on the command line.
  Anyone who can run `asac` can approve as any role.
- **Cost is an estimate.** It comes from Claude Code's own report; behind a gateway it may not be
  a billed amount. A step that reports no cost blocks a run that has a cost budget.
- **One tool.** Claude Code is the only tool tested for real. Codex, Cursor, Bob and Antigravity
  mount their files but are not covered by the sandbox or the checks above.
- **Linux is not tested.** The sandbox was verified on macOS only.

## Doing a step by hand

Without `autorun` (`ASAC_AUTORUN=0`), ASAC prepares the step and stops. `asac apply` says where
to work and how to hand it back:

```text
work in: .../.asac-state/worktrees/demo
  cd .../.asac-state/worktrees/demo
when done: asac submit demo
```

Open your tool there (`claude`, `codex`), do the work, then:

```bash
asac submit demo
```

`submit` runs the step's checks. If one fails, nothing is recorded: the step comes back to you
with the reason, you fix it and submit again. If they pass, the step goes to its gate, and its
evidence is recorded when the gate is approved. You never name the evidence; the step says what it
produces. ASAC still cannot prove which tool did the work, only that the checks passed on this
commit. A rejection in this mode does not relaunch anything (see *Decide*).

`asac evidence bootstrap` is for something else: a fact produced outside ASAC (an imported
security review). It is marked as bootstrapped, not as the step's work.

## 7. Central verification, signed bundles, and DSSE attestations (V1–V5)

After the run completes, independently replay every hook (including the stateful `step-scope.sh`
check) against the protected branch rules (`main`, read via `git archive` so branch edits to
`asac.yaml` or `.asac/` cannot weaken controls):

```bash
asac verify asac/demo --protected main --json
```

To enforce an organisation-signed governance bundle (P1) and emit a signed in-toto v1 / DSSE
attestation (V5) that can be verified at merge time:

```bash
asac verify asac/demo \
  --protected main \
  --bundle /path/to/org-bundle.json --pubkey /path/to/org.pub \
  --project-id real-tools \
  --sign-key /path/to/ci-attest.key --key-id org-ci \
  --attestation-out /tmp/demo.attestation.dsse.json

asac attest verify /tmp/demo.attestation.dsse.json \
  --pubkey /path/to/ci-attest.pub \
  --sha "$(git -C "$WORK" rev-parse asac/demo)"
```

## 8. Automatic MR/PR delivery (optional, Parcours C)

Instead of merging `asac/demo` by hand, enable platform delivery in `asac.vars.yaml` (no extra step
is needed in `asac.yaml`):

```yaml
deliver: true
merge_role: product_owner
forge_kind: github                # or gitlab, gitea, forgejo, bitbucket, azure_devops
forge_repo: your-org/your-repo
forge_token: ${vault.forge/token}
```

Export `ASAC_VAULT_FORGE_TOKEN="<PAT>"`: once `development` is approved, ASAC pushes `asac/demo`,
opens the MR/PR, and opens a human merge gate (`gate_demo__merge`) bound to the pushed commit SHA.
See [../PORTAL_E2E.md](../PORTAL_E2E.md) for the full set of enterprise E2E scenarios.
