"""End-to-end tests for Étape 1 — Parcours C: ticket -> request -> forge -> MR -> merge -> tracker.

Proves the complete platform delivery chain without external network sockets:
- HMAC-signed webhook -> daemon -> SQLite JobQueue -> worker
- Forge checkout outside any agent sandbox (short-lived token callback, zero secrets in .git/config)
- Structured REQUEST.md written into isolated worktree + recorded with immutable SHA-256
- Delegated agent execution + step gates + push branch + open MR/PR
- Human merge gate in Portal Decision Room (wrong role denied, stale SHA blocked by Conflict)
- Merge on Forge + status/comment write-back to Jira/GitHub/GitLab (token never leaked)
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from asac.adapters.forge_git import GitForge
from asac.adapters.forge_http import GitHubForge
from asac.adapters.jobs_sqlite import SqliteJobQueue
from asac.adapters.runner_local import FakeRunner
from asac.adapters.tracker_http import Jira
from asac.cli import app as cli_app
from asac.daemon.app import create_app as create_daemon
from asac.daemon.triggers import sign
from asac.engine.apply import Exit, create_run, decide_gate, execute
from asac.engine.delivery import MERGE_EVIDENCE, MERGE_STEP, merge_gate_id_for
from asac.engine.request import REQUEST_FILE, RunRequestData
from asac.engine.run_state import RunState
from asac.engine.runtime import make_context, open_store, store_for
from asac.engine.worker import RunRequest, prepare_checkout, work_once
from asac.loader.load import load_manifest
from asac.portal.app import PortalSettings
from asac.portal.app import create_app as create_portal
from asac.portal.oidc import Identity
from asac.ports.runner import ExecResult
from tests.conformance import fake_forges
from tests.conftest import init_git
from tests.seed import seed_portal

SECRET = "wh-secret-xyz"
TRACKER_SECRET = "jira-tok-SENSITIVE-999"
FORGE_SECRET = "gh-tok-SENSITIVE-888"

PORTAL_PERSONAS = {
    "po": Identity("po-sub", "Alice PO", frozenset({"team", "product_owner"})),
    "qa": Identity("qa-sub", "Bob QA", frozenset({"team", "qa"})),
    "dev": Identity("dev-sub", "Carol Dev", frozenset({"team", "developer"})),
    "reader": Identity("rd-sub", "Dave Reader", frozenset({"team", "reader"})),
}


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@e.x", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _minimal_pipeline_repo(tmp_path: Path) -> tuple[Path, Path]:
    """Create a bare git remote containing a clean 2-step pipeline (spec -> dev, no OPA needed)."""
    seed = tmp_path / "seed-repo"
    seed.mkdir()
    (seed / ".asac" / "skills").mkdir(parents=True)
    (seed / ".asac" / "skills" / "spec.md").write_text(
        "Read REQUEST.md and write SPEC.md.\n", encoding="utf-8"
    )
    (seed / ".asac" / "skills" / "dev.md").write_text("Implement SPEC.md.\n", encoding="utf-8")
    (seed / "asac.yaml").write_text(
        """asac:
  spec: "0.4"
  workspace: payments-service
providers:
  claude:
    source: asac/claude
    version: "~> 1.0"
    config: {}
capabilities:
  specification:
    description: Turn a request into a spec
    evidence: [spec_reviewed]
  implementation:
    description: Implement the spec
    evidence: [code_ready]
evidenceTypes:
  spec_reviewed: { description: "Spec approved by PO" }
  code_ready: { description: "Code written by agent" }
skills:
  spec: { ref: .asac/skills/spec.md, fulfils: specification }
  dev: { ref: .asac/skills/dev.md, fulfils: implementation }
agents:
  analyst: { skill: spec, provider: claude, harness: claude-code }
  coder: { skill: dev, provider: claude, harness: claude-code }
pipelines:
  feature:
    description: Spec then delegated implementation
    trigger:
      type: event
      provider: jira
      event: issue_created
      filter: { issuetype: Story, labels: [asac-enabled] }
    steps:
      requirements:
        capability: specification
        agent: analyst
        mode: assist
        producesEvidence: [spec_reviewed]
        gate: { type: human, role: product_owner }
      development:
        capability: implementation
        agent: coder
        mode: delegate
        execution: { runner: docker }
        dependsOn: [requirements]
        requiresEvidence: [spec_reviewed]
        producesEvidence: [code_ready]
