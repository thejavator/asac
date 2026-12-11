"""Phase 4 tests: Web <-> CLI escape hatches (R1 outbound login, takeover, submit --remote P8)."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from asac.cli.remote import RemotePortalClient, load_profile
from asac.engine.apply import create_run, execute
from asac.engine.runtime import make_context, store_for
from asac.loader.load import load_manifest
from asac.portal.app import PortalSettings, create_app
from asac.portal.oidc import Identity
from tests.seed import seed_single

PERSONAS = {
    "dev": Identity("dev-sub", "Developer", frozenset({"developer"})),
    "mgr": Identity("mgr-sub", "Manager", frozenset({"manager"})),
}


def test_web_cli_login_takeover_and_remote_submit_roundtrip(
    sandbox_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAC_ENV", "dev")
    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-01-15T12:00:00Z")
    monkeypatch.setenv("ASAC_CONFIG_DIR", str(tmp_path / "cli-config"))

    manifest = load_manifest(sandbox_project / "asac.yaml")
    store = store_for(sandbox_project / "asac.yaml", "default")
    ctx = make_context(manifest, "feature", store, sandbox_project, "fake", project="default")
    create_run(ctx, "r_cli")
    execute(ctx, "r_cli")
    store.close()

    settings = PortalSettings(
        data_dir=seed_single(tmp_path / "portal-data", sandbox_project / "asac.yaml"),
        dev_personas=PERSONAS,
        harness="fake",
        secure_cookie=False,
        run_inline=True,
    )
    app = create_app(settings)
    tc = TestClient(app, follow_redirects=False)

    # Wire RemotePortalClient to the in-process FastAPI portal via ASGI-backed httpx transport
    client = RemotePortalClient(
        "http://testserver",
        client=httpx.Client(transport=tc._transport, base_url="http://testserver"),
    )

    # 1. CLI outbound login saves credentials (0600)
    prof = client.login_dev("dev")
    assert prof.user_name == "Developer"
    reloaded = load_profile("http://testserver")
    assert reloaded.cookie == prof.cookie
    assert reloaded.csrf == prof.csrf

    # 2. Take over run in CLI -> audited as run.handoff_local
    bundle = client.takeover("default", "r_cli")
    assert bundle["run_id"] == "r_cli"
    assert "asac checkout r_cli" in bundle["cli_command"]

    # 3. Remote submit -> audited as step.submitted_remote (declared) & queued for worker P8 replay
    sub = client.submit_remote("default", "r_cli", "abcdef1234567890", note="Fixed edge case")
    assert sub["verification_status"] == "queued_for_worker_p8"

    s2 = store_for(sandbox_project / "asac.yaml", "default")
    try:
        actions = [a.action for a in s2.audit("r_cli")]
        assert "run.handoff_local" in actions
        assert "step.submitted_remote" in actions
    finally:
        s2.close()

    # 4. Read-only Manager cannot take over a run (403)
    assert tc.get("/login?persona=mgr").status_code == 303
    mgr_csrf = tc.get("/api/v1/me").json()["csrf"]
    assert (
        tc.post(
            "/api/v1/projects/default/runs/r_cli/takeover",
            headers={"X-CSRF-Token": mgr_csrf},
        ).status_code
        == 403
    )
