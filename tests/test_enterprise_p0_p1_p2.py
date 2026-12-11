"""End-to-end verification tests for Enterprise P0, P1, and P2 deliverables."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from asac.adapters.postgres_portal import (
    PostgresAdminStore,
    PostgresProductStore,
    PostgresSddMemoryStore,
    translate_sql_for_postgres,
)
from asac.adapters.registry_fs import FilesystemRegistry
from asac.adapters.registry_oci import RegistryError, verify_cosign
from asac.adapters.runner_k8s import KubernetesRunner
from asac.adapters.runner_local import DockerRunner, runner_from_vars
from asac.adapters.vault import VaultError, resolve_vault
from asac.cli.remote import RemotePortalClient
from asac.engine.apply import Context, create_run
from asac.engine.products import Product, ProductRepo, SqliteProductStore
from asac.engine.runtime import open_store
from asac.engine.worker import RunRequest, execute_run_request
from asac.governance.floor import OrgFloor
from asac.loader.load import load_manifest
from asac.portal.app import PortalSettings, create_app
from asac.portal.oidc import Identity
from asac.ports.admin import Mapping
from asac.ports.projects import Directory, Project
from asac.ports.runner import ExecResult
from tests.test_sdd_conversational_and_day0 import seed_single

PERSONAS = {
    "admin": Identity(
        "adm-1", "Alice Admin", frozenset({"admin", "owner", "tech_lead", "product_owner"})
    ),
    "dev": Identity("dev-1", "Bob Dev", frozenset({"developer", "tech_lead"})),
}


class _FakePsycopgConn:
    """In-memory SQLite double speaking psycopg's ``%s`` dialect for conformance tests."""

    def __init__(self) -> None:
        self._db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        self.executed_sql: list[str] = []

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        assert "rowid" not in sql.lower(), f"PostgreSQL has no rowid column: {sql}"
        self.executed_sql.append(sql)
        # Convert PostgreSQL syntax back to SQLite only inside the test double so we verify
        # that the adapter genuinely emitted PostgreSQL SQL while executing real queries.
        s = sql.replace("BIGSERIAL PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT")
        s = s.replace("%s", "?")
        if "ADD COLUMN IF NOT EXISTS" in s:
            col = s.split("ADD COLUMN IF NOT EXISTS", 1)[1].strip().split()[0]
            tbl = s.split("ALTER TABLE", 1)[1].strip().split()[0]
            cols = {r[1] for r in self._db.execute(f"PRAGMA table_info({tbl})").fetchall()}
            if col in cols:
                return self._db.execute("SELECT 1 WHERE 0")
            s = s.replace("ADD COLUMN IF NOT EXISTS", "ADD COLUMN")
        return self._db.execute(s, params) if params else self._db.execute(s)

    def close(self) -> None:
        self._db.close()