""",
        encoding="utf-8",
    )
    (seed / "asac.vars.yaml").write_text("deliver: true\nmerge_role: developer\n", encoding="utf-8")
    (seed / "README.md").write_text("# Payments service\n", encoding="utf-8")
    _git(seed, "init", "-q", "-b", "main")
    _git(seed, "add", ".")
    _git(seed, "commit", "-q", "-m", "initial commit")

    remote = tmp_path / "remote.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(remote)], check=True)
    return seed, remote


def _jira_webhook(key: str, summary: str, desc: str) -> bytes:
    return json.dumps(
        {
            "webhookEvent": "jira:issue_created",
            "issue": {
                "key": key,
                "self": f"https://jira.test/rest/api/3/issue/{key}",
                "fields": {
                    "summary": summary,
                    "description": desc,
                    "issuetype": {"name": "Story"},
                    "labels": ["asac-enabled"],
                    "reporter": {"displayName": "Alice PO"},
                },
            },
        }
    ).encode()


def _recording_tracker(comments: list[tuple[str, str]], transitions: list[tuple[str, str]]) -> Jira:
    def handle(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else {}
        if req.url.path.endswith("/issue/PAY-139") and req.method == "GET":
            return httpx.Response(
                200,
                json={
                    "key": "PAY-139",
                    "fields": {
                        "summary": "Add SEPA instant payouts",
                        "description": "Support instant SEPA transfers.",
                        "status": {"name": "In Progress"},
                        "issuetype": {"name": "Story"},
                        "labels": ["asac-enabled"],
                    },
                },
            )
        if req.url.path.endswith("/issue/PAY-139/comment") and req.method == "POST":
            comments.append(("PAY-139", str(body.get("body", ""))))
            return httpx.Response(201, json={"id": "c1"})
        if req.url.path.endswith("/issue/PAY-139/transitions"):
            if req.method == "GET":
                return httpx.Response(
                    200,
                    json={"transitions": [{"id": "31", "name": "Done", "to": {"name": "Done"}}]},
                )
            transitions.append(("PAY-139", str((body.get("transition") or {}).get("id", ""))))
            return httpx.Response(204)
        return httpx.Response(404, json={})

    return Jira(
        "https://jira.test",
        TRACKER_SECRET,
        None,
        httpx.Client(transport=httpx.MockTransport(handle)),
    )


def _sync_fake_repo_branch(fake_repo: fake_forges.Repo, bare_remote: Path, branch: str) -> str:
    """Mirror the real bare git remote's pushed head sha into the in-memory REST fake."""
    sha = _git(bare_remote, "rev-parse", f"refs/heads/{branch}")
    fake_repo.branches[branch] = sha
    return sha


