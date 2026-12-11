"""Tests for conversational SDD (D1-D5), unified Inbox escalations (D4), and Day-0->Day-N (D6)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from asac.adapters.sdd_memory_sqlite import MemoryProposal, SpecMessage, SpecQuestion, SpecSession
from asac.engine.sdd_griller import (
    GrillMode,
    GrillQuestionDraft,
    GrillTurnResult,
    ResolvedQuestionDraft,
    build_grill_prompt,
)
from asac.loader.load import load_manifest
from asac.portal.app import PortalSettings, create_app
from asac.portal.oidc import Identity
from asac.templates.render import render_template
from asac.validate.checks import Severity, validate
from tests.seed import seed_single

PERSONAS = {
    "admin": Identity("adm-sub", "Admin", frozenset({"admin", "tech_lead", "product_owner"})),
    "po": Identity("po-sub", "Product Owner", frozenset({"product_owner"})),
    "tl": Identity("tl-sub", "Tech Lead", frozenset({"tech_lead", "developer"})),
}


class _ConversationalGriller:
    """Stub implementing D1 (1-by-1), D2 (async escalation), D3 (chat resolve/debate), D5."""

    def __init__(self) -> None:
        self.modes: list[str] = []

    def run_turn(
        self,
        *,
        project_root: Path,
        manifest: Any,
        vars_values: dict[str, Any],
        session: SpecSession,
        messages: list[SpecMessage],
        questions: list[SpecQuestion],
        approved_memory: list[MemoryProposal],
        user_message: str,
        is_initial: bool = False,
        grill_mode: GrillMode = "grill",
    ) -> GrillTurnResult:
        del project_root, manifest, vars_values, session, messages, approved_memory
        self.modes.append(grill_mode)
        if grill_mode == "challenge":
            return GrillTurnResult(
                reply="Red-team challenge: found an unaddressed currency edge case.",
                questions=(
                    GrillQuestionDraft(
                        code="Q3",
                        title="Non-EUR currency handling",
                        body="Should USD amounts use the same 2-decimal rounding?",
                        owner_role="product_owner",
                        recommendation="Support EUR only in v1; reject others with ValueError.",
                    ),
                ),
                cost_usd=0.004,
                tokens=400,
                provider="anthropic",
                mode="live_api",
            )
        if is_initial:
            # D1: exactly 1 question at a time
            return GrillTurnResult(
                reply="Let's start with the technical rounding contract.",
                questions=(
                    GrillQuestionDraft(
                        code="Q1",
                        title="VAT rounding layer",
                        body="Should VAT be rounded per line or on the subtotal?",
                        owner_role="tech_lead",
                        recommendation="Round once on the subtotal.",
                    ),
                ),
                cost_usd=0.005,
                tokens=500,
                provider="anthropic",
                mode="live_api",
            )
        if "escalated asynchronously" in user_message:
            # D2: skip escalated Q1 and ask independent business question Q2 for PO
            return GrillTurnResult(
                reply="Got it, Q1 is with the Tech Lead. Next business question:",
                questions=(
                    GrillQuestionDraft(
                        code="Q2",
                        title="Maximum discount cap",
                        body="What is the maximum allowed discount percentage?",
                        owner_role="product_owner",
                        recommendation="Cap at 50%.",
                    ),
                ),
                cost_usd=0.004,
                tokens=400,
                provider="anthropic",
                mode="live_api",
            )
        if "[challenge]" in user_message:
            # D3: user is challenging -> debate without closing Q2
            return GrillTurnResult(
                reply="Fair challenge! We can allow up to 80% for VIP tiers if you prefer.",
                questions=(),
                resolved_questions=(),
                cost_usd=0.003,
                tokens=300,
                provider="anthropic",
                mode="live_api",
            )
        if "cap at 80%" in user_message.lower():
            # D3: clear decision in chat -> auto-resolve Q2 attributed to human
            return GrillTurnResult(
                reply="Understood, I updated SPEC.md with the 80% cap.",
                questions=(),
                resolved_questions=(ResolvedQuestionDraft(code="Q2", decision="Cap at 80%."),),
                cost_usd=0.003,
                tokens=300,
                provider="anthropic",
                mode="live_api",
            )
        return GrillTurnResult(
            reply="All open branches checked.",
            questions=(),
            cost_usd=0.002,
            tokens=200,
            provider="anthropic",
            mode="live_api",
        )


def test_conversational_sdd_d1_to_d5_and_unified_inbox_rbac(
    sandbox_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAC_ENV", "dev")
    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-12-11T12:00:00Z")
    griller = _ConversationalGriller()
    settings = PortalSettings(
        data_dir=seed_single(tmp_path / "portal-data", sandbox_project / "asac.yaml"),
        dev_personas=PERSONAS,
        harness="fake",
        secure_cookie=False,
        spec_griller=griller,
    )
    client = TestClient(create_app(settings), follow_redirects=False)

    # 1. PO starts session -> D1: 1 question inline anchored via message_seq
    assert client.get("/login?persona=po").status_code == 303
    po_csrf = client.get("/api/v1/me").json()["csrf"]
    created = client.post(
        "/api/v1/projects/default/specs",
        json={"title": "Tiered discounts", "request": "Add tiered discounts"},
        headers={"X-CSRF-Token": po_csrf},
    )
    assert created.status_code == 201, created.text
    d1 = created.json()
    spec_id = d1["session"]["spec_id"]
    assert len(d1["questions"]) == 1
    q1 = d1["questions"][0]
    assert q1["code"] == "Q1" and q1["message_seq"] is not None

    # 2. D2: PO escalates Q1 to tech_lead with continue_grill=True -> AI asks Q2 immediately!
    esc = client.post(
        f"/api/v1/projects/default/specs/{spec_id}/questions/{q1['question_id']}/escalate",
        json={"target_role": "tech_lead", "continue_grill": True},
        headers={"X-CSRF-Token": po_csrf},
    )
    assert esc.status_code == 200, esc.text
    d2 = esc.json()
    assert d2["session"]["status"] == "needs_dev"
    assert [q["code"] for q in d2["questions"]] == ["Q1", "Q2"]
    assert d2["questions"][0]["escalated_by"] == "Product Owner (po-sub)"

    # 3. D4: Unified Inbox (/api/v1/decisions) shows Q1 for Tech Lead, NOT mine=true for PO
    po_mine = client.get("/api/v1/decisions?mine=true").json()
    assert not any(i["kind"] == "spec_escalation" for i in po_mine)
    po_all = client.get("/api/v1/decisions").json()
    assert any(
        i["kind"] == "spec_escalation" and i["question_code"] == "Q1" and i["can_decide"] is False
        for i in po_all
    )

    # D4 Strict RBAC: PO cannot resolve Q1 escalated to tech_lead -> 403
    po_resolve_esc = client.post(
        f"/api/v1/projects/default/specs/{spec_id}/questions/{q1['question_id']}/resolve",
        json={"decision": "PO override"},
        headers={"X-CSRF-Token": po_csrf},
    )
    assert po_resolve_esc.status_code == 403

    # 4. D3: PO challenges Q2 in chat -> debate without closing Q2; then decides -> auto-resolved!
    ch = client.post(
        f"/api/v1/projects/default/specs/{spec_id}/messages",
        json={"content": "@Q2 [challenge]: why 50% instead of 80%?"},
        headers={"X-CSRF-Token": po_csrf},
    )
    assert ch.status_code == 200
    assert next(q for q in ch.json()["questions"] if q["code"] == "Q2")["status"] == "open"

    res_chat = client.post(
        f"/api/v1/projects/default/specs/{spec_id}/messages",
        json={"content": "Okay let's cap at 80%."},
        headers={"X-CSRF-Token": po_csrf},
    )
    assert res_chat.status_code == 200
    q2_after = next(q for q in res_chat.json()["questions"] if q["code"] == "Q2")
    assert q2_after["status"] == "resolved"
    assert q2_after["decision"] == "Cap at 80%."
    assert q2_after["decided_by"] == "Product Owner (po-sub)"

    # 5. D4: Tech Lead logs in -> sees Q1 in Inbox (mine=true) and resolves it -> spec becomes ready
    assert client.get("/login?persona=tl").status_code == 303
    tl_csrf = client.get("/api/v1/me").json()["csrf"]
    tl_mine = client.get("/api/v1/decisions?mine=true").json()
    assert any(
        i["kind"] == "spec_escalation" and i["question_code"] == "Q1" and i["can_decide"] is True
        for i in tl_mine
    )
    tl_res = client.post(
        f"/api/v1/projects/default/specs/{spec_id}/questions/{q1['question_id']}/resolve",
        json={"decision": "Round once on subtotal"},
        headers={"X-CSRF-Token": tl_csrf},
    )
    assert tl_res.status_code == 200
    ready_sess = tl_res.json()["session"]
    assert ready_sess["status"] == "ready"
    orig_digest = ready_sess["spec_sha256"]
    assert orig_digest and orig_digest.startswith("sha256:")
    # Escalation disappears from TL's Inbox once resolved
    assert not any(
        i["kind"] == "spec_escalation" for i in client.get("/api/v1/decisions?mine=true").json()
    )

    # 6. D5: Direct SPEC.md edit recomputes sha256; Red-team challenge & Reopen invalidate digest
    edited = client.put(
        f"/api/v1/projects/default/specs/{spec_id}/documents",
        json={"spec_md": "# Tiered discounts\n\n## Acceptance criteria\n- Edited manually\n"},
        headers={"X-CSRF-Token": tl_csrf},
    )
    assert edited.status_code == 200
    new_digest = edited.json()["session"]["spec_sha256"]
    assert new_digest and new_digest != orig_digest

    # Red-team challenge surfaces Q3 -> ready transitions back to grilling & sha256 becomes None
    redteam = client.post(
        f"/api/v1/projects/default/specs/{spec_id}/grill",
        json={"mode": "challenge"},
        headers={"X-CSRF-Token": tl_csrf},
    )
    assert redteam.status_code == 200
    assert redteam.json()["session"]["status"] == "grilling"
    assert redteam.json()["session"]["spec_sha256"] is None
    assert "challenge" in griller.modes

    # Resolve Q3 -> ready again, then Reopen Q1 -> grilling & sha256 None
    q3 = next(q for q in redteam.json()["questions"] if q["code"] == "Q3")
    r3 = client.post(
        f"/api/v1/projects/default/specs/{spec_id}/questions/{q3['question_id']}/resolve",
        json={"decision": "EUR only in v1"},
        headers={"X-CSRF-Token": tl_csrf},
    )
    assert r3.json()["session"]["status"] == "ready"

    reopened = client.post(
        f"/api/v1/projects/default/specs/{spec_id}/questions/{q1['question_id']}/reopen",
        headers={"X-CSRF-Token": tl_csrf},
    )
    assert reopened.status_code == 200
    assert reopened.json()["session"]["status"] == "grilling"
    assert reopened.json()["session"]["spec_sha256"] is None


def test_day0_bootstrap_template_includes_day_n_pipelines_and_docker_delegate_mode(
    sandbox_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Shipped bootstrap template validates cleanly with 3 pipelines (D6)
    tpl_dir = tmp_path / "tpl-check"
    for rel, content in render_template("bootstrap", "demo-day0").items():
        dest = tpl_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
        if rel.endswith(".sh"):
            dest.chmod(dest.stat().st_mode | 0o111)
    manifest = load_manifest(tpl_dir / "asac.yaml")
    errors = [i for i in validate(manifest, tpl_dir) if i.severity is Severity.ERROR]
    assert errors == []
    assert set(manifest.pipelines) == {"bootstrap", "feature", "bugfix-tdd"}
    assert manifest.agents["analyst"].skill_list() == ["grill-me", "write-a-prd", "vertical-slice"]

    # 2. Portal with enqueue_runs=True + execution_mode="auto" scaffolds delegate/docker steps (D6)
    monkeypatch.setenv("ASAC_ENV", "dev")
    state_dir = tmp_path / "shared-state"
    monkeypatch.setenv("ASAC_STATE_DIR", str(state_dir))
    settings = PortalSettings(
        data_dir=seed_single(tmp_path / "portal-data", sandbox_project / "asac.yaml"),
        dev_personas=PERSONAS,
        harness="fake",
        secure_cookie=False,
        enqueue_runs=True,
    )
    client = TestClient(create_app(settings), follow_redirects=False)
    assert client.get("/login?persona=admin").status_code == 303
    csrf = client.get("/api/v1/me").json()["csrf"]

    ob = client.post(
        "/api/v1/projects/onboard",
        json={
            "mode": "create",
            "id": "demo-day0",
            "name": "Demo Day0",
            "target_dir": "",
            "template": "bootstrap",
            "execution_mode": "auto",
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert ob.status_code == 201, ob.text
    created_manifest = load_manifest(state_dir / "projects" / "demo-day0" / "asac.yaml")
    assert set(created_manifest.pipelines) == {"bootstrap", "feature", "bugfix-tdd"}
    for pname in ("bootstrap", "feature", "bugfix-tdd"):
        for step in created_manifest.pipelines[pname].steps.values():
            assert step.mode == "delegate"
            assert step.execution is not None and step.execution.runner == "docker"
    assert (state_dir / "projects" / "demo-day0" / "asac.vars.yaml").is_file()

    # /config exposes all 3 pipelines and bootstrap_completed=False initially
    cfg = client.get("/api/v1/projects/demo-day0/config").json()
    assert set(cfg["pipelines"]) == {"bootstrap", "feature", "bugfix-tdd"}
    assert cfg["bootstrap_completed"] is False

    # 3. Onboarding with a GitHub repo URL auto-configures deliver=true + forge vars + git remote
    ob_gh = client.post(
        "/api/v1/projects/onboard",
        json={
            "mode": "create",
            "id": "demo-gh",
            "name": "Demo GitHub",
            "target_dir": "",
            "repo": "https://github.com/acme/demo-gh",
            "template": "bootstrap",
            "execution_mode": "auto",
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert ob_gh.status_code == 201, ob_gh.text
    vars_txt = (state_dir / "projects" / "demo-gh" / "asac.vars.yaml").read_text(encoding="utf-8")
    assert "deliver: true" in vars_txt
    assert "forge_kind: github" in vars_txt
    assert "forge_repo: acme/demo-gh" in vars_txt
    assert "forge_token: ${vault.forge_token}" in vars_txt


def test_delivery_initializes_empty_remote_base_branch_and_run_detail_surfaces_delivery_note(
    sandbox_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from asac.engine.apply import Context, Exit, create_run
    from asac.engine.delivery import advance_delivery
    from asac.engine.runtime import open_store
    from asac.ports.forge import Author, Capabilities, ChangeRequest
    from asac.ports.forge import NotFound as ForgeNotFound

    pushed: list[str] = []

    class EmptyRemoteForge:
        repo = "acme/day0-empty"

        def capabilities(self) -> Capabilities:
            return Capabilities(change_requests=True, members=False, webhooks=False)

        def default_branch(self) -> str:
            return "main"

        def head(self, branch: str) -> str:
            if branch == "main" and "main" not in pushed:
                raise ForgeNotFound("empty remote repo")
            return "a" * 40

        def push_branch(self, repo_dir: Path, branch: str) -> str:
            pushed.append(branch)
            return "a" * 40 if branch == "main" else "b" * 40

        def open_change_request(
            self, source: str, target: str, title: str, body: str
        ) -> ChangeRequest:
            assert "main" in pushed, "empty remote base branch must be pushed before opening PR"
            return ChangeRequest(
                "1",
                "https://github.com/acme/day0-empty/pull/1",
                source,
                target,
                "open",
                Author("asac", "ASAC"),
            )

    manifest = load_manifest(sandbox_project / "asac.yaml")
    with open_store(sandbox_project) as store:
        ctx = Context(
            manifest=manifest,
            pipeline_name="feature",
            store=store,
            harness_for=lambda _a, _r="": None,  # type: ignore[arg-type, return-value]
            root=sandbox_project,
            forge=EmptyRemoteForge(),  # type: ignore[arg-type]
            deliver=True,
        )
        create_run(ctx, "run_day0_empty")
        store.append_audit(
            "run_day0_empty",
            "cli",
            "workspace.created",
            "2026-12-11T12:00:00Z",
            detail=f"branch=asac/run_day0_empty base={'a' * 40} path={sandbox_project}",
        )
        out = advance_delivery(ctx, "run_day0_empty")
        assert out.code == Exit.WAITING
        assert pushed == ["asac/run_day0_empty", "main"]

    # Portal RunDetail exposes branch + delivery_note when completed without remote PR
    monkeypatch.setenv("ASAC_ENV", "dev")
    settings = PortalSettings(
        data_dir=seed_single(tmp_path / "portal-note", sandbox_project / "asac.yaml"),
        dev_personas=PERSONAS,
        harness="fake",
        secure_cookie=False,
        enqueue_runs=True,
    )
    client = TestClient(create_app(settings), follow_redirects=False)
    assert client.get("/login?persona=tl").status_code == 303
    with open_store(sandbox_project, "default") as store:
        ctx2 = Context(
            manifest=manifest,
            pipeline_name="feature",
            store=store,
            harness_for=lambda _a, _r="": None,  # type: ignore[arg-type, return-value]
            root=sandbox_project,
        )
        create_run(ctx2, "run_local_done")
        store.append_audit(
            "run_local_done",
            "cli",
            "workspace.created",
            "2026-12-11T12:00:00Z",
            detail=f"branch=asac/run_local_done base={'a' * 40} path={sandbox_project}",
        )
        store.set_run_status("run_local_done", "completed")
    detail = client.get("/api/v1/projects/default/runs/run_local_done").json()
    assert detail["branch"] == "asac/run_local_done"
    assert detail["delivery_note"] and "forge_kind" in detail["delivery_note"]
    # All declared pipeline steps appear upfront (including unstarted steps as pending)
    step_ids = [s["id"] for s in detail["run"]["steps"]]
    assert step_ids == list(manifest.pipelines["feature"].steps.keys()) or set(step_ids) == set(
        manifest.pipelines["feature"].steps.keys()
    )
    assert all(s["status"] == "pending" for s in detail["run"]["steps"])

    # When forge + deliver (via vars or ASAC_DELIVER=1) are configured, __merge appears upfront too
    (sandbox_project / "asac.vars.yaml").write_text(
        "tool: claude-code\nforge_kind: github\nforge_repo: acme/payments\ndeliver: true\n",
        encoding="utf-8",
    )
    with open_store(sandbox_project, "default") as store:
        ctx3 = Context(
            manifest=manifest,
            pipeline_name="feature",
            store=store,
            harness_for=lambda _a, _r="": None,  # type: ignore[arg-type, return-value]
            root=sandbox_project,
        )
        create_run(ctx3, "run_with_merge_upfront")
    running_detail = client.get("/api/v1/projects/default/runs/run_with_merge_upfront").json()
    upfront_ids = [s["id"] for s in running_detail["run"]["steps"]]
    assert upfront_ids[-1] == "__merge"
    assert running_detail["run"]["steps"][-1]["status"] == "pending"


def test_build_grill_prompt_switches_between_socratic_and_redteam_challenge(
    tmp_path: Path,
) -> None:
    session = SpecSession(
        spec_id="s1",
        project_id="p1",
        source_ref=None,
        title="Demo",
        spec_level=3,
        active_skills=("grill-me",),
        status="ready",
        spec_sha256="sha256:abc",
        intent_md="# Intent",
        spec_md="# Spec",
        plan_md="# Plan",
        run_id=None,
        cost_usd=0.0,
        created_by="PO",
        created_at="2026-12-11T12:00:00Z",
        updated_at="2026-12-11T12:00:00Z",
    )
    p_grill = build_grill_prompt(
        project_root=tmp_path,
        session=session,
        messages=[],
        questions=[],
        approved_memory=[],
        user_message="Hi",
        include_repo_snapshot=False,
        grill_mode="grill",
    )
    assert "AT MOST ONE new question" in p_grill
    assert "resolved_questions" in p_grill

    p_chal = build_grill_prompt(
        project_root=tmp_path,
        session=session,
        messages=[],
        questions=[],
        approved_memory=[],
        user_message="Challenge",
        include_repo_snapshot=False,
        grill_mode="challenge",
    )
    assert "RED-TEAM CHALLENGE" in p_chal
