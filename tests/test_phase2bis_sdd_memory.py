"""Phase 2 bis tests: agent.skills composition, sdd-feature pack, Spec Studio, and L9 Memory."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from asac.loader.load import load_manifest
from asac.model.manifest import Agent
from asac.portal.app import PortalSettings, create_app
from asac.portal.oidc import Identity
from asac.templates.render import render_template
from asac.validate.checks import Severity, validate
from tests.seed import seed_single

PERSONAS = {
    "po": Identity("po-sub", "Product Owner", frozenset({"product_owner"})),
    "tl": Identity("tl-sub", "Tech Lead", frozenset({"tech_lead", "developer"})),
    "mgr": Identity("mgr-sub", "Manager", frozenset({"manager"})),
}


def test_agent_skills_composition_and_sdd_feature_template_validation(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="exactly one"):
        Agent(skill="a", skills=["a", "b"], provider="llm", harness="fake")
    with pytest.raises(ValidationError, match="exactly one"):
        Agent(provider="llm", harness="fake")
    with pytest.raises(ValidationError, match="at least one"):
        Agent(skills=[], provider="llm", harness="fake")

    ag = Agent(skills=["grill-me", "write-a-prd"], provider="llm", harness="fake")
    assert ag.skill_list() == ["grill-me", "write-a-prd"]

    files = render_template("sdd-feature", "billing-sdd")
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    manifest = load_manifest(tmp_path / "asac.yaml")
    errors = [i for i in validate(manifest, tmp_path) if i.severity == Severity.ERROR]
    assert errors == []
    assert manifest.agents["analyst"].skill_list() == ["grill-me", "write-a-prd", "vertical-slice"]


def test_sdd_spec_studio_po_dev_lifecycle_and_confirmed_run_launch(
    sandbox_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAC_ENV", "dev")
    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-01-15T12:00:00Z")
    settings = PortalSettings(
        data_dir=seed_single(tmp_path / "portal-data", sandbox_project / "asac.yaml"),
        dev_personas=PERSONAS,
        harness="fake",
        secure_cookie=False,
        run_inline=True,
    )
    client = TestClient(create_app(settings), follow_redirects=False)

    # 1. PO starts an SDD session
    assert client.get("/login?persona=po").status_code == 303
    po_csrf = client.get("/api/v1/me").json()["csrf"]
    created = client.post(
        "/api/v1/projects/default/specs",
        json={"title": "Add promo codes", "request": "Support percentage promo codes at checkout"},
        headers={"X-CSRF-Token": po_csrf},
    )
    assert created.status_code == 201, created.text
    detail = created.json()
    spec_id = detail["session"]["spec_id"]
    assert detail["session"]["status"] == "grilling"
    q1, q2 = detail["questions"]

    # Cannot launch run before spec is ready
    blocked_launch = client.post(
        f"/api/v1/projects/default/specs/{spec_id}/launch-run",
        json={"pipeline": "feature"},
        headers={"X-CSRF-Token": po_csrf},
    )
    assert blocked_launch.status_code == 422

    # 2. PO resolves Q1 and escalates Q2 to tech_lead -> status becomes needs_dev
    r1 = client.post(
        f"/api/v1/projects/default/specs/{spec_id}/questions/{q1['question_id']}/resolve",
        json={"decision": "Reject expired or negative promo codes with ValueError"},
        headers={"X-CSRF-Token": po_csrf},
    )
    assert r1.status_code == 200
    r_esc = client.post(
        f"/api/v1/projects/default/specs/{spec_id}/questions/{q2['question_id']}/escalate",
        json={"target_role": "tech_lead"},
        headers={"X-CSRF-Token": po_csrf},
    )
    assert r_esc.status_code == 200
    assert r_esc.json()["session"]["status"] == "needs_dev"

    # 3. Manager is read-only and gets 403 on Spec Studio writes
    assert client.get("/login?persona=mgr").status_code == 303
    mgr_csrf = client.get("/api/v1/me").json()["csrf"]
    assert (
        client.post(
            f"/api/v1/projects/default/specs/{spec_id}/messages",
            json={"content": "Should be denied"},
            headers={"X-CSRF-Token": mgr_csrf},
        ).status_code
        == 403
    )

    # 4. Tech Lead resolves Q2 -> spec freezes with sha256 and transitions to ready
    assert client.get("/login?persona=tl").status_code == 303
    tl_csrf = client.get("/api/v1/me").json()["csrf"]
    r2 = client.post(
        f"/api/v1/projects/default/specs/{spec_id}/questions/{q2['question_id']}/resolve",
        json={"decision": "Add pure function apply_promo() with 100% unit tests"},
        headers={"X-CSRF-Token": tl_csrf},
    )
    assert r2.status_code == 200
    ready_sess = r2.json()["session"]
    assert ready_sess["status"] == "ready"
    assert ready_sess["spec_sha256"].startswith("sha256:")

    # 5. Confirmed run launch links spec_session -> run_id
    launched = client.post(
        f"/api/v1/projects/default/specs/{spec_id}/launch-run",
        json={"pipeline": "feature"},
        headers={"X-CSRF-Token": tl_csrf},
    )
    assert launched.status_code == 201, launched.text
    lbody = launched.json()
    assert lbody["spec"]["status"] == "in_run"
    assert lbody["run_id"] == lbody["spec"]["run_id"]


def test_l9_memory_governance_propose_and_approve_flow(
    sandbox_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAC_ENV", "dev")
    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-01-15T12:00:00Z")
    settings = PortalSettings(
        data_dir=seed_single(tmp_path / "portal-data", sandbox_project / "asac.yaml"),
        dev_personas=PERSONAS,
        harness="fake",
        secure_cookie=False,
    )
    client = TestClient(create_app(settings), follow_redirects=False)

    # PO proposes a project memory note
    assert client.get("/login?persona=po").status_code == 303
    po_csrf = client.get("/api/v1/me").json()["csrf"]
    prop = client.post(
        "/api/v1/projects/default/memory",
        json={
            "title": "Round VAT per subtotal",
            "body": "Always compute VAT once on the discounted subtotal, rounded to 2 decimals.",
            "category": "convention",
            "source_run_id": "run_feature_0001",
            "source_step": "review",
        },
        headers={"X-CSRF-Token": po_csrf},
    )
    assert prop.status_code == 201, prop.text
    mid = prop.json()["memory_id"]
    assert prop.json()["status"] == "pending"

    # PO alone cannot promote memory (needs tech_lead, owner, or admin)
    assert (
        client.post(f"/api/v1/memory/{mid}/approve", headers={"X-CSRF-Token": po_csrf}).status_code
        == 403
    )

    # Tech Lead approves & promotes
    assert client.get("/login?persona=tl").status_code == 303
    tl_csrf = client.get("/api/v1/me").json()["csrf"]
    app_r = client.post(f"/api/v1/memory/{mid}/approve", headers={"X-CSRF-Token": tl_csrf})
    assert app_r.status_code == 200
    assert app_r.json()["status"] == "approved"
    assert app_r.json()["decided_by"] == "Tech Lead (tl-sub)"

    # Visible in both org and project memory lists
    assert any(m["memory_id"] == mid for m in client.get("/api/v1/memory?status=approved").json())
    assert any(
        m["memory_id"] == mid
        for m in client.get("/api/v1/projects/default/memory?status=approved").json()
    )