def test_parcours_c_ticket_to_merge_and_tracker_writeback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Full Étape 1 path: Jira -> queue -> checkout -> agent -> MR -> portal gate -> merge."""
    monkeypatch.setenv("ASAC_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-12-09T10:00:00Z")
    monkeypatch.setenv("ASAC_ENV", "dev")
    monkeypatch.setenv("ASAC_ISOLATE", "1")
    monkeypatch.setenv("ASAC_FAKE_DELEGATE", "1")
    monkeypatch.setenv("ASAC_STATE_DIR", str(tmp_path / "state"))

    seed, bare_remote = _minimal_pipeline_repo(tmp_path)

    # 1. Jira webhook hits daemon in --enqueue mode (async via JobQueue).
    queue = SqliteJobQueue(tmp_path / "jobs.db")
    daemon = TestClient(
        create_daemon(
            seed / "asac.yaml",
            harness="fake",
            queue=queue,
            repo="o/r",
            project_id="payments",
            tenant_id="acme",
        )
    )
    body = _jira_webhook(
        "PAY-139",
        "Add SEPA instant payouts",
        "All outbound EUR transfers under 10k must use SEPA Instant.",
    )
    resp = daemon.post(
        "/webhooks/jira",
        content=body,
        headers={"X-Hub-Signature-256": sign(SECRET, body)},
    )
    assert resp.status_code == 200, resp.text
    queued = resp.json()
    assert queued["status"] == "queued"
    run_id = queued["runs"][0]["run_id"]
    assert run_id == "run_feature_jira_PAY-139"

    # 2. Forge (short-lived token callback + real bare remote for git ops + fake REST for PR/merge).
    token_mints: list[int] = []

    def mint_token() -> str:
        token_mints.append(1)
        return "tok"

    fake_repo = fake_forges.Repo()
    forge = GitHubForge(
        "o/r",
        mint_token,
        "https://api.test",
        httpx.Client(transport=fake_forges.github(fake_repo)),
        git_remote=str(bare_remote),
    )
    comments: list[tuple[str, str]] = []
    transitions: list[tuple[str, str]] = []
    tracker = _recording_tracker(comments, transitions)

    # 3. Worker takes the job, clones from Forge OUTSIDE any agent sandbox, creates worktree & runs.
    checkout_dir = tmp_path / "platform-checkout"
    captured_req: list[RunRequest] = []

    class WritingRunner(FakeRunner):
        def exec(self, handle: str, argv: list[str], timeout: int) -> ExecResult:
            self.executed.append(list(argv))
            with open_store(checkout_dir / "asac.yaml", "payments") as st:
                wt = RunState(st.audit(run_id)).workspace
            assert wt is not None and (wt / REQUEST_FILE).is_file()
            (wt / "sepa.py").write_text(
                "def instant_payout(amount: int) -> bool:\n    return amount < 10000\n"
            )
            report = json.dumps(
                {
                    "type": "result",
                    "is_error": False,
                    "total_cost_usd": 0.02,
                    "usage": {"input_tokens": 100, "output_tokens": 50},
                    "result": "done",
                }
            )
            return ExecResult(0, report + "\n")

    runner = WritingRunner()

    def worker_exec(req: RunRequest):  # type: ignore[no-untyped-def]
        captured_req.append(req)
        checked_out, base_sha = prepare_checkout(forge, checkout_dir, req.branch)
        assert len(base_sha) == 40
        assert "tok" not in (checked_out / ".git" / "config").read_text()
        manifest = load_manifest(checked_out / "asac.yaml")
        with open_store(checked_out / "asac.yaml", "payments") as store:
            ctx = make_context(
                manifest,
                req.pipeline,
                store,
                checked_out,
                req.harness,
                runner=runner,
                project="payments",
                forge=forge,
                tracker=tracker,
                deliver=True,
            )
            create_run(ctx, req.run_id, request=req.request)
            store.append_audit(
                req.run_id, "daemon", "run.triggered", "2026-12-09T10:00:00Z",
                detail="jira:PAY-139:issue_created",
            )  # fmt: skip
            return execute(ctx, req.run_id)

    done = work_once(queue, worker_exec)
    queue.close()
    assert done is not None and done.finished and done.run_id == run_id
    assert captured_req[0].tenant_id == "acme"
    assert captured_req[0].request is not None and captured_req[0].request.key == "PAY-139"

    # Verify REQUEST.md is inside the run's isolated worktree and Jira received start comment.
    with open_store(checkout_dir / "asac.yaml", "payments") as store:
        st_view = RunState(store.audit(run_id))
        assert st_view.workspace is not None
        req_md = (st_view.workspace / REQUEST_FILE).read_text(encoding="utf-8")
        assert "Add SEPA instant payouts" in req_md and "SEPA Instant" in req_md
        assert st_view.request is not None and st_view.request.source == "jira"
    assert any("started run" in msg for _, msg in comments)

    # 4. Portal API: approving requirements runs dev, pushes branch, opens PR and merge gate.
    seed_yaml = tmp_path / "portal-seed.yaml"
    seed_yaml.write_text(
        f"""organization: Acme
org_roles: [auditor]
projects:
  - id: payments
    name: Payments
    manifest: {checkout_dir / "asac.yaml"}
    access: [team]
