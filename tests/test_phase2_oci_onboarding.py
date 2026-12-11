"""Phase 2 tests: OciRegistry (OCI Distribution v1.1), Forge repo ops, bootstrap & Day-0 onboard."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from asac.adapters.forge_http import GitHubForge, GitLabForge
from asac.adapters.registry_fs import RegistryError
from asac.adapters.registry_oci import OCI_MANIFEST_MEDIA, OciRegistry
from asac.loader.load import load_manifest
from asac.portal.app import PortalSettings, create_app
from asac.portal.oidc import Identity
from asac.templates.render import render_template
from asac.validate.checks import Severity, validate
from tests.seed import seed_single


def _ed25519_keypair() -> tuple[bytes, bytes]:
    priv = Ed25519PrivateKey.generate()
    priv_pem = priv.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return priv_pem, pub_pem


class _FakeOciServer:
    """Minimal in-memory OCI Distribution v1.1 mock for httpx.MockTransport."""

    def __init__(self) -> None:
        self.blobs: dict[tuple[str, str], bytes] = {}
        self.manifests: dict[tuple[str, str], bytes] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        m_blob = re.fullmatch(r"/v2/(.+)/blobs/(sha256:[0-9a-f]{64})", path)
        if m_blob:
            key = (m_blob.group(1), m_blob.group(2))
            if request.method == "HEAD":
                return httpx.Response(200 if key in self.blobs else 404)
            if request.method == "GET":
                if key not in self.blobs:
                    return httpx.Response(404)
                return httpx.Response(200, content=self.blobs[key])
        m_init = re.fullmatch(r"/v2/(.+)/blobs/uploads/", path)
        if m_init and request.method == "POST":
            return httpx.Response(
                202, headers={"Location": f"/v2/{m_init.group(1)}/blobs/uploads/1"}
            )
        m_put = re.fullmatch(r"/v2/(.+)/blobs/uploads/1", path)
        if m_put and request.method == "PUT":
            digest = request.url.params.get("digest", "")
            self.blobs[(m_put.group(1), digest)] = request.content
            return httpx.Response(201, headers={"Docker-Content-Digest": digest})
        m_man = re.fullmatch(r"/v2/(.+)/manifests/([^/]+)", path)
        if m_man:
            key = (m_man.group(1), m_man.group(2))
            if request.method == "PUT":
                self.manifests[key] = request.content
                return httpx.Response(201)
            if request.method == "GET":
                if key not in self.manifests:
                    return httpx.Response(404)
                return httpx.Response(
                    200, content=self.manifests[key], headers={"Content-Type": OCI_MANIFEST_MEDIA}
                )
        return httpx.Response(404)


def test_oci_registry_publish_search_resolve_and_fail_closed_verification(tmp_path: Path) -> None:
    priv_pem, pub_pem = _ed25519_keypair()
    _, other_pub_pem = _ed25519_keypair()
    server = _FakeOciServer()
    client = httpx.Client(
        base_url="https://oci.example", transport=httpx.MockTransport(server.handler)
    )

    src = tmp_path / "src-skill"
    src.mkdir()
    (src / "SKILL.md").write_text("# Spec skill\n", encoding="utf-8")

    reg = OciRegistry(
        "https://oci.example",
        tmp_path / "cache",
        namespace="acme",
        public_key_pem=pub_pem,
        private_key_pem=priv_pem,
        client=client,
    )
    pub = reg.publish(str(src), "platform/spec@1.0.0", kind="skill", description="SDD spec skill")
    assert pub.digest.startswith("sha256:")
    assert reg.search("spec") == ["platform/spec@1.0.0"]

    # Resolve with matching public key succeeds and verifies tree digest
    res = reg.resolve(f"platform/spec@1.0.0#{pub.digest}")
    assert res.digest == pub.digest
    assert (Path(res.path) / "SKILL.md").read_text(encoding="utf-8") == "# Spec skill\n"

    # Wrong public key -> fail-closed
    bad_reg = OciRegistry(
        "https://oci.example",
        tmp_path / "cache-bad",
        namespace="acme",
        public_key_pem=other_pub_pem,
        client=client,
    )
    with pytest.raises(RegistryError, match="invalid Ed25519 signature"):
        bad_reg.resolve("platform/spec@1.0.0")

    # Tampered blob -> fail-closed digest mismatch
    for k in list(server.blobs):
        if k[0] == "acme/platform/spec" and server.blobs[k] != b"{}":
            tampered = b"corrupted"
            assert hashlib.sha256(tampered).hexdigest() != k[1].split(":")[1]
            server.blobs[k] = tampered
    with pytest.raises(RegistryError, match="digest mismatch"):
        reg.resolve("platform/spec@1.0.0")


def test_forge_list_and_create_repositories_github_and_gitlab() -> None:
    def gh_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/orgs/acme/repos":
            return httpx.Response(
                200,
                json=[
                    {
                        "full_name": "acme/api",
                        "name": "api",
                        "html_url": "https://gh/acme/api",
                        "default_branch": "main",
                        "private": True,
                    }
                ],
            )
        if request.method == "POST" and request.url.path == "/orgs/acme/repos":
            return httpx.Response(
                201,
                json={
                    "full_name": "acme/new-svc",
                    "name": "new-svc",
                    "html_url": "https://gh/acme/new-svc",
                    "default_branch": "main",
                    "private": True,
                },
            )
        return httpx.Response(404)

    gh = GitHubForge(
        "acme/api", "tok", client=httpx.Client(transport=httpx.MockTransport(gh_handler))
    )
    assert [r.full_name for r in gh.list_repositories("acme")] == ["acme/api"]
    created = gh.create_repository("new-svc", org="acme", description="New service")
    assert created.full_name == "acme/new-svc"

    def gl_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/api/v4/projects":
            return httpx.Response(
                200,
                json=[
                    {
                        "path_with_namespace": "acme/web",
                        "name": "web",
                        "web_url": "https://gl/acme/web",
                        "default_branch": "main",
                        "visibility": "private",
                    }
                ],
            )
        if request.method == "POST" and request.url.path == "/api/v4/projects":
            return httpx.Response(
                201,
                json={
                    "path_with_namespace": "acme/new-gl",
                    "name": "new-gl",
                    "web_url": "https://gl/acme/new-gl",
                    "default_branch": "main",
                    "visibility": "private",
                },
            )
        return httpx.Response(404)

    gl = GitLabForge(
        "acme/web", "tok", client=httpx.Client(transport=httpx.MockTransport(gl_handler))
    )
    assert [r.full_name for r in gl.list_repositories()] == ["acme/web"]
    gl_created = gl.create_repository("new-gl")
    assert gl_created.full_name == "acme/new-gl"


def test_bootstrap_golden_path_template_validates_cleanly(tmp_path: Path) -> None:
    files = render_template("bootstrap", "billing-core")
    assert "asac.yaml" in files
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    manifest = load_manifest(tmp_path / "asac.yaml")
    errors = [i for i in validate(manifest, tmp_path) if i.severity == Severity.ERROR]
    assert errors == []
    assert "bootstrap" in manifest.pipelines


def test_portal_templates_and_day0_onboard_create_and_import(
    sandbox_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAC_ENV", "dev")
    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-01-15T12:00:00Z")
    personas = {
        "admin": Identity("adm", "Admin", frozenset({"admin"})),
        "dev": Identity("dev", "Developer", frozenset({"developer"})),
    }
    settings = PortalSettings(
        data_dir=seed_single(tmp_path / "portal-data", sandbox_project / "asac.yaml"),
        dev_personas=personas,
        harness="fake",
        secure_cookie=False,
    )
    client = TestClient(create_app(settings), follow_redirects=False)

    # Non-admin can list templates but cannot onboard
    assert client.get("/login?persona=dev").status_code == 303
    tpls = client.get("/api/v1/registry/templates")
    assert tpls.status_code == 200
    assert {t["id"] for t in tpls.json()} >= {"feature", "bugfix-tdd", "bootstrap", "minimal"}
    dev_csrf = client.get("/api/v1/me").json()["csrf"]
    refused = client.post(
        "/api/v1/projects/onboard",
        json={
            "mode": "create",
            "id": "nope",
            "name": "Nope",
            "target_dir": str(tmp_path / "nope"),
            "template": "bootstrap",
        },
        headers={"X-CSRF-Token": dev_csrf},
    )
    assert refused.status_code == 403

    # Admin creates a new project from the bootstrap Golden Path
    assert client.get("/login?persona=admin").status_code == 303
    adm_csrf = client.get("/api/v1/me").json()["csrf"]
    new_dir = tmp_path / "billing-new"
    res = client.post(
        "/api/v1/projects/onboard",
        json={
            "mode": "create",
            "id": "billing-new",
            "name": "Billing New",
            "target_dir": str(new_dir),
            "template": "bootstrap",
            "team": "finops",
        },
        headers={"X-CSRF-Token": adm_csrf},
    )
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["project"]["id"] == "billing-new"
    assert "asac.yaml" in body["files_created"]
    assert (new_dir / "asac.yaml").is_file()

    # Admin imports an existing directory without asac.yaml -> auto-scaffolds and registers
    legacy_dir = tmp_path / "legacy-app"
    legacy_dir.mkdir()
    (legacy_dir / "README.md").write_text("# Legacy\n")
    imp = client.post(
        "/api/v1/projects/onboard",
        json={
            "mode": "import",
            "id": "legacy-app",
            "name": "Legacy App",
            "target_dir": str(legacy_dir),
            "template": "feature",
        },
        headers={"X-CSRF-Token": adm_csrf},
    )
    assert imp.status_code == 201, imp.text
    assert imp.json()["status"] == "imported"
    assert (legacy_dir / "asac.yaml").is_file()

    # All 3 projects now visible in /api/v1/projects
    all_ids = {p["id"] for p in client.get("/api/v1/projects").json()}
    assert {"default", "billing-new", "legacy-app"} <= all_ids

    # Empty target_dir defaults to ASAC_STATE_DIR/projects/<id> (writable in Docker) + git init
    state_dir = tmp_path / "shared-state"
    monkeypatch.setenv("ASAC_STATE_DIR", str(state_dir))
    auto_res = client.post(
        "/api/v1/projects/onboard",
        json={
            "mode": "create",
            "id": "demo-day0",
            "name": "Demo Day0",
            "target_dir": "",
            "template": "bootstrap",
        },
        headers={"X-CSRF-Token": adm_csrf},
    )
    assert auto_res.status_code == 201, auto_res.text
    assert (state_dir / "projects" / "demo-day0" / "asac.yaml").is_file()
    assert (state_dir / "projects" / "demo-day0" / ".git").is_dir()

    # Read-only target directory returns clean 422 (never 500) with actionable hint
    ro_parent = tmp_path / "readonly-mount"
    ro_parent.mkdir()
    ro_parent.chmod(0o555)
    try:
        ro_res = client.post(
            "/api/v1/projects/onboard",
            json={
                "mode": "create",
                "id": "ro-fail",
                "name": "RO Fail",
                "target_dir": str(ro_parent / "ro-fail"),
                "template": "bootstrap",
            },
            headers={"X-CSRF-Token": adm_csrf},
        )
        assert ro_res.status_code == 422, ro_res.text
        assert "cannot write to" in ro_res.text
    finally:
        ro_parent.chmod(0o755)