def test_p0_device_flow_remote_cli_and_deliver_completed_run(
    sandbox_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAC_ENV", "dev")
    monkeypatch.setenv("ASAC_CONFIG_DIR", str(tmp_path / "cli-cfg"))
    settings = PortalSettings(
        data_dir=seed_single(tmp_path / "portal-data", sandbox_project / "asac.yaml"),
        dev_personas=PERSONAS,
        harness="fake",
        secure_cookie=False,
        enqueue_runs=True,
    )
    app = create_app(settings)
    browser = TestClient(app, follow_redirects=False)
    assert browser.get("/login?persona=admin").status_code == 303
    browser_csrf = browser.get("/api/v1/me").json()["csrf"]

    # 1. P0.2: Enterprise OIDC Device Code Flow (outbound only, R1)
    cli = RemotePortalClient("http://testserver", client=TestClient(app))
    ch = cli.start_device_login()
    assert "-" in ch.user_code and ch.device_code
    # Pending before browser approval
    pending_r = browser.post("/api/v1/auth/device/token", json={"device_code": ch.device_code})
    assert pending_r.status_code == 202
    # Browser approves device code using authenticated session + CSRF
    approved = browser.post(
        "/cli/verify",
        json={"code": ch.user_code},
        headers={"X-CSRF-Token": browser_csrf},
    )
    assert approved.status_code == 200
    # CLI polls and receives one-shot session credentials
    prof = cli.poll_device_login(ch.device_code, timeout=5.0, interval=0.05)
    assert prof.user_name == "Alice Admin"
    # Replaying device_code returns 410 Gone (one-shot consumption)
    assert (
        browser.post("/api/v1/auth/device/token", json={"device_code": ch.device_code}).status_code
        == 410
    )

    # Remote CLI CRUD commands work seamlessly with saved device session
    projects = cli.list_projects()
    assert len(projects) == 1 and projects[0]["id"] == "default"

    # 2. P0.4: Completed run with local branch + configured forge exposes can_deliver & /deliver
    (sandbox_project / "asac.vars.yaml").write_text(
        "tool: claude-code\nforge_kind: github\nforge_repo: acme/payments\n"
        "forge_token: ${vault.forge_token}\ndeliver: true\n",
        encoding="utf-8",
    )
    manifest = load_manifest(sandbox_project / "asac.yaml")
    with open_store(sandbox_project, "default") as store:
        ctx = Context(
            manifest=manifest,
            pipeline_name="feature",
            store=store,
            harness_for=lambda _a, _r="": None,  # type: ignore[arg-type, return-value]
            root=sandbox_project,
        )
        create_run(ctx, "run_done_local")
        store.append_audit(
            "run_done_local",
            "cli",
            "workspace.created",
            "2026-12-12T00:00:00Z",
            detail=f"branch=asac/run_done_local base={'a' * 40} path={sandbox_project}",
        )
        store.set_run_status("run_done_local", "completed")

    detail = cli.get_run("default", "run_done_local")
    assert detail["can_deliver"] is True
    delivered = cli.deliver_run("default", "run_done_local")
    assert delivered["run_id"] == "run_done_local"
    after = cli.get_run("default", "run_done_local")
    assert any(a["action"] == "run.delivery_requested" for a in after["audit"])


def test_p0_postgres_ha_portal_stores_conformance() -> None:
    assert "BIGSERIAL PRIMARY KEY" in translate_sql_for_postgres(
        "CREATE TABLE t (seq INTEGER PRIMARY KEY AUTOINCREMENT)"
    )
    assert "ON CONFLICT DO NOTHING" in translate_sql_for_postgres(
        "INSERT OR IGNORE INTO m VALUES (?, ?)"
    )

    conn = _FakePsycopgConn()
    admin = PostgresAdminStore("postgresql://unused", conn=conn)
    admin.record_login("u1", "Alice", ["admin"], "2026-12-12T00:00:00Z")
    assert admin.list_users()[0].subject == "u1"
    assert admin.add_mapping(Mapping("grp", "p1", "tech_lead")) is True
    admin.set_org_floor(OrgFloor(tenant_id="default", four_eyes_default=True))
    assert admin.get_org_floor().four_eyes_default is True

    products = PostgresProductStore("postgresql://unused", conn=conn)
    prod = products.create_product(
        Product(
            id="suite",
            name="Suite",
            description="API + Web",
            repos=(
                ProductRepo("api", publishes=("openapi",)),
                ProductRepo("web", merge_after=("api",)),
            ),
        ),
        at="2026-12-12T00:00:00Z",
    )
    assert prod.id == "suite" and len(products.list_products()) == 1

    sdd = PostgresSddMemoryStore("postgresql://unused", conn=conn)
    sess = sdd.create_spec(
        project_id="p1",
        title="PG SDD",
        request_text="Add VAT",
        created_by="Alice",
        at="2026-12-12T00:00:00Z",
        spec_level=2,
        active_skills=("grill-me",),
    )
    assert sess.spec_id.startswith("spec_")
    assert len(sdd.list_specs("p1")) == 1
    assert len(sdd.list_specs()) == 1
    assert sdd.list_memory(project_id="p1") == []
    assert sdd.list_escalated_questions(project_ids={"p1"}) == []
    assert products.list_initiatives("suite") == []
    loaded = sdd.get_spec(sess.spec_id)
    assert loaded is not None and len(loaded[1]) >= 2
    assert any("%s" in sql for sql in conn.executed_sql)


def test_p0_k8s_runner_hardening_and_p1_proxy_wiring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAC_RUNNER", "kubernetes")
    monkeypatch.setenv("ASAC_LLM_PROXY_URL", "http://proxy:8095")
    r_k8s = runner_from_vars(tmp_path, {"runner_k8s_namespace": "asac-prod"})
    assert isinstance(r_k8s, KubernetesRunner)
    manifest = r_k8s.manifest("run_1", "dev")
    container = manifest["spec"]["containers"][0]  # type: ignore[index]
    assert container["imagePullPolicy"] == "IfNotPresent"
    env_map = {e["name"]: e.get("value") for e in container["env"]}
    assert env_map["ASAC_LLM_PROXY_URL"] == "http://proxy:8095"
    assert env_map["ANTHROPIC_BASE_URL"] == "http://proxy:8095"

    monkeypatch.setenv("ASAC_RUNNER", "docker")
    r_doc = runner_from_vars(tmp_path, {})
    assert isinstance(r_doc, DockerRunner)
    assert r_doc.env["ASAC_LLM_PROXY_URL"] == "http://proxy:8095"
    assert r_doc.env["ANTHROPIC_BASE_URL"] == "http://proxy:8095"


def test_p1_enterprise_vault_backends_k8s_hashicorp_and_aws(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Kubernetes CSI mounted secret file
    k8s_dir = tmp_path / "secrets"
    k8s_dir.mkdir()
    (k8s_dir / "forge_token").write_text("ghp_k8s_secret_123\n", encoding="utf-8")
    monkeypatch.setenv("ASAC_VAULT_BACKEND", "k8s")
    monkeypatch.setenv("ASAC_VAULT_K8S_DIR", str(k8s_dir))
    assert resolve_vault("${vault.forge_token}") == "ghp_k8s_secret_123"

    # 2. HashiCorp Vault KV v2 via mocked httpx transport
    monkeypatch.setenv("ASAC_VAULT_BACKEND", "hashicorp")
    monkeypatch.setenv("VAULT_ADDR", "https://vault.corp.internal")
    monkeypatch.setenv("VAULT_TOKEN", "hvs.testtoken")

    def _vault_handler(req: httpx.Request) -> httpx.Response:
        assert req.headers["X-Vault-Token"] == "hvs.testtoken"
        assert req.url.path == "/v1/secret/data/asac/forge/token"
        return httpx.Response(200, json={"data": {"data": {"value": "ghp_hv_456"}}})

    http_client = httpx.Client(transport=httpx.MockTransport(_vault_handler))
    assert resolve_vault("${vault.forge/token}", http_client=http_client) == "ghp_hv_456"

    # 3. AWS Secrets Manager via injected mock boto client
    monkeypatch.setenv("ASAC_VAULT_BACKEND", "aws")

    class _MockAws:
        def get_secret_value(self, SecretId: str) -> dict[str, str]:
            assert SecretId == "asac/forge_token"
            return {"SecretString": "ghp_aws_789"}

    assert resolve_vault("${vault.forge_token}", aws_client=_MockAws()) == "ghp_aws_789"

    # Invalid backend fails closed without leaking secrets
    monkeypatch.setenv("ASAC_VAULT_BACKEND", "unknown")
    with pytest.raises(VaultError, match="unknown ASAC_VAULT_BACKEND"):
        resolve_vault("${vault.forge_token}")


def test_p1_routing_api_skills_catalog_cosign_and_p2_sse_endpoints(
    sandbox_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAC_ENV", "dev")
    # Prepare a local FS skill registry entry to confirm aggregation alongside built-in skills
    fs_reg_dir = tmp_path / "skill-reg"
    src_skill = tmp_path / "my-skill"
    src_skill.mkdir()
    (src_skill / "SKILL.md").write_text("# Org Security Skill\n", encoding="utf-8")
    FilesystemRegistry(fs_reg_dir).publish(
        str(src_skill), "sec/owasp-check@1.0.0", kind="skill", description="OWASP audit"
    )
    monkeypatch.setenv("ASAC_REGISTRY_DIR", str(fs_reg_dir))

    # Fail-closed cosign check when binary is missing
    with pytest.raises(RegistryError, match="cosign"):
        verify_cosign("ghcr.io/acme/skill:1.0.0", cosign="")

    settings = PortalSettings(
        data_dir=seed_single(tmp_path / "portal-p1", sandbox_project / "asac.yaml"),
        dev_personas=PERSONAS,
        harness="fake",
        secure_cookie=False,
    )
    client = TestClient(create_app(settings), follow_redirects=False)
    assert client.get("/login?persona=admin").status_code == 303
    csrf = client.get("/api/v1/me").json()["csrf"]

    # P1.7: Skills Catalog API lists both registry & built-in skills
    catalog = client.get("/api/v1/registry/skills").json()
    refs = [c["ref"] for c in catalog]
    assert any("owasp-check" in r for r in refs)
    assert any(r.startswith("builtin://bootstrap/") for r in refs)

    # P1.5: L4 Routing GET/PUT persists to asac.vars.yaml
    put_r = client.put(
        "/api/v1/projects/default/routing",
        json={
            "project_id": "default",
            "critic_distinct": "provider",
            "llm_proxy_url": "http://proxy:8095",
            "rules": [
                {"step": "review", "provider": "openai", "model": "gpt-4.1", "base_url": None}
            ],
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert put_r.status_code == 200, put_r.text
    got_r = client.get("/api/v1/projects/default/routing").json()
    assert got_r["critic_distinct"] == "provider"
    assert got_r["llm_proxy_url"] == "http://proxy:8095"
    assert got_r["rules"][0]["step"] == "review" and got_r["rules"][0]["model"] == "gpt-4.1"

    # P2.9: Run SSE stream emits initial event: run and terminates cleanly on completed run
    manifest = load_manifest(sandbox_project / "asac.yaml")
    with open_store(sandbox_project, "default") as store:
        ctx = Context(
            manifest=manifest,
            pipeline_name="feature",
            store=store,
            harness_for=lambda _a, _r="": None,  # type: ignore[arg-type, return-value]
            root=sandbox_project,
        )
        create_run(ctx, "run_sse_1")
        store.set_run_status("run_sse_1", "completed")
    sse = client.get("/api/v1/projects/default/runs/run_sse_1/events?max_seconds=0.5")
    assert sse.status_code == 200
    assert sse.headers["content-type"].startswith("text/event-stream")
    assert "event: run" in sse.text and '"run_id": "run_sse_1"' in sse.text

    # P2.9: SpecStudio SSE stream emits status, chunks, and final done SpecDetailOut
    spec_r = client.post(
        "/api/v1/projects/default/specs",
        json={"title": "SSE Spec", "request": "Build promo code"},
        headers={"X-CSRF-Token": csrf},
    )
    assert spec_r.status_code == 201, spec_r.text
    sid = spec_r.json()["session"]["spec_id"]
    stream = client.post(
        f"/api/v1/projects/default/specs/{sid}/messages/stream",
        json={"content": "Use percentage discount capped at 50%"},
        headers={"X-CSRF-Token": csrf},
    )
    assert stream.status_code == 200
    assert stream.headers["content-type"].startswith("text/event-stream")
    assert "event: status" in stream.text and "event: done" in stream.text


def test_p1_worker_reconciles_l5_product_merge_after_on_completion(
    sandbox_project: Path, tmp_path: Path
) -> None:
    # Build a 1-step no-gate manifest so execute_run_request completes immediately
    (sandbox_project / "asac.yaml").write_text(
        """asac: { spec: "0.4", workspace: api }
providers: { llm: { source: asac/claude, version: "~> 1.0", config: {} } }
capabilities: { c: { description: d, evidence: [] } }
skills: { s: { ref: .asac/skills/spec.md, fulfils: c } }
agents: { a: { skill: s, provider: llm, harness: fake } }
pipelines:
  quick:
    steps:
      do: { capability: c, agent: a, mode: assist }
""",
        encoding="utf-8",
    )
    prod_store = SqliteProductStore(tmp_path / "prod.db")
    prod_store.create_product(
        Product(
            id="checkout",
            name="Checkout",
            description="API + Web",
            repos=(
                ProductRepo("api", publishes=("openapi",)),
                ProductRepo("web", merge_after=("api",)),
            ),
        ),
        at="2026-12-12T00:00:00Z",
    )
    init = prod_store.create_initiative(
        product_id="checkout",
        title="Add promo",
        request_text="Shared promo contract",
        created_by="Alice",
        at="2026-12-12T00:00:00Z",
        contract_text="openapi: 3.1",
    )
    from asac.engine.products import check_merge_allowed

    prod = prod_store.get_product("checkout")
    assert prod is not None
    ok_before, reasons_before = check_merge_allowed(prod, init, "web")
    assert ok_before is False and reasons_before

    class _Reg:
        def load(self, include_archived: bool = False) -> Directory:
            return Directory(
                "org",
                frozenset(),
                (Project("api", "API", sandbox_project / "asac.yaml"),),
            )

    class _OkRunner:
        def available(self) -> bool:
            return True

        def start(self, run_id: str, step_id: str) -> str:
            return "h"

        def exec(self, handle: str, argv: list[str], timeout: int) -> ExecResult:
            return ExecResult(0, "ok")

        def stop(self, handle: str) -> None:
            pass

    out = execute_run_request(
        RunRequest(pipeline="quick", run_id="r_api_1", harness="fake", project_id="api"),
        registry=_Reg(),  # type: ignore[arg-type]
        runner=_OkRunner(),
        products=prod_store,
    )
    assert int(out.code) == 0
    reloaded = prod_store.get_initiative(init.initiative_id)
    assert reloaded is not None
    ok_after, reasons_after = check_merge_allowed(prod, reloaded, "web")
    assert ok_after is True and reasons_after == []
    assert reloaded.status in ("active", "completed")