""",
        encoding="utf-8",
    )

    # Wrap forge.push_branch so fake_repo stays in sync with the bare remote's pushed head sha.
    orig_push = forge.push_branch

    def synced_push(repo_dir: Path, local_branch: str, remote_branch: str | None = None) -> str:
        sha = orig_push(repo_dir, local_branch, remote_branch)
        _sync_fake_repo_branch(fake_repo, bare_remote, remote_branch or local_branch)
        return sha

    monkeypatch.setattr(forge, "push_branch", synced_push)

    # Portal resumes using our WritingRunner for the delegated dev step.
    from asac.engine import runtime as engine_runtime

    monkeypatch.setattr(engine_runtime, "runner_from_vars", lambda root, values, wt=None: runner)

    portal = TestClient(
        create_portal(
            PortalSettings(
                data_dir=seed_portal(seed_yaml),
                dev_personas=PORTAL_PERSONAS,
                harness="fake",
                secure_cookie=False,
                forge_factory=lambda _p: forge,
                tracker_factory=lambda _p: tracker,
                run_inline=True,
            )
        ),
        follow_redirects=False,
    )

    # PO approves `requirements` -> dev runs -> branch pushed -> PR opened -> merge gate pending.
    assert portal.get("/login?persona=po").status_code == 303
    po_csrf = portal.get("/api/v1/me").json()["csrf"]
    req_gate = f"gate_{run_id}_requirements"
    dec = portal.post(
        f"/api/v1/projects/payments/gates/{req_gate}/decision",
        json={"decision": "approve", "comment": "Spec approved"},
        headers={"X-CSRF-Token": po_csrf},
    )
    assert dec.status_code == 200, dec.text

    # Verify branch was pushed to the REAL bare git remote with sepa.py!
    pushed_branch = f"asac/{run_id}"
    remote_sha = _git(bare_remote, "rev-parse", f"refs/heads/{pushed_branch}")
    assert len(remote_sha) == 40
    assert "instant_payout" in _git(bare_remote, "show", f"{remote_sha}:sepa.py")

    # Verify Portal RunDetail exposes request + open MR, and Decision Room shows the merge gate!
    detail = portal.get(f"/api/v1/projects/payments/runs/{run_id}").json()
    assert detail["request"]["source"] == "jira"
    assert detail["request"]["key"] == "PAY-139"
    assert detail["request"]["title"] == "Add SEPA instant payouts"
    assert detail["change_request"]["id"] == "1"
    assert detail["change_request"]["merged"] is False
    assert detail["change_request"]["head_sha"] == remote_sha
    assert any("opened MR/PR https://x/pull/1" in msg for _, msg in comments)

    merge_gid = merge_gate_id_for(run_id)
    pending = portal.get("/api/v1/decisions").json()
    assert any(g["gate_id"] == merge_gid and g["subject"] == remote_sha for g in pending)

    # 5. Wrong role (PO) cannot approve the developer merge gate (403 + gate.denied).
    denied = portal.post(
        f"/api/v1/projects/payments/gates/{merge_gid}/decision",
        json={"decision": "approve", "comment": "trying to merge"},
        headers={"X-CSRF-Token": po_csrf},
    )
    assert denied.status_code == 403
    assert forge.get_change_request("1").state == "open"

    # 6. Developer approves the merge gate -> Forge merges PR #1 -> Jira updated to Done.
    assert portal.get("/login?persona=dev").status_code == 303
    dev_csrf = portal.get("/api/v1/me").json()["csrf"]
    merged_resp = portal.post(
        f"/api/v1/projects/payments/gates/{merge_gid}/decision",
        json={"decision": "approve", "comment": "LGTM, ship it"},
        headers={"X-CSRF-Token": dev_csrf},
    )
    assert merged_resp.status_code == 200, merged_resp.text
    assert forge.get_change_request("1").state == "merged"

    final_detail = portal.get(f"/api/v1/projects/payments/runs/{run_id}").json()
    assert final_detail["run"]["status"] == "completed"
    assert final_detail["change_request"]["merged"] is True
    assert any(e["evidence_id"] == MERGE_EVIDENCE for e in final_detail["evidence"])
    actions = [a["action"] for a in final_detail["audit"]]
    for expected in (
        "run.created",
        "workspace.created",
        "request.recorded",
        "branch.pushed",
        "cr.opened",
        "cr.merged",
        "tracker.updated",
        "run.completed",
    ):
        assert expected in actions, f"missing {expected} in {actions}"
    assert any("merged https://x/pull/1" in msg for _, msg in comments)
    assert ("PAY-139", "31") in transitions  # Jira transitioned to Done
    assert len(token_mints) >= 2


def test_merge_is_blocked_when_branch_head_moves_after_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G1 / P5: if the remote branch moves after the human merge gate opened, merge is refused."""
    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-12-09T10:00:00Z")
    monkeypatch.setenv("ASAC_ISOLATE", "1")
    monkeypatch.setenv("ASAC_FAKE_DELEGATE", "1")
    monkeypatch.setenv("ASAC_STATE_DIR", str(tmp_path / "state"))

    seed, bare_remote = _minimal_pipeline_repo(tmp_path)
    fake_repo = fake_forges.Repo()
    forge = GitHubForge(
        "o/r",
        "tok",
        "https://api.test",
        httpx.Client(transport=fake_forges.github(fake_repo)),
        git_remote=str(bare_remote),
    )
    orig_push = forge.push_branch

    def synced_push(repo_dir: Path, local_branch: str, remote_branch: str | None = None) -> str:
        sha = orig_push(repo_dir, local_branch, remote_branch)
        _sync_fake_repo_branch(fake_repo, bare_remote, remote_branch or local_branch)
        return sha

    monkeypatch.setattr(forge, "push_branch", synced_push)
    manifest = load_manifest(seed / "asac.yaml")
    report = '{"type":"result","is_error":false,"total_cost_usd":0.01,"usage":{},"result":"ok"}'
    with open_store(seed / "asac.yaml") as store:
        ctx = make_context(
            manifest,
            "feature",
            store,
            seed,
            "fake",
            runner=FakeRunner(results=[ExecResult(0, report + "\n")]),
            forge=forge,
            deliver=True,
        )
        create_run(ctx, "stale-1")
        execute(ctx, "stale-1")
        decide_gate(store, "gate_stale-1_requirements", "approved", "po", {"product_owner"}, None)
        out = execute(ctx, "stale-1")
        assert out.code == Exit.WAITING and out.gates == (merge_gate_id_for("stale-1"),)

        # Someone pushes a different commit onto the PR branch before merge!
        fake_repo.branches["asac/stale-1"] = "a" * 40
        decide_gate(store, merge_gate_id_for("stale-1"), "approved", "dev", {"developer"}, None)
        stale = execute(ctx, "stale-1")
        assert stale.code == Exit.WAITING and "gate.stale" in stale.message
        assert forge.get_change_request("1").state == "open"
        assert store.get_gate(merge_gate_id_for("stale-1")).status == "pending"
        assert any(a.action == "gate.stale" for a in store.audit("stale-1"))


