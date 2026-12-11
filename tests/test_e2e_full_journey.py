"""Cross-phase End-to-End journey tests validating all roadmap hypotheses (P0 -> P5).

Test 1 chains P2 (Day-0 Onboard under /project:ro) -> P2 bis (L9 Memory + Live Spec Studio) ->
P1 (Dynamic multi-project worker draining queued run) -> P4 (Web<->CLI takeover & remote submit) ->
P3 (Multi-repo Product & Initiative waves / merge_after lock / export.yaml) -> P0 (FinOps /costs).

Test 2 validates Phase 5 L4 routing, G6 critic.distinct enforcement, and P8 verified spend from
``asac-llm-proxy`` directly inside ``engine.apply.execute()``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from asac.adapters import open_jobs, open_projects
from asac.adapters.sdd_memory_sqlite import MemoryProposal, SpecMessage, SpecQuestion, SpecSession
from asac.engine.apply import Exit, create_run, decide_gate, execute
from asac.engine.runtime import make_context, open_store
from asac.engine.sdd_griller import GrillQuestionDraft, GrillTurnResult
from asac.engine.worker import RunRequest, execute_run_request
from asac.loader.load import load_manifest
from asac.portal.app import PortalSettings, create_app
from asac.portal.oidc import Identity
from asac.proxy import ProxyLedger, create_proxy_app
from tests.seed import seed_single

PERSONAS = {
    "admin": Identity(
        "adm-sub", "Platform Admin", frozenset({"admin", "tech_lead", "developer", "product_owner"})
    ),
    "po": Identity("po-sub", "Product Owner", frozenset({"product_owner"})),
    "tl": Identity("tl-sub", "Tech Lead", frozenset({"tech_lead", "developer"})),
}


class _JourneySpecGriller:
    """Test double verifying L9 approved-only memory injection and multi-round SDD flow."""

    def __init__(self) -> None:
        self.seen_memories: list[list[str]] = []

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
        grill_mode: str = "grill",
    ) -> GrillTurnResult:
        del project_root, manifest, vars_values, session, messages, user_message
        self.seen_memories.append([m.title for m in approved_memory])
        if is_initial:
            return GrillTurnResult(
                reply="Round 1: inspected repository and approved memory.",
                questions=(
                    GrillQuestionDraft(
                        code="Q1",
                        title="Rounding boundary",
                        body="Apply discount before VAT?",
                        owner_role="product_owner",
                        recommendation="Apply discount on HT before VAT.",
                    ),
                    GrillQuestionDraft(
                        code="Q2",
                        title="API compatibility",
                        body="Keep quote_total() backwards compatible?",
                        owner_role="tech_lead",
                        recommendation="Keep existing signature with optional parameter.",
                    ),
                ),
                cost_usd=0.012,
                tokens=1200,
                provider="anthropic",
                mode="live_api",
            )
        return GrillTurnResult(
            reply="Round 2: incorporated clarification into SPEC.md.",
            questions=(),
            cost_usd=0.008,
            tokens=800,
            provider="anthropic",
            mode="live_api",
        )


def test_full_cross_phase_e2e_journey_p0_to_p4(
    sandbox_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAC_ENV", "dev")
    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-01-15T12:00:00Z")

    # Simulate Docker layout: read-only /project mount + shared writable ASAC_STATE_DIR
    shared_state = tmp_path / "state"
    shared_state.mkdir()
    monkeypatch.setenv("ASAC_STATE_DIR", str(shared_state))

    ro_project_mount = tmp_path / "ro-project"
    ro_project_mount.mkdir()
    ro_project_mount.chmod(0o555)

    data_dir = seed_single(tmp_path / "portal-data", sandbox_project / "asac.yaml")
    griller = _JourneySpecGriller()
    settings = PortalSettings(
        data_dir=data_dir,
        dev_personas=PERSONAS,
        harness="fake",
        secure_cookie=False,
        enqueue_runs=True,
        run_inline=True,
        spec_griller=griller,
    )
    client = TestClient(create_app(settings), follow_redirects=False)

    try:
        # ── 1. Phase 2: Day-0 Onboarding (422 on read-only mount, 201 on managed /state) ─────────
        assert client.get("/login?persona=admin").status_code == 303
        adm_csrf = client.get("/api/v1/me").json()["csrf"]

        ro_attempt = client.post(
            "/api/v1/projects/onboard",
            json={
                "mode": "create",
                "id": "blocked-ro",
                "name": "Blocked RO",
                "target_dir": str(ro_project_mount / "blocked-ro"),
                "template": "bootstrap",
            },
            headers={"X-CSRF-Token": adm_csrf},
        )
        assert ro_attempt.status_code == 422
        assert "cannot write to" in ro_attempt.text

        for pid, name, tpl in (
            ("billing-api", "Billing API", "sdd-feature"),
            ("checkout-web", "Checkout Web", "feature"),
        ):
            r = client.post(
                "/api/v1/projects/onboard",
                json={
                    "mode": "create",
                    "id": pid,
                    "name": name,
                    "target_dir": "",
                    "template": tpl,
                    "team": "commerce",
                },
                headers={"X-CSRF-Token": adm_csrf},
            )
            assert r.status_code == 201, r.text
            proj_dir = shared_state / "projects" / pid
            assert (proj_dir / "asac.yaml").is_file()
            assert (proj_dir / ".git").is_dir()

        # ── 2. Phase 2 bis: L9 Memory Governance (only approved reaches Spec Studio) ─────────────
        assert client.get("/login?persona=po").status_code == 303
        po_csrf = client.get("/api/v1/me").json()["csrf"]
        mem_app = client.post(
            "/api/v1/projects/billing-api/memory",
            json={"title": "HT before VAT", "body": "Always discount HT first."},
            headers={"X-CSRF-Token": po_csrf},
        ).json()["memory_id"]
        assert (
            client.post(
                f"/api/v1/memory/{mem_app}/approve", headers={"X-CSRF-Token": po_csrf}
            ).status_code
            == 403
        )

        assert client.get("/login?persona=tl").status_code == 303
        tl_csrf = client.get("/api/v1/me").json()["csrf"]
        assert (
            client.post(
                f"/api/v1/memory/{mem_app}/approve", headers={"X-CSRF-Token": tl_csrf}
            ).status_code
            == 200
        )
        # Leave a second note pending -> must NOT leak into SpecGriller
        client.post(
            "/api/v1/projects/billing-api/memory",
            json={"title": "Pending secret draft", "body": "Not approved."},
            headers={"X-CSRF-Token": tl_csrf},
        )

        # ── 3. Phase 2 bis: Spec Studio (grill-me -> escalate -> resolve -> launch-run) ──────────
        spec_r = client.post(
            "/api/v1/projects/billing-api/specs",
            json={
                "title": "Tiered discounts",
                "request": "Add tiered discounts to billing-api",
                "active_skills": ["grill-me", "write-a-prd", "vertical-slice"],
            },
            headers={"X-CSRF-Token": tl_csrf},
        )
        assert spec_r.status_code == 201, spec_r.text
        spec_detail = spec_r.json()
        spec_id = spec_detail["session"]["spec_id"]
        assert griller.seen_memories[0] == ["HT before VAT"]
        assert spec_detail["session"]["cost_usd"] == pytest.approx(0.012)
        q1, q2 = spec_detail["questions"]

        # Chat Round 2 accumulates cost
        chat_r = client.post(
            f"/api/v1/projects/billing-api/specs/{spec_id}/messages",
            json={"content": "Gold tier gets 15% off"},
            headers={"X-CSRF-Token": tl_csrf},
        )
        assert chat_r.status_code == 200
        assert chat_r.json()["session"]["cost_usd"] == pytest.approx(0.020)

        # Escalate Q2 -> needs_dev, then resolve Q1 + Q2 -> ready + sha256
        esc_r = client.post(
            f"/api/v1/projects/billing-api/specs/{spec_id}/questions/{q2['question_id']}/escalate",
            json={"target_role": "tech_lead"},
            headers={"X-CSRF-Token": tl_csrf},
        )
        assert esc_r.json()["session"]["status"] == "needs_dev"
        client.post(
            f"/api/v1/projects/billing-api/specs/{spec_id}/questions/{q1['question_id']}/resolve",
            json={"decision": q1["recommendation"]},
            headers={"X-CSRF-Token": tl_csrf},
        )
        ready_r = client.post(
            f"/api/v1/projects/billing-api/specs/{spec_id}/questions/{q2['question_id']}/resolve",
            json={"decision": q2["recommendation"]},
            headers={"X-CSRF-Token": tl_csrf},
        )
        assert ready_r.json()["session"]["status"] == "ready"
        assert ready_r.json()["session"]["spec_sha256"].startswith("sha256:")

        # Launch governed run from frozen spec (enqueues onto JobQueue!)
        launch_r = client.post(
            f"/api/v1/projects/billing-api/specs/{spec_id}/launch-run",
            json={"pipeline": "sdd-feature"},
            headers={"X-CSRF-Token": tl_csrf},
        )
        assert launch_r.status_code == 201, launch_r.text
        run_id = launch_r.json()["run_id"]

        # ── 4. Phase 1: Dynamic multi-project worker executes the onboarded project's job ────────
        billing_root = shared_state / "projects" / "billing-api"
        # Satisfy post_step spec-present hook when fake harness executes
        (billing_root / "SPEC.md").write_text(
            "# Tiered discounts\n\n## Acceptance criteria\n- ok\n"
        )
        q = open_jobs(billing_root, "billing-api")
        job = q.claim("2026-01-15T12:00:00Z", "2026-01-15T12:05:00Z")
        assert job is not None
        req = RunRequest.parse(job)
        assert req.run_id == run_id and req.project_id == "billing-api"
        registry = open_projects(data_dir)
        out = execute_run_request(req, registry=registry)
        q.complete(job.job_id)
        # Worker ran requirements step and stopped at product_owner human gate!
        assert out.code is Exit.WAITING

        # ── 5. Phase 4: Web <-> CLI Takeover & Remote Submit under R1 ────────────────────────────
        take_r = client.post(
            f"/api/v1/projects/billing-api/runs/{run_id}/takeover",
            headers={"X-CSRF-Token": tl_csrf},
        )
        assert take_r.status_code == 200
        assert f"asac checkout {run_id} --project billing-api" in take_r.json()["cli_command"]

        sub_r = client.post(
            f"/api/v1/projects/billing-api/runs/{run_id}/submit",
            json={"commit_sha": "abc1234567890", "step_id": "requirements", "note": "local check"},
            headers={"X-CSRF-Token": tl_csrf},
        )
        assert sub_r.status_code == 200
        assert sub_r.json()["verification_status"] == "queued_for_worker_p8"

        run_detail = client.get(f"/api/v1/projects/billing-api/runs/{run_id}").json()
        audit_actions = {a["action"] for a in run_detail["audit"]}
        assert {"run.handoff_local", "step.submitted_remote"} <= audit_actions

        # ── 6. Phase 3: Multi-repo Product, Topological Waves & merge_after lock ─────────────────
        assert client.get("/login?persona=admin").status_code == 303
        adm_csrf = client.get("/api/v1/me").json()["csrf"]
        prod_r = client.post(
            "/api/v1/products",
            json={
                "id": "commerce-platform",
                "name": "Commerce Platform",
                "repos": [
                    {"project_id": "billing-api", "publishes": ["openapi:billing-v2"]},
                    {
                        "project_id": "checkout-web",
                        "consumes": ["openapi:billing-v2"],
                        "merge_after": ["billing-api"],
                    },
                ],
            },
            headers={"X-CSRF-Token": adm_csrf},
        )
        assert prod_r.status_code == 201, prod_r.text
        assert prod_r.json()["waves"] == {"billing-api": 0, "checkout-web": 1}

        export_r = client.get("/api/v1/products/commerce-platform/export.yaml")
        assert export_r.status_code == 200 and "openapi:billing-v2" in export_r.text

        init_r = client.post(
            "/api/v1/products/commerce-platform/initiatives",
            json={
                "title": "Add tiered discounts across API + Web",
                "request": "Add tiered discounts in billing-api and display in checkout-web",
            },
            headers={"X-CSRF-Token": adm_csrf},
        )
        assert init_r.status_code == 201, init_r.text
        init_id = init_r.json()["initiative_id"]
        by_proj = {c["project_id"]: c for c in init_r.json()["children"]}
        assert by_proj["billing-api"]["can_merge"] is True
        assert by_proj["checkout-web"]["can_merge"] is False

        # Merge Wave 0 -> Wave 1 unlocks automatically
        merged_r = client.post(
            f"/api/v1/products/commerce-platform/initiatives/{init_id}/children/billing-api/record-merge",
            json={"merged_sha": "deadbeef12345678", "pr_url": "https://github.com/org/api/pull/9"},
            headers={"X-CSRF-Token": adm_csrf},
        )
        assert merged_r.status_code == 200
        by_proj_after = {c["project_id"]: c for c in merged_r.json()["children"]}
        assert by_proj_after["checkout-web"]["can_merge"] is True

        # ── 7. Phase 0: FinOps /costs & /workspace/summary across all 3 projects ─────────────────
        costs = client.get("/api/v1/costs?window=30d").json()
        assert costs["total_runs"] >= 1
        ws_summary = client.get("/api/v1/workspace/summary").json()
        assert ws_summary["projects_count"] >= 3
    finally:
        ro_project_mount.chmod(0o755)


def test_engine_execute_wires_l4_routing_g6_critic_distinct_and_p8_proxy_spend(
    sandbox_project: Path,
) -> None:
    # 1. Start an in-process governed asac-llm-proxy with verified P8 spend for run_p5_e2e
    ledger = ProxyLedger()
    grant = ledger.issue_grant(
        "run_p5_e2e",
        "requirements",
        budget_usd=5.0,
        input_cost_per_1m=3.0,
        output_cost_per_1m=15.0,
    )

    def upstream_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "msg_p5",
                "usage": {"input_tokens": 100_000, "output_tokens": 10_000},
            },
        )

    upstream = httpx.Client(transport=httpx.MockTransport(upstream_handler))
    proxy_app = create_proxy_app(
        "https://upstream.local", "real-key", ledger=ledger, upstream_client=upstream
    )
    proxy_client = TestClient(proxy_app)

    # Simulate the agent calling the proxy during the requirements step ($0.30 + $0.15 = $0.45)
    proxy_call = proxy_client.post(
        "/v1/messages",
        headers={"x-api-key": grant.token},
        json={"model": "claude-sonnet-4-6", "messages": [{"role": "user", "content": "spec"}]},
    )
    assert proxy_call.status_code == 200

    # Configure L4 routing in asac.vars.yaml with G6 critic_distinct=provider (violation on critic)
    vars_yaml = (
        "tool: fake\n"
        "critic_distinct: provider\n"
        "routing:\n"
        "  - step: requirements\n"
        "    target: { provider: anthropic, model: claude-sonnet-4-6, region: eu, "
        "gateway_kind: asac_proxy }\n"
        "  - step: development\n"
        "    target: { provider: anthropic, model: claude-sonnet-4-6, region: eu }\n"
        "  - target: { provider: anthropic, model: claude-opus-4-6, region: eu }\n"
    )
    (sandbox_project / "asac.vars.yaml").write_text(vars_yaml, encoding="utf-8")

    # Mark verification step as readonly in sandbox_project's manifest to trigger G6 critic check
    m_path = sandbox_project / "asac.yaml"
    manifest_text = m_path.read_text(encoding="utf-8")
    manifest_text = manifest_text.replace(
        "      verification:\n", "      verification:\n        autonomy: readonly\n", 1
    )
    m_path.write_text(manifest_text, encoding="utf-8")

    manifest = load_manifest(m_path)
    with open_store(m_path) as store:
        ctx = make_context(manifest, "feature", store, sandbox_project, "fake")
        ctx.proxy_url = "http://testserver"
        ctx.proxy_client = proxy_client
        create_run(ctx, "run_p5_e2e")

        # Step 1 (requirements): books verified P8 spend from proxy ($0.45, 110k tokens)
        o1 = execute(ctx, "run_p5_e2e")
        assert o1.code is Exit.WAITING
        rows = store.audit("run_p5_e2e")
        route_rows = [r for r in rows if r.action == "route.selected"]
        assert any("provider=anthropic" in r.detail for r in route_rows)
        spend_rows = [
            r for r in rows if r.action == "spend.recorded" and r.step_id == "requirements"
        ]
        assert spend_rows
        assert "tokens=110000 cost_usd=0.4500 assurance=verified" in spend_rows[0].detail

        # Approve requirements -> development runs -> review is BLOCKED by G6 critic.not_distinct!
        decide_gate(
            store, "gate_run_p5_e2e_requirements", "approved", "po", {"product_owner"}, "ok"
        )
        o2 = execute(ctx, "run_p5_e2e")
        assert o2.code is Exit.BLOCKED
        assert "critic.not_distinct" in o2.message
        assert any(r.action == "critic.not_distinct" for r in store.audit("run_p5_e2e"))

    upstream.close()
    # Confirm proxy metrics match what engine audited
    assert json.loads(proxy_client.get("/metrics/run_p5_e2e").text)["assurance"] == "verified"
