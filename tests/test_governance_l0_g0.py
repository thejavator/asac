"""Tests for Étape 2 — L0/G0: actionDigest, gate.stale, org floor, automated gates, G12 SoD."""

from __future__ import annotations

import shutil
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from asac.adapters.forge_http import GitHubForge
from asac.adapters.runner_local import FakeRunner
from asac.engine.apply import Exit, Forbidden, create_run, decide_gate, execute
from asac.engine.delivery import merge_gate_id_for
from asac.engine.run_state import RunState
from asac.engine.runtime import make_context, open_store
from asac.governance.digest import (
    check_approval_freshness,
    commit_digest,
    mr_digest,
    spec_digest,
)
from asac.governance.floor import (
    OrgFloor,
    ProjectGateProfile,
    RunContext,
    effective_mode,
    validate_project_profile,
)
from asac.governance.gates import check_human_decision, evaluate_automated_gate, is_service_actor
from asac.loader.load import load_manifest
from asac.portal.app import PortalSettings
from asac.portal.app import create_app as create_portal
from asac.portal.oidc import Identity
from asac.ports.runner import ExecResult
from asac.ports.state import GateError, GateRecord
from tests.conformance import fake_forges
from tests.conftest import init_git
from tests.seed import seed_portal

PERSONAS = {
    "admin": Identity("admin-sub", "Erin Admin", frozenset({"admin", "team"})),
    "owner": Identity("owner-sub", "Owen Owner", frozenset({"team", "owner", "developer"})),
    "po": Identity("po-sub", "Alice PO", frozenset({"team", "product_owner", "developer"})),
    "dev2": Identity("dev2-sub", "Bob Dev", frozenset({"team", "developer", "product_owner"})),
    "svc": Identity("svc:ci-bot", "CI Bot", frozenset({"team", "developer", "service_account"})),
}


def _portal_client(org_yaml: Path, persona: str | None = None) -> TestClient:
    settings = PortalSettings(
        data_dir=seed_portal(org_yaml),
        dev_personas=PERSONAS,
        harness="fake",
        secure_cookie=False,
        run_inline=True,
    )
    c = TestClient(create_portal(settings), follow_redirects=False)
    if persona:
        assert c.get(f"/login?persona={persona}").status_code == 303
    return c


def _csrf(c: TestClient) -> str:
    return str(c.get("/api/v1/me").json()["csrf"])


# --- 1. Action digests, expiry and gate.stale (G1) ---------------------------------------------


def test_action_digests_are_deterministic_and_sensitive() -> None:
    d1 = mr_digest("o/r", "1", "a" * 40)
    assert d1 == mr_digest("o/r", "1", "a" * 40)
    assert d1.startswith("sha256:")
    assert d1 != mr_digest("o/r", "1", "b" * 40)
    assert d1 != mr_digest("o/r", "2", "a" * 40)
    assert spec_digest("# Spec v1\n") != spec_digest("# Spec v2\n")
    assert commit_digest("a" * 40) != commit_digest("b" * 40)


def test_check_approval_freshness_detects_expiry_and_staleness() -> None:
    gate = GateRecord(
        gate_id="g1",
        run_id="r1",
        step_id="__merge",
        type="human",
        role="developer",
        status="approved",
        requested_at="2026-12-09T10:00:00Z",
        action_digest=mr_digest("o/r", "1", "a" * 40),
        expires_at="2026-12-10T10:00:00Z",
    )
    assert check_approval_freshness(
        gate, mr_digest("o/r", "1", "a" * 40), "2026-12-09T12:00:00Z"
    ) == (
        True,
        None,
    )
    assert check_approval_freshness(
        gate, mr_digest("o/r", "1", "b" * 40), "2026-12-09T12:00:00Z"
    ) == (
        False,
        "gate.stale",
    )
    assert check_approval_freshness(
        gate, mr_digest("o/r", "1", "a" * 40), "2026-12-11T10:00:00Z"
    ) == (
        False,
        "gate.expired",
    )