def test_merge_rejection_and_broken_tracker_never_leak_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-12-09T10:00:00Z")
    monkeypatch.setenv("ASAC_ISOLATE", "1")
    monkeypatch.setenv("ASAC_FAKE_DELEGATE", "1")
    monkeypatch.setenv("ASAC_STATE_DIR", str(tmp_path / "state"))

    seed, bare_remote = _minimal_pipeline_repo(tmp_path)
    fake_repo = fake_forges.Repo()
    forge = GitHubForge(
        "o/r",
        "tok",
        "https://api.test",
        httpx.Client(transport=fake_forges.github(fake_repo)),
        git_remote=str(bare_remote),
    )

    def broken(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=f"internal error with {TRACKER_SECRET}")

    bad_tracker = Jira(
        "https://jira.test",
        TRACKER_SECRET,
        None,
        httpx.Client(transport=httpx.MockTransport(broken)),
    )
    manifest = load_manifest(seed / "asac.yaml")
    report = '{"type":"result","is_error":false,"total_cost_usd":0.01,"usage":{},"result":"ok"}'
    with open_store(seed / "asac.yaml") as store:
        ctx = make_context(
            manifest,
            "feature",
            store,
            seed,
            "fake",
            runner=FakeRunner(results=[ExecResult(0, report + "\n")]),
            forge=forge,
            tracker=bad_tracker,
            deliver=True,
        )
        req = RunRequestData(source="jira", key="PAY-99", title="Test", body="Details")
        create_run(ctx, "rej-1", request=req)
        execute(ctx, "rej-1")
        decide_gate(store, "gate_rej-1_requirements", "approved", "po", {"product_owner"}, None)
        out = execute(ctx, "rej-1")
        assert out.code == Exit.WAITING
        decide_gate(
            store, merge_gate_id_for("rej-1"), "rejected", "dev", {"developer"}, "Needs rebase"
        )
        failed = execute(ctx, "rej-1")
        assert failed.code == Exit.ERROR and MERGE_STEP in failed.message
        assert forge.get_change_request("1").state == "open"
        audit = store.audit("rej-1")
        assert any(a.action == "tracker.failed" for a in audit)
        assert all(TRACKER_SECRET not in a.detail for a in audit)


