"""Tests for live readonly SDD ``grill-me`` engine (Harness, L4 API gateway, and Portal E2E)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from asac.adapters.sdd_memory_sqlite import MemoryProposal, SpecMessage, SpecQuestion, SpecSession
from asac.engine.sdd_griller import (
    GrillQuestionDraft,
    GrillTurnResult,
    LiveSpecGriller,
    collect_repo_snapshot,
    parse_grill_response,
)
from asac.loader.load import load_manifest
from asac.portal.app import PortalSettings, create_app
from asac.portal.oidc import Identity
from tests.seed import seed_single

PERSONAS = {
    "po": Identity("po-sub", "Product Owner", frozenset({"product_owner"})),
    "tl": Identity("tl-sub", "Tech Lead", frozenset({"tech_lead", "developer"})),
}


def _dummy_session() -> SpecSession:
    return SpecSession(
        spec_id="spec_1",
        project_id="default",
        source_ref=None,
        title="Add tiered discounts",
        spec_level=3,
        active_skills=("grill-me", "write-a-prd", "vertical-slice"),
        status="grilling",
        spec_sha256=None,
        intent_md="# Intent",
        spec_md="# Spec",
        plan_md="# Plan",
        run_id=None,
        cost_usd=0.0,
        created_by="PO",
        created_at="2026-01-15T12:00:00Z",
        updated_at="2026-01-15T12:00:00Z",
    )


def test_collect_repo_snapshot_reads_sources_and_skips_secrets(tmp_path: Path) -> None:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "billing.py").write_text("def vat(amount: float) -> float: return 0.0\n")
    (tmp_path / ".env").write_text("TOP_SECRET=do-not-read\n")
    (tmp_path / "private.pem").write_text("SECRET-PEM-DATA\n")

    snap = collect_repo_snapshot(tmp_path)
    assert "app/billing.py" in snap
    assert "def vat(amount: float)" in snap
    assert "TOP_SECRET" not in snap
    assert "SECRET-PEM-DATA" not in snap


def test_parse_grill_response_handles_fenced_and_raw_json() -> None:
    fenced = 'Here is the analysis:\n```json\n{"reply": "Checked billing.py", "questions": []}\n```'
    assert parse_grill_response(fenced)["reply"] == "Checked billing.py"

    raw = 'prefix {"reply": "Round 2", "spec_md": "# Spec"} suffix'
    assert parse_grill_response(raw)["spec_md"] == "# Spec"


def test_live_griller_anthropic_api_and_openai_gateway(
    sandbox_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (sandbox_project / "app").mkdir(exist_ok=True)
    (sandbox_project / "app" / "billing.py").write_text("def subtotal(xs): return sum(xs)\n")
    manifest = load_manifest(sandbox_project / "asac.yaml")
    approved = [
        MemoryProposal(
            memory_id="mem_1",
            project_id="default",
            scope="project",
            category="convention",
            title="Round VAT on subtotal",
            body="Always round VAT once on subtotal.",
            source_run_id=None,
            source_step=None,
            source_sha=None,
            status="approved",
            decided_by="TL",
            decided_at="2026-01-15T12:00:00Z",
            review_due_at=None,
            created_at="2026-01-15T12:00:00Z",
        )
    ]

    # 1. Anthropic Messages API path
    seen_prompts: list[str] = []

    def ant_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/messages"
        payload = json.loads(request.content.decode("utf-8"))
        seen_prompts.append(payload["messages"][0]["content"])
        llm_json = {
            "reply": "I inspected app/billing.py and approved memory (Round VAT on subtotal).",
            "questions": [
                {
                    "code": "Q1",
                    "title": "Stacking discounts",
                    "body": "Can two discount tiers stack on subtotal()?",
                    "owner_role": "product_owner",
                    "recommendation": "Apply highest single tier only.",
                }
            ],
            "spec_md": "# Add tiered discounts\n\n## Acceptance criteria\n- TBD Q1\n",
        }
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": json.dumps(llm_json)}],
                "usage": {"input_tokens": 1000, "output_tokens": 200},
            },
        )

    for var in (
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_MODEL",
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "ASAC_LLM_API_KEY",
        "ASAC_LLM_AUTH_TOKEN",
        "ASAC_LLM_BASE_URL",
        "ASAC_LLM_MODEL",
        "ASAC_LLM_STYLE",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ASAC_SPEC_GRILLER_MODE", "api")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-ant-key")
    ant_client = httpx.Client(transport=httpx.MockTransport(ant_handler))
    griller = LiveSpecGriller(http_client=ant_client)
    res = griller.run_turn(
        project_root=sandbox_project,
        manifest=manifest,
        vars_values={},
        session=_dummy_session(),
        messages=[],
        questions=[],
        approved_memory=approved,
        user_message="Add tiered discounts",
        is_initial=True,
    )
    ant_client.close()
    assert res.mode == "live_api"
    assert res.provider == "anthropic"
    assert res.tokens == 1200
    assert res.cost_usd == pytest.approx(0.006)
    assert len(res.questions) == 1 and res.questions[0].title == "Stacking discounts"
    assert "app/billing.py" in seen_prompts[0]
    assert "Round VAT on subtotal" in seen_prompts[0]

    # 2. OpenAI-compatible gateway via L4 routing:
    def oai_handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://dsi-gw.internal/v1/chat/completions"
        llm_json = {"reply": "DSI gateway ok", "questions": []}
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(llm_json)}}],
                "usage": {"prompt_tokens": 500, "completion_tokens": 100},
            },
        )

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "test-oai-key")
    oai_client = httpx.Client(transport=httpx.MockTransport(oai_handler))
    griller_oai = LiveSpecGriller(http_client=oai_client)
    res_oai = griller_oai.run_turn(
        project_root=sandbox_project,
        manifest=manifest,
        vars_values={
            "routing": [
                {
                    "step": "requirements",
                    "target": {
                        "provider": "mistral",
                        "model": "mistral-large",
                        "base_url": "https://dsi-gw.internal",
                        "gateway_kind": "dsi",
                    },
                }
            ]
        },
        session=_dummy_session(),
        messages=[],
        questions=[],
        approved_memory=[],
        user_message="Check",
    )
    oai_client.close()
    assert res_oai.mode == "live_api"
    assert res_oai.provider == "mistral"
    assert res_oai.reply == "DSI gateway ok"

    # 3. Enterprise Anthropic-compatible gateway via ASAC_LLM_BASE_URL + ASAC_LLM_AUTH_TOKEN
    def bearer_ant_handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://enterprise-ai.internal/v1/messages"
        assert request.headers["authorization"] == "Bearer gw-bearer-tok"
        body = json.loads(request.content.decode("utf-8"))
        assert body["model"] == "claude-advantage-assist"
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": json.dumps({"reply": "Enterprise GW ok"})}],
                "usage": {"input_tokens": 200, "output_tokens": 50},
            },
        )

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("ASAC_SPEC_GRILLER_MODE", "auto")
    monkeypatch.setenv("ASAC_LLM_BASE_URL", "https://enterprise-ai.internal")
    monkeypatch.setenv("ASAC_LLM_AUTH_TOKEN", "gw-bearer-tok")
    monkeypatch.setenv("ASAC_LLM_MODEL", "claude-advantage-assist")
    monkeypatch.setattr("shutil.which", lambda _: None)
    gw_client = httpx.Client(transport=httpx.MockTransport(bearer_ant_handler))
    res_gw = LiveSpecGriller(http_client=gw_client).run_turn(
        project_root=sandbox_project,
        manifest=manifest,
        vars_values={},
        session=_dummy_session(),
        messages=[],
        questions=[],
        approved_memory=[],
        user_message="Check enterprise gateway",
    )
    gw_client.close()
    assert res_gw.mode == "live_api"
    assert res_gw.reply == "Enterprise GW ok"


def test_live_griller_claude_cli_uses_readonly_plan_mode(
    sandbox_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = load_manifest(sandbox_project / "asac.yaml")
    captured_argv: list[list[str]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured_argv.append(argv)
        inner = json.dumps(
            {
                "reply": "Read repo in plan mode.",
                "questions": [
                    {
                        "code": "Q1",
                        "title": "Rate precision",
                        "body": "Use Decimal or float?",
                        "owner_role": "tech_lead",
                        "recommendation": "Use float rounded to 2 decimals.",
                    }
                ],
            }
        )
        claude_envelope = json.dumps(
            {
                "type": "result",
                "is_error": False,
                "total_cost_usd": 0.0123,
                "usage": {"input_tokens": 800, "output_tokens": 150},
                "result": inner,
            }
        )
        return subprocess.CompletedProcess(argv, 0, stdout=claude_envelope, stderr="")

    monkeypatch.setenv("ASAC_SPEC_GRILLER_MODE", "harness")
    monkeypatch.setattr("shutil.which", lambda name: "/usr/local/bin/claude")
    monkeypatch.setattr("subprocess.run", fake_run)

    res = LiveSpecGriller(harness="claude-code").run_turn(
        project_root=sandbox_project,
        manifest=manifest,
        vars_values={},
        session=_dummy_session(),
        messages=[],
        questions=[],
        approved_memory=[],
        user_message="Add VAT",
        is_initial=True,
    )
    assert res.mode == "live_harness"
    assert res.cost_usd == pytest.approx(0.0123)
    assert res.tokens == 950
    assert captured_argv[0][:2] == ["claude", "-p"]
    assert "--permission-mode" in captured_argv[0]
    assert captured_argv[0][captured_argv[0].index("--permission-mode") + 1] == "plan"


class _StubLiveGriller:
    """Deterministic test double verifying Portal <-> SpecGriller wiring and L9 memory filtering."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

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
        self.calls.append(
            {
                "is_initial": is_initial,
                "user_message": user_message,
                "memory_titles": [m.title for m in approved_memory],
                "existing_q_count": len(questions),
            }
        )
        if is_initial:
            return GrillTurnResult(
                reply="Round 1 (AI): inspected repo and approved memory.",
                questions=(
                    GrillQuestionDraft(
                        code="Q1",
                        title="Discount ceiling",
                        body="Should discounts be capped at 50%?",
                        owner_role="product_owner",
                        recommendation="Cap at 100%.",
                    ),
                ),
                spec_md="# Promo codes\n\n## Acceptance criteria\n- Pending Q1\n",
                cost_usd=0.015,
                tokens=1500,
                provider="anthropic",
                mode="live_api",
            )
        if len(self.calls) == 2:
            return GrillTurnResult(
                reply="Round 2 (AI): added follow-up technical question Q2.",
                questions=(
                    GrillQuestionDraft(
                        code="Q2",
                        title="Rounding rule",
                        body="Round discounted HT before VAT?",
                        owner_role="tech_lead",
                        recommendation="Yes, round HT then TTC.",
                    ),
                ),
                plan_md="# Vertical Plan\n1. Add apply_promo()\n2. Add unit tests\n",
                cost_usd=0.010,
                tokens=900,
                provider="anthropic",
                mode="live_api",
            )
        return GrillTurnResult(
            reply="Re-grill complete: no new ambiguities found.",
            questions=(),
            cost_usd=0.005,
            tokens=400,
            provider="anthropic",
            mode="live_api",
        )