def test_stale_mr_commit_and_expired_approval_invalidate_merge_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G0 criterion: an approved merge whose MR receives a new commit is refused (gate.stale)."""
    from tests.test_parcours_c import _minimal_pipeline_repo, _sync_fake_repo_branch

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
    floor = OrgFloor(approval_ttl_seconds=3600)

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
            org_floor=floor,
        )
        create_run(ctx, "g0-stale")
        execute(ctx, "g0-stale")
        decide_gate(store, "gate_g0-stale_requirements", "approved", "po", {"product_owner"}, None)
        out = execute(ctx, "g0-stale")
        gid = merge_gate_id_for("g0-stale")
        assert out.code == Exit.WAITING and out.gates == (gid,)
        g_open = store.get_gate(gid)
        assert g_open.action_digest and g_open.action_digest.startswith("sha256:")
        assert g_open.expires_at == "2026-12-09T11:00:00Z"

        # 1. Human approves the merge gate, then a new commit lands on the MR before merge.
        decide_gate(store, gid, "approved", "dev", {"developer"}, "looks good")
        new_sha = "c" * 40
        fake_repo.branches["asac/g0-stale"] = new_sha
        stale_out = execute(ctx, "g0-stale")
        assert stale_out.code == Exit.WAITING and "gate.stale" in stale_out.message
        assert forge.get_change_request("1").state == "open"  # NOT merged!
        g_after = store.get_gate(gid)
        assert g_after.status == "pending" and g_after.subject == new_sha
        assert g_after.action_digest == mr_digest("o/r", "1", new_sha)
        assert any(a.action == "gate.stale" for a in store.audit("g0-stale"))

        # 2. Human re-approves for new_sha, THEN the approval expires before resume.
        decide_gate(
            store,
            gid,
            "approved",
            "dev",
            {"developer"},
            "re-approved",
            expected_digest=g_after.action_digest,
        )
        monkeypatch.setenv("ASAC_FIXED_TIME", "2026-12-09T12:30:00Z")
        exp_out = execute(ctx, "g0-stale")
        assert exp_out.code == Exit.WAITING and "gate.expired" in exp_out.message
        assert store.get_gate(gid).status == "pending"
        assert forge.get_change_request("1").state == "open"

        # 3. Fresh re-approval within TTL merges cleanly.
        decide_gate(store, gid, "approved", "dev", {"developer"}, "final approval")
        done = execute(ctx, "g0-stale")
        assert done.code == Exit.COMPLETED
        assert forge.get_change_request("1").state == "merged"


def test_spec_modification_after_approval_triggers_gate_stale(
    sandbox_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-12-09T10:00:00Z")
    monkeypatch.setenv("ASAC_ISOLATE", "1")
    monkeypatch.setenv("ASAC_STATE_DIR", str(tmp_path / "state"))
    init_git(sandbox_project)

    manifest = load_manifest(sandbox_project / "asac.yaml")
    with open_store(sandbox_project / "asac.yaml") as store:
        ctx = make_context(
            manifest, "feature", store, sandbox_project, "fake", org_floor=OrgFloor()
        )
        create_run(ctx, "spec-1")
        wt = RunState(store.audit("spec-1")).workspace
        assert wt is not None
        (wt / "SPEC.md").write_text("# Spec v1\n", encoding="utf-8")
        out = execute(ctx, "spec-1")
        gid = "gate_spec-1_requirements"
        assert out.code == Exit.WAITING
        assert store.get_gate(gid).action_digest == spec_digest("# Spec v1\n")

        # Approving with the wrong expected_digest raises GateError (gate.stale).
        with pytest.raises(GateError, match="gate.stale"):
            decide_gate(
                store,
                gid,
                "approved",
                "po",
                {"product_owner"},
                None,
                expected_digest=spec_digest("# Other\n"),
            )

        decide_gate(store, gid, "approved", "po", {"product_owner"}, None)
        # Someone tampers with SPEC.md before resume!
        (wt / "SPEC.md").write_text("# Spec v2 (modified after PO approval)\n", encoding="utf-8")
        resumed = execute(ctx, "spec-1")
        assert resumed.code == Exit.WAITING and "gate.stale" in resumed.message
        assert store.get_gate(gid).status == "pending"
        assert store.get_gate(gid).action_digest == spec_digest(
            "# Spec v2 (modified after PO approval)\n"
        )


# --- 2. Org floor, project profile and context escalation (G11) --------------------------------


def test_org_floor_cannot_be_relaxed_and_context_escalates() -> None:
    floor = OrgFloor(
        mandatory_gates=frozenset({"pr_merge"}),
        sensitive_paths=("deploy/", "auth/", "**/migrations/**"),
        max_auto_diff_lines=400,
    )
    weak = ProjectGateProfile(modes={"pr_merge": "auto", "spec": "auto"}, max_auto_diff_lines=900)
    violations = validate_project_profile(floor, weak)
    assert len(violations) == 2
    assert any("pr_merge" in v for v in violations)
    assert any("max_auto_diff_lines" in v for v in violations)

    # Even if forced through effective_mode, the floor wins (G11).
    eff_merge = effective_mode("pr_merge", floor, weak)
    assert eff_merge.mode == "approval_required"
    assert any("org floor" in r for r in eff_merge.reasons)

    # A project CAN tighten a gate to disabled.
    strict = ProjectGateProfile(modes={"pr_merge": "disabled", "spec": "auto"})
    assert validate_project_profile(floor, strict) == []
    assert effective_mode("pr_merge", floor, strict).mode == "disabled"

    # Sensitive paths & diff size escalate `auto` -> `approval_required`.
    assert effective_mode("spec", floor, strict, RunContext(("src/app.py",), 120)).mode == "auto"
    esc_path = effective_mode(
        "spec", floor, strict, RunContext(("services/db/migrations/002.sql",), 10)
    )
    assert esc_path.mode == "approval_required" and any("migrations" in r for r in esc_path.reasons)
    esc_auth = effective_mode("spec", floor, strict, RunContext(("auth/jwt.py",), 5))
    assert esc_auth.mode == "approval_required" and any("auth/" in r for r in esc_auth.reasons)
    esc_size = effective_mode("spec", floor, strict, RunContext(("src/app.py",), 401))
    assert esc_size.mode == "approval_required" and any("401" in r for r in esc_size.reasons)


# --- 3. Automated gates (MOTEUR § 7.5c) --------------------------------------------------------


def test_automated_gate_approves_with_policy_actor_or_escalates_to_human(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-12-09T10:00:00Z")
    monkeypatch.setenv("ASAC_ISOLATE", "0")
    monkeypatch.setenv("ASAC_STATE_DIR", str(tmp_path / "state"))

    proj = tmp_path / "auto-proj"
    (proj / ".asac" / "skills").mkdir(parents=True)
    (proj / ".asac" / "skills" / "s.md").write_text("Write code.\n", encoding="utf-8")
    (proj / "asac.yaml").write_text(
        """asac:
  spec: "0.4"
  workspace: auto-svc