def test_plain_git_forge_pushes_branch_and_completes_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-12-09T10:00:00Z")
    monkeypatch.setenv("ASAC_ISOLATE", "1")
    monkeypatch.setenv("ASAC_FAKE_DELEGATE", "1")
    monkeypatch.setenv("ASAC_STATE_DIR", str(tmp_path / "state"))

    seed, bare_remote = _minimal_pipeline_repo(tmp_path)
    git_forge = GitForge(str(bare_remote), tmp_path / "git-cache")
    manifest = load_manifest(seed / "asac.yaml")
    report = '{"type":"result","is_error":false,"total_cost_usd":0.01,"usage":{},"result":"ok"}'
    with open_store(seed / "asac.yaml") as store:
        ctx = make_context(
            manifest,
            "feature",
            store,
            seed,
            "fake",
            runner=FakeRunner(results=[ExecResult(0, report + "\n")]),
            forge=git_forge,
            deliver=True,
        )
        create_run(ctx, "plain-1")
        execute(ctx, "plain-1")
        decide_gate(store, "gate_plain-1_requirements", "approved", "po", {"product_owner"}, None)
        done = execute(ctx, "plain-1")
        assert done.code == Exit.COMPLETED and "pushed asac/plain-1" in done.message
        assert len(_git(bare_remote, "rev-parse", "refs/heads/asac/plain-1")) == 40


def test_daemon_non_git_project_returns_422_not_500(
    sandbox_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CIBLE_ENTREPRISE § 6: daemon must not return HTTP 500 when the project is not a git repo."""
    monkeypatch.setenv("ASAC_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-12-09T10:00:00Z")
    monkeypatch.setenv("ASAC_ISOLATE", "1")  # isolation on, but sandbox_project has no .git
    client = TestClient(create_daemon(sandbox_project / "asac.yaml", "fake"))
    body = _jira_webhook("PAY-404", "No git repo", "Should return 422.")
    r = client.post(
        "/webhooks/jira",
        content=body,
        headers={"X-Hub-Signature-256": sign(SECRET, body)},
    )
    assert r.status_code == 422 and "not a git repository" in r.json()["detail"]


def test_cli_apply_request_and_portal_start_run_with_request(
    sandbox_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-12-09T10:00:00Z")
    monkeypatch.setenv("ASAC_ISOLATE", "1")
    monkeypatch.setenv("ASAC_ENV", "dev")
    monkeypatch.setenv("ASAC_STATE_DIR", str(tmp_path / "state"))
    init_git(sandbox_project)

    # CLI: asac apply --request writes REQUEST.md into worktree and records digest in audit.
    cli = CliRunner()
    res = cli.invoke(
        cli_app,
        [
            "apply",
            "-p",
            "feature",
            "--harness",
            "fake",
            "--run-id",
            "cli-req-1",
            "--request",
            "Add rate limiter\nCap POST /pay at 10 req/s.",
            "-f",
            str(sandbox_project / "asac.yaml"),
        ],
    )
    assert res.exit_code == 2, res.output
    store = store_for(sandbox_project / "asac.yaml")
    st = RunState(store.audit("cli-req-1"))
    assert st.request is not None and st.request.source == "cli"
    assert st.request.title == "Add rate limiter"
    assert st.workspace is not None and "10 req/s" in (st.workspace / REQUEST_FILE).read_text()

    # Portal: POST /api/v1/projects/{pid}/runs with request field records source="web".
    seed_yaml = tmp_path / "portal-seed.yaml"
    seed_yaml.write_text(
        f"""organization: Acme
org_roles: []
projects:
  - id: pay
    name: Pay
    manifest: {sandbox_project / "asac.yaml"}
    access: [team]
""",
        encoding="utf-8",
    )
    portal = TestClient(
        create_portal(
            PortalSettings(
                data_dir=seed_portal(seed_yaml),
                dev_personas=PORTAL_PERSONAS,
                harness="fake",
                secure_cookie=False,
                run_inline=True,
            )
        ),
        follow_redirects=False,
    )
    assert portal.get("/login?persona=dev").status_code == 303
    tok = portal.get("/api/v1/me").json()["csrf"]
    started = portal.post(
        "/api/v1/projects/pay/runs",
        json={"pipeline": "feature", "request": "Portal ask\nBuild invoice PDF export."},
        headers={"X-CSRF-Token": tok},
    )
    assert started.status_code == 202, started.text
    rid = started.json()["run_id"]
    detail = portal.get(f"/api/v1/projects/pay/runs/{rid}").json()
    assert detail["request"]["source"] == "web"
    assert detail["request"]["title"] == "Portal ask"
    assert len(detail["request"]["sha256"]) == 64