def test_portal_spec_studio_live_griller_roundtrip_and_l9_memory_filtering(
    sandbox_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAC_ENV", "dev")
    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-01-15T12:00:00Z")
    stub = _StubLiveGriller()
    settings = PortalSettings(
        data_dir=seed_single(tmp_path / "portal-data", sandbox_project / "asac.yaml"),
        dev_personas=PERSONAS,
        harness="fake",
        secure_cookie=False,
        spec_griller=stub,
    )
    client = TestClient(create_app(settings), follow_redirects=False)

    # Create 2 memory notes: approve only one (pending must NOT leak into SpecGriller prompt!)
    assert client.get("/login?persona=tl").status_code == 303
    tl_csrf = client.get("/api/v1/me").json()["csrf"]
    m_app = client.post(
        "/api/v1/projects/default/memory",
        json={"title": "Approved rule", "body": "Use cents.", "category": "convention"},
        headers={"X-CSRF-Token": tl_csrf},
    ).json()["memory_id"]
    client.post(f"/api/v1/memory/{m_app}/approve", headers={"X-CSRF-Token": tl_csrf})
    client.post(
        "/api/v1/projects/default/memory",
        json={"title": "Unapproved draft", "body": "Ignore me.", "category": "pitfall"},
        headers={"X-CSRF-Token": tl_csrf},
    )

    # 1. Create spec -> Round 1 AI analyst runs immediately
    created = client.post(
        "/api/v1/projects/default/specs",
        json={"title": "Promo codes", "request": "Add promo codes to billing"},
        headers={"X-CSRF-Token": tl_csrf},
    )
    assert created.status_code == 201, created.text
    d1 = created.json()
    spec_id = d1["session"]["spec_id"]
    assert stub.calls[0]["memory_titles"] == ["Approved rule"]
    assert len(d1["questions"]) == 1
    assert d1["questions"][0]["title"] == "Discount ceiling"
    assert d1["session"]["cost_usd"] == pytest.approx(0.015)

    # 2. User sends chat reply -> Round 2 AI analyst responds and adds Q2 + updates PLAN.md
    msg_r = client.post(
        f"/api/v1/projects/default/specs/{spec_id}/messages",
        json={"content": "Also support 20% VAT after discount"},
        headers={"X-CSRF-Token": tl_csrf},
    )
    assert msg_r.status_code == 200, msg_r.text
    d2 = msg_r.json()
    assert len(d2["questions"]) == 2
    assert any("Round 2 (AI)" in m["content"] for m in d2["messages"])
    assert "apply_promo()" in d2["session"]["plan_md"]
    assert d2["session"]["cost_usd"] == pytest.approx(0.025)

    # 3. On-demand re-grill endpoint works and accumulates cost
    regrill_r = client.post(
        f"/api/v1/projects/default/specs/{spec_id}/grill",
        headers={"X-CSRF-Token": tl_csrf},
    )
    assert regrill_r.status_code == 200, regrill_r.text
    d3 = regrill_r.json()
    assert any("Re-grill complete" in m["content"] for m in d3["messages"])
    assert d3["session"]["cost_usd"] == pytest.approx(0.030)