providers:
  llm: { source: asac/claude, version: "~> 1.0", config: {} }
capabilities:
  build: { description: Build, evidence: [tests_green] }
evidenceTypes:
  tests_green: { description: Unit tests pass }
skills:
  s: { ref: .asac/skills/s.md, fulfils: build }
agents:
  dev: { skill: s, provider: llm, harness: claude-code }
pipelines:
  ci:
    description: Auto-gated step
    steps:
      check:
        capability: build
        agent: dev
        mode: assist
        producesEvidence: [tests_green]
        gate: { type: automated, role: qa }
""",
        encoding="utf-8",
    )
    manifest = load_manifest(proj / "asac.yaml")

    # Case A: allowed by floor + clean diff -> approved automatically with actor policy:automated.
    with open_store(proj / "asac.yaml") as store:
        ctx = make_context(
            manifest,
            "ci",
            store,
            proj,
            "fake",
            org_floor=OrgFloor(),
            run_context=RunContext(("src/calc.py",), 40),
        )
        create_run(ctx, "auto-ok")
        out = execute(ctx, "auto-ok")
        assert out.code == Exit.COMPLETED
        gate = store.get_gate("gate_auto-ok_check")
        assert gate.status == "approved" and gate.decided_by == "policy:automated"
        approved_events = [a for a in store.audit("auto-ok") if a.action == "gate.approved"]
        assert approved_events and approved_events[0].actor == "policy:automated"
        assert "tests_green" in approved_events[0].detail

    # Case B: sensitive path touched -> escalates to human (never silently passes or fails).
    with open_store(proj / "asac.yaml") as store:
        ctx = make_context(
            manifest,
            "ci",
            store,
            proj,
            "fake",
            org_floor=OrgFloor(),
            run_context=RunContext(("auth/oauth.py",), 15),
        )
        create_run(ctx, "auto-esc")
        out = execute(ctx, "auto-esc")
        assert out.code == Exit.WAITING
        gate = store.get_gate("gate_auto-esc_check")
        assert gate.type == "human" and gate.status == "pending"
        assert any(a.action == "gate.escalated" for a in store.audit("auto-esc"))

    # Case C: missing evidence in unit evaluation -> escalates to human (G4).
    res = evaluate_automated_gate(
        transition="check",
        required_evidence=("tests_green", "sast_clean"),
        present_evidence={"tests_green"},
        policy_name="qa",
        floor=OrgFloor(),
    )
    assert res.outcome == "escalate_human" and "sast_clean" in res.reasons[0]


# --- 4. Separation of duties, service-account refusal (G12) & Portal G0 API --------------------


def test_service_accounts_and_sod_enforced_in_engine_and_portal(
    sandbox_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G0 criteria: service tokens refused & audited; project cannot weaken floor; four-eyes."""
    monkeypatch.setenv("ASAC_ENV", "dev")
    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-12-09T10:00:00Z")
    monkeypatch.setenv("ASAC_STATE_DIR", str(tmp_path / "state"))

    # Unit checks for G12 / G6 and default sod.rego presence.
    assert is_service_actor("svc:nightly", {"developer"})
    assert is_service_actor("Alice", {"developer", "service_account"})
    assert is_service_actor("Alice", {"developer"}, actor_type="service")
    assert not is_service_actor("Alice (alice-sub)", {"developer"})
    ok, reason = check_human_decision(
        "Alice (alice-sub)", {"developer"}, run_initiator="Alice (alice-sub)", four_eyes=True
    )
    assert not ok and reason and "four-eyes" in reason
    sod_rego = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "asac"
        / "governance"
        / "policies"
        / "sod.rego"
    )
    assert sod_rego.is_file() and "package asac.governance.sod" in sod_rego.read_text()

    # Portal integration: org floor, project governance, service token refusal, four-eyes.
    root = tmp_path / "org"
    shutil.copytree(sandbox_project, root / "payments")
    init_git(root / "payments")
    org_yaml = root / "portal-seed.yaml"
    org_yaml.write_text(
        """organization: Acme
org_roles: [auditor]
projects:
  - id: payments
    name: Payments
    manifest: payments/asac.yaml
    access: [team]
""",
        encoding="utf-8",
    )

    portal = _portal_client(org_yaml, "admin")
    admin_csrf = _csrf(portal)

    # Admin reads & updates org floor (enables four_eyes_default=True).
    floor_get = portal.get("/api/v1/governance/floor")
    assert floor_get.status_code == 200 and "pr_merge" in floor_get.json()["mandatory_gates"]
    floor_put = portal.put(
        "/api/v1/governance/floor",
        json={
            "tenant_id": "default",
            "mandatory_gates": ["pr_merge"],
            "sensitive_paths": ["deploy/", "auth/", "policy/", "**/migrations/**"],
            "max_auto_diff_lines": 300,
            "four_eyes_default": True,
            "approval_ttl_seconds": 3600,
        },
        headers={"X-CSRF-Token": admin_csrf},
    )
    assert floor_put.status_code == 200 and floor_put.json()["max_auto_diff_lines"] == 300

    # Non-admin cannot update org floor (403).
    assert portal.get("/login?persona=owner").status_code == 303
    owner_csrf = _csrf(portal)
    assert (
        portal.put(
            "/api/v1/governance/floor",
            json=floor_put.json(),
            headers={"X-CSRF-Token": owner_csrf},
        ).status_code
        == 403
    )

    # Project owner tries to weaken pr_merge to `auto` -> HTTP 422 refused!
    weaken = portal.put(
        "/api/v1/projects/payments/governance",
        json={"modes": {"pr_merge": "auto"}, "four_eyes": False},
        headers={"X-CSRF-Token": owner_csrf},
    )
    assert weaken.status_code == 422 and "pr_merge" in weaken.json()["detail"]

    # Project owner tightens `spec` to `approval_required` -> HTTP 200 & effective modes returned.
    tighten = portal.put(
        "/api/v1/projects/payments/governance",
        json={
            "modes": {"spec": "approval_required"},
            "four_eyes": True,
            "max_auto_diff_lines": 200,
        },
        headers={"X-CSRF-Token": owner_csrf},
    )
    assert tighten.status_code == 200
    eff_by_t = {e["transition"]: e for e in tighten.json()["effective"]}
    assert eff_by_t["pr_merge"]["mode"] == "approval_required"
    assert eff_by_t["pr_merge"]["four_eyes"] is True

    # Start a run as Alice PO (reaches requirements gate).
    assert portal.get("/login?persona=po").status_code == 303
    po_csrf = _csrf(portal)
    started = portal.post(
        "/api/v1/projects/payments/runs",
        json={"pipeline": "feature"},
        headers={"X-CSRF-Token": po_csrf},
    )
    assert started.status_code == 202, started.text
    rid = started.json()["run_id"]
    gid = f"gate_{rid}_requirements"

    # 1. Bearer service token attempting a gate decision -> 403 & audited gate.denied (G12).
    bearer_denied = portal.post(
        f"/api/v1/projects/payments/gates/{gid}/decision",
        json={"decision": "approve", "comment": "bot approve"},
        headers={"Authorization": "Bearer asac_svc_token_123"},
    )
    assert bearer_denied.status_code == 403
    with open_store(root / "payments/asac.yaml", "payments") as st:
        assert any(a.action == "gate.denied" and a.actor == "service:bearer" for a in st.audit(rid))

    # 2. Service-account session attempting a gate decision -> 403 & audited gate.denied (G12).
    assert portal.get("/login?persona=svc").status_code == 303
    svc_csrf = _csrf(portal)
    svc_denied = portal.post(
        f"/api/v1/projects/payments/gates/{gid}/decision",
        json={"decision": "approve", "comment": "ci approve"},
        headers={"X-CSRF-Token": svc_csrf},
    )
    assert svc_denied.status_code == 403
    with open_store(root / "payments/asac.yaml", "payments") as st:
        assert any(a.action == "gate.denied" and "svc:ci-bot" in a.actor for a in st.audit(rid))

    # 3. Four-eyes: Alice PO started the run, so Alice cannot approve the gate herself (403).
    assert portal.get("/login?persona=po").status_code == 303
    po_csrf = _csrf(portal)
    self_denied = portal.post(
        f"/api/v1/projects/payments/gates/{gid}/decision",
        json={"decision": "approve", "comment": "self approve"},
        headers={"X-CSRF-Token": po_csrf},
    )
    assert self_denied.status_code == 403 and "four-eyes" in self_denied.json()["detail"]

    # 4. A second human (Bob Dev, holding product_owner) CAN approve it!
    assert portal.get("/login?persona=dev2").status_code == 303
    dev2_csrf = _csrf(portal)
    ok_dec = portal.post(
        f"/api/v1/projects/payments/gates/{gid}/decision",
        json={"decision": "approve", "comment": "second pair of eyes"},
        headers={"X-CSRF-Token": dev2_csrf},
    )
    assert ok_dec.status_code == 200, ok_dec.text
    assert ok_dec.json()["gate"]["status"] == "approved"


def test_decide_gate_rejects_service_account_directly(sandbox_project: Path) -> None:
    manifest = load_manifest(sandbox_project / "asac.yaml")
    with open_store(sandbox_project / "asac.yaml") as store:
        ctx = make_context(manifest, "feature", store, sandbox_project, "fake")
        create_run(ctx, "g12-direct")
        execute(ctx, "g12-direct")
        with pytest.raises(Forbidden, match="G12"):
            decide_gate(
                store,
                "gate_g12-direct_requirements",
                "approved",
                "svc:automation",
                {"product_owner"},
                None,
            )
