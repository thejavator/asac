"""Phase 0 portal API tests: FinOps /costs, unified /projects/{pid}/config, /workspace/summary."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from asac.engine.apply import create_run, execute
from asac.engine.runtime import make_context, store_for
from asac.loader.load import load_manifest
from asac.portal.app import PortalSettings, create_app
from asac.portal.oidc import Identity
from tests.seed import seed_single

PERSONAS = {
    "admin": Identity("admin-sub", "Admin", frozenset({"admin"})),
    "manager": Identity("mgr-sub", "Manager", frozenset({"manager"})),
    "po": Identity("po-sub", "Product Owner", frozenset({"product_owner"})),
}


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-01-15T12:00:00Z")
    monkeypatch.setenv("ASAC_ENV", "dev")


def _client(project: Path) -> TestClient:
    settings = PortalSettings(
        data_dir=seed_single(project.parent / "portal-data", project / "asac.yaml"),
        dev_personas=PERSONAS,
        harness="fake",
        secure_cookie=False,
    )
    return TestClient(create_app(settings), follow_redirects=False)


def _login(client: TestClient, persona: str) -> None:
    r = client.get(f"/login?persona={persona}")
    assert r.status_code == 303


def test_costs_endpoint_aggregates_spend_and_tracks_unmeasured_runs(
    sandbox_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = load_manifest(sandbox_project / "asac.yaml")
    store = store_for(sandbox_project / "asac.yaml", "default")
    ctx = make_context(manifest, "feature", store, sandbox_project, "fake", project="default")
    create_run(ctx, "r_measured")
    execute(ctx, "r_measured")
    # Record explicit spend on r_measured and unknown cost on r_unknown
    store.append_audit(
        "r_measured", "cli", "spend.recorded", "2026-01-15T12:01:00Z", "requirements",
        "tokens=12000 cost_usd=0.45",
    )  # fmt: skip
    store.create_run("r_unknown", "feature", "2026-01-15T12:02:00Z")
    store.append_audit(
        "r_unknown", "cli", "spend.recorded", "2026-01-15T12:02:01Z", "requirements",
        "tokens=0 cost_usd=0 cost=unknown",
    )  # fmt: skip
    # An older run outside 7d window
    store.create_run("r_old", "feature", "2025-12-01T10:00:00Z")
    store.append_audit(
        "r_old", "cli", "spend.recorded", "2025-12-01T10:01:00Z", "requirements",
        "tokens=5000 cost_usd=9.99",
    )  # fmt: skip
    store.close()

    client = _client(sandbox_project)
    _login(client, "manager")

    r7 = client.get("/api/v1/costs?window=7d")
    assert r7.status_code == 200, r7.text
    body = r7.json()
    assert body["assurance"] == "declared"
    assert body["total_runs"] == 2
    assert body["cost_unknown_runs"] == 1
    assert body["total_cost_usd"] == pytest.approx(0.45)
    # Avg divides only by measured runs (1), never treating the unknown run as $0
    assert body["avg_cost_per_run"] == pytest.approx(0.45)
    assert len(body["by_day"]) == 1
    assert body["by_day"][0]["date"] == "2026-01-15"
    assert body["by_workflow"][0]["pipeline"] == "feature"

    r_all = client.get("/api/v1/costs?window=all")
    assert r_all.status_code == 200
    assert r_all.json()["total_runs"] == 3
    assert r_all.json()["total_cost_usd"] == pytest.approx(10.44)


def test_project_config_and_workspace_summary_expose_connections_and_mask_secrets(
    sandbox_project: Path,
) -> None:
    (sandbox_project / "asac.vars.yaml").write_text(
        "forge_kind: github\n"
        "forge_repo: acme/payments\n"
        "forge_token: ${vault.forge/token}\n"
        "tracker_kind: jira\n"
        "tracker_url: https://jira.acme.example\n"
        "tracker_token: ${vault.jira/token}\n",
        encoding="utf-8",
    )
    client = _client(sandbox_project)
    _login(client, "po")

    cfg_r = client.get("/api/v1/projects/default/config")
    assert cfg_r.status_code == 200, cfg_r.text
    cfg = cfg_r.json()
    assert cfg["id"] == "default"
    assert cfg["can_edit_vars"] is False
    conns = {c["kind"]: c for c in cfg["connections"]}
    assert conns["forge"]["configured"] is True
    assert conns["forge"]["provider"] == "github"
    assert conns["forge"]["secret_ref"] == "${vault.forge/token}"
    assert conns["tracker"]["configured"] is True
    assert conns["tracker"]["probe_key"] == "tracker_url"
    assert "feature" in cfg["pipelines"]
    assert len(cfg["agents"]) >= 1
    assert any(
        v["key"] == "forge_token" and v["reference"] == "${vault.forge/token}"
        for v in cfg["vault_refs"]
    )

    # Non-admin user can read /workspace/summary (read-only mode for Administration UI)
    ws_r = client.get("/api/v1/workspace/summary")
    assert ws_r.status_code == 200, ws_r.text
    ws = ws_r.json()
    assert ws["is_admin"] is False
    assert ws["projects_count"] == 1
    assert any(i["kind"] == "forge" and i["configured"] is True for i in ws["integrations"])
    assert any(v["reference"] == "${vault.forge/token}" for v in ws["vault_refs"])

    # Enriched /projects list includes forge metadata
    pr = client.get("/api/v1/projects")
    assert pr.status_code == 200
    proj = pr.json()[0]
    assert proj["forge_kind"] == "github"
    assert proj["forge_repo"] == "acme/payments"


def test_run_detail_gate_includes_subject(sandbox_project: Path) -> None:
    manifest = load_manifest(sandbox_project / "asac.yaml")
    store = store_for(sandbox_project / "asac.yaml", "default")
    ctx = make_context(manifest, "feature", store, sandbox_project, "fake", project="default")
    create_run(ctx, "r_gate")
    execute(ctx, "r_gate")
    store.close()

    client = _client(sandbox_project)
    _login(client, "po")
    rd = client.get("/api/v1/projects/default/runs/r_gate")
    assert rd.status_code == 200, rd.text
    gates = rd.json()["gates"]
    assert gates and "subject" in gates[0]
    assert gates[0]["can_decide"] is True
