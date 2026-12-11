"""Zero-CLI Docker E2E stack tests: portal --enqueue, worker worktree bootstrap, DooD runner."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from asac.adapters import open_jobs
from asac.adapters.base import AdapterContext
from asac.adapters.claude_code import ClaudeCodeHarness
from asac.adapters.runner_local import DockerRunner, FakeRunner, runner_from_vars
from asac.engine.apply import create_run, execute
from asac.engine.run_state import RunState
from asac.engine.runtime import make_context, open_store
from asac.engine.worker import RunRequest, work_once
from asac.loader.load import load_manifest
from asac.portal.app import PortalSettings, create_app
from asac.portal.oidc import Identity
from asac.validate import Severity, validate
from tests.seed import seed_single

ROOT = Path(__file__).resolve().parents[1]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _make_git_project(tmp_path: Path) -> Path:
    proj = tmp_path / "repo"
    proj.mkdir()
    (proj / ".asac" / "skills").mkdir(parents=True)
    (proj / ".asac" / "skills" / "spec.md").write_text("# Spec skill\n", encoding="utf-8")
    (proj / ".asac" / "skills" / "review.md").write_text("# Review skill\n", encoding="utf-8")
    (proj / "asac.yaml").write_text(
        """
asac:
  spec: "0.4"
  workspace: docker-demo
providers:
  llm: { source: asac/claude, version: "~> 1.0", config: {} }
capabilities:
  spec_cap: { description: Write spec, evidence: [spec_done] }
  rev_cap:  { description: Review diff, evidence: [rev_done] }
evidenceTypes:
  spec_done: { description: Spec written }
  rev_done:  { description: Review done }
skills:
  spec:   { ref: .asac/skills/spec.md, fulfils: spec_cap }
  review: { ref: .asac/skills/review.md, fulfils: rev_cap }
agents:
  analyst:  { skill: spec, provider: llm, harness: fake }
  reviewer: { skill: review, provider: llm, harness: fake }
pipelines:
  feature:
    steps:
      requirements:
        capability: spec_cap
        agent: analyst
        mode: delegate
        execution: { runner: docker }
        producesEvidence: [spec_done]
        gate: { type: human, role: product_owner, timeout: 24h }
      review:
        capability: rev_cap
        agent: reviewer
        mode: delegate
        execution: { runner: docker }
        autonomy: readonly
        dependsOn: [requirements]
        requiresEvidence: [spec_done]
        producesEvidence: [rev_done]
""".lstrip(),
        encoding="utf-8",
    )
    # Seed an old REQUEST.md on main to verify a new run ALWAYS overwrites it in its worktree.
    (proj / "REQUEST.md").write_text("# Old merged request from issue #1\n", encoding="utf-8")
    _git(proj, "init", "-b", "main")
    _git(proj, "config", "user.name", "Test")
    _git(proj, "config", "user.email", "test@example.com")
    _git(proj, "add", "-A")
    _git(proj, "commit", "-m", "init")
    return proj


# ── 1. DockerRunner DooD path translation, non-root guard & env overrides ────────────────────────


def test_docker_runner_translates_dood_state_path_and_user(tmp_path: Path) -> None:
    container_state = tmp_path / "container-state"
    worktree = container_state / "enterprise" / "worktrees" / "run_1"
    worktree.mkdir(parents=True)
    host_state = Path("/host/asac-state")

    runner = DockerRunner(
        tmp_path,
        docker="docker",
        cpus="2",
        memory="2g",
        network="bridge",
        user="10001:10001",
        worktree_for=lambda _rid: worktree,
        container_state_dir=container_state,
        host_state_dir=host_state,
    )
    cmd = runner.command("run_1", "requirements")
    joined = " ".join(cmd)
    assert "--user 10001:10001" in joined
    assert "--tmpfs /tmp:rw,size=256m,mode=1777" in joined
    assert "--cpus 2" in joined
    assert "--memory 2g" in joined
    assert "source=/host/asac-state/enterprise/worktrees/run_1,target=/work" in joined


@pytest.mark.parametrize("bad_user", ["", "0", "0:0", "root", "root:root", " 0:10001 "])
def test_docker_runner_refuses_root_user(tmp_path: Path, bad_user: str) -> None:
    with pytest.raises(ValueError, match="root"):
        DockerRunner(tmp_path, docker="docker", user=bad_user)


def test_runner_from_vars_honours_env_overrides_and_skips_empty_vars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAC_RUNNER", "docker")
    monkeypatch.setenv("ASAC_RUNNER_IMAGE", "asac-agent:9.9.9")
    monkeypatch.setenv("ASAC_RUNNER_NETWORK", "bridge")
    monkeypatch.setenv("ASAC_RUNNER_CPUS", "2")
    monkeypatch.setenv("ASAC_RUNNER_MEMORY", "2g")
    monkeypatch.setenv("ASAC_RUNNER_USER", "10001:10001")
    monkeypatch.setenv("ASAC_STATE_DIR", str(tmp_path / "cstate"))
    monkeypatch.setenv("ASAC_HOST_STATE_DIR", "/host/state")
    monkeypatch.setenv("ASAC_RUNNER_ENV", "ANTHROPIC_API_KEY,ANTHROPIC_BASE_URL,MISSING_VAR")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-live-secret")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "")  # empty env var from docker compose default
    monkeypatch.delenv("MISSING_VAR", raising=False)

    runner = runner_from_vars(tmp_path, {})
    assert isinstance(runner, DockerRunner)
    assert runner.image == "asac-agent:9.9.9"
    assert runner.network == "bridge"
    assert runner.cpus == "2"
    assert runner.memory == "2g"
    assert runner.user == "10001:10001"
    assert runner.env == {"ANTHROPIC_API_KEY": "sk-live-secret"}
    assert runner.host_state_dir == Path("/host/state")


# ── 2. ClaudeCodeHarness delegate + autonomy: readonly ───────────────────────────────────────────


def test_claude_code_delegate_with_readonly_runs_in_plan_mode(tmp_path: Path) -> None:
    proj = _make_git_project(tmp_path)
    manifest = load_manifest(proj / "asac.yaml")
    ctx = AdapterContext(manifest=manifest, root=proj, work=proj, state_dir=tmp_path / "state")
    harness = ClaudeCodeHarness(ctx)
    harness.mount("review")
    harness.permissions("readonly")

    res = harness.run(
        {
            "step": "review",
            "capability": "rev_cap",
            "agent": "reviewer",
            "mode": "delegate",
            "skill": "review",
            "produces": ["rev_done"],
        },
        {"run_id": "run_r1", "pipeline": "feature"},
    )
    assert res["status"] == "delegated"
    argv = res["exec"]
    assert isinstance(argv, list)
    assert argv[0] == "claude"
    idx = argv.index("--permission-mode")
    assert argv[idx + 1] == "plan"
    assert ".claude/skills/review/SKILL.md" in argv[2]
    assert "asac submit" not in argv[2]
    assert "Do NOT run `asac` or `git commit`" in argv[2]


# ── 3. Zero-CLI E2E: Portal (--enqueue) -> Worker -> Portal Approve -> Worker complete ───────────


def test_zero_cli_portal_enqueue_to_worker_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _make_git_project(tmp_path)
    state_root = tmp_path / "shared-state"
    monkeypatch.setenv("ASAC_ENV", "dev")
    monkeypatch.setenv("ASAC_STATE_DIR", str(state_root))
    monkeypatch.setenv("ASAC_RUNNER", "fake")
    monkeypatch.setenv("ASAC_ISOLATE", "1")

    data_dir = seed_single(tmp_path / "portal-data", proj / "asac.yaml", project_id="enterprise")
    personas = {
        "po": Identity("dev-po", "Dev PO", frozenset({"product_owner"})),
    }
    app = create_app(
        PortalSettings(
            data_dir=data_dir,
            dev_personas=personas,
            harness="fake",
            secure_cookie=False,
            run_inline=True,
            enqueue_runs=True,
        )
    )
    client = TestClient(app)

    # 1. PO logs in and starts a run with a Request from the portal (zero CLI)
    assert client.get("/login?persona=po", follow_redirects=False).status_code == 303
    me = client.get("/api/v1/me").json()
    csrf = me["csrf"]
    resp = client.post(
        "/api/v1/projects/enterprise/runs",
        json={"pipeline": "feature", "request": "Ajouter le calcul de TVA a 20%"},
        headers={"X-CSRF-Token": csrf},
    )
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]

    # Portal MUST NOT have created a git worktree (keeps /project:ro safe)
    with open_store(proj / "asac.yaml", "enterprise") as store:
        state_before_worker = RunState(store.audit(run_id))
        assert state_before_worker.workspace is None
        assert any(a.action == "run.enqueued" for a in store.audit(run_id))
    assert (state_root / "enterprise" / "briefs" / run_id / "REQUEST.md").is_file()

    # 2. Worker picks up the queued job, bootstraps the git worktree + REQUEST.md, runs step 1
    def run_job(req: RunRequest):  # type: ignore[no-untyped-def]
        manifest = load_manifest(proj / "asac.yaml")
        with open_store(proj / "asac.yaml", req.project_id) as store:
            ctx = make_context(
                manifest,
                req.pipeline,
                store,
                proj,
                req.harness,
                project=req.project_id,
                runner=FakeRunner(),
            )
            create_run(ctx, req.run_id, request=req.request)
            return execute(ctx, req.run_id)

    queue = open_jobs(proj, "enterprise")
    try:
        done1 = work_once(queue, run_job)
        assert done1 is not None and done1.run_id == run_id and "waiting for gate" in done1.result

        # Worktree was bootstrapped by worker and carries REQUEST.md
        wt = state_root / "enterprise" / "worktrees" / run_id
        assert wt.is_dir()
        assert "TVA" in (wt / "REQUEST.md").read_text(encoding="utf-8")

        # 3. PO approves the requirements gate in the portal -> enqueues resume job for worker
        gate_id = f"gate_{run_id}_requirements"
        dec = client.post(
            f"/api/v1/projects/enterprise/gates/{gate_id}/decision",
            json={"decision": "approve", "note": "Spec OK"},
            headers={"X-CSRF-Token": csrf},
        )
        assert dec.status_code == 200, dec.text

        # 4. Worker picks up the resume job and completes the readonly delegated review step
        done2 = work_once(queue, run_job)
        assert done2 is not None and done2.run_id == run_id and "completed" in done2.result
    finally:
        queue.close()

    with open_store(proj / "asac.yaml", "enterprise") as store:
        assert store.get_run(run_id).status == "completed"


# ── 4. Compose, Dockerfile & Showcase Docker manifest invariants ─────────────────────────────────


def test_docker_e2e_compose_and_dockerfile_security_invariants() -> None:
    compose = yaml.safe_load((ROOT / "compose.docker-e2e.yaml").read_text(encoding="utf-8"))
    services = compose["services"]
    assert set(services) == {"postgres", "portal", "daemon", "worker", "proxy"}

    # Optional governed LLM proxy sidecar (Phase 5): profile-gated, read-only, cap_drop ALL
    proxy = services["proxy"]
    assert proxy["profiles"] == ["proxy"]
    assert proxy["read_only"] is True
    assert proxy["cap_drop"] == ["ALL"]
    assert proxy["build"]["target"] == "runtime"

    # Portal and daemon: read-only, cap_drop ALL, /project:ro, --enqueue, NO docker.sock, NO LLM key
    for name in ("portal", "daemon"):
        svc = services[name]
        assert svc["read_only"] is True
        assert svc["cap_drop"] == ["ALL"]
        assert "--enqueue" in svc["command"]
        assert svc["build"]["target"] == "runtime"
        vols = " ".join(svc["volumes"])
        assert "/project:ro" in vols
        assert "docker.sock" not in vols
        assert "ANTHROPIC_API_KEY" not in svc["environment"]

    # Worker: isolated target: worker, holds docker.sock and non-root agent user
    worker = services["worker"]
    assert worker["build"]["target"] == "worker"
    assert worker["cap_drop"] == ["ALL"]
    assert any("docker.sock" in v for v in worker["volumes"])
    assert worker["environment"]["ASAC_RUNNER_USER"] == "10001:10001"

    # Dockerfile: git in runtime (no docker-cli), docker-cli only in worker stage
    df = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    runtime_section, worker_section = df.split("FROM runtime AS worker", 1)
    assert "git" in runtime_section
    assert "docker-cli" not in runtime_section
    assert "docker-cli" in worker_section


def test_enterprise_showcase_docker_manifest_is_valid_and_fully_delegated() -> None:
    path = ROOT / "examples" / "enterprise-showcase" / "asac.docker.yaml"
    manifest = load_manifest(path)
    issues = validate(manifest, path.parent)
    errors = [i for i in issues if i.severity == Severity.ERROR]
    assert errors == [], f"unexpected validation errors: {errors}"
    for pname in ("feature", "bugfix-tdd"):
        for sid, step in manifest.pipelines[pname].steps.items():
            assert step.mode == "delegate", f"{pname}.{sid} must be delegate"
            assert step.execution is not None and step.execution.runner == "docker"


def test_github_open_change_request_is_idempotent_on_422() -> None:
    import httpx

    from asac.adapters.forge_http import GitHubForge

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/repos/acme/app/pulls":
            return httpx.Response(422, json={"message": "A pull request already exists"})
        if request.method == "GET" and request.url.path == "/repos/acme/app/pulls":
            assert request.url.params["head"] == "acme:asac/run_1"
            assert request.url.params["base"] == "main"
            return httpx.Response(
                200,
                json=[
                    {
                        "number": 3,
                        "html_url": "https://github.com/acme/app/pull/3",
                        "head": {"ref": "asac/run_1"},
                        "base": {"ref": "main"},
                        "state": "open",
                        "merged_at": None,
                        "user": {"login": "bot"},
                    }
                ],
            )
        return httpx.Response(404)

    forge = GitHubForge(
        "acme/app",
        "tok",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    cr = forge.open_change_request("asac/run_1", "main", "Add discount", "desc")
    assert cr.id == "3"
    assert cr.url == "https://github.com/acme/app/pull/3"


def test_extract_readable_output_recovers_truncated_claude_json() -> None:
    from asac.portal.decision import _extract_readable_output

    truncated = (
        '{"type":"result","is_error":false,'
        '"result":"**`app/billing.py`**\\n- Added apply_discount",'
        '"duration_ms":41474,"q\n[truncated]'
    )
    out = _extract_readable_output(truncated)
    assert out == "**`app/billing.py`**\n- Added apply_discount"


def test_sqlite_state_store_is_thread_safe_under_concurrent_reads_and_writes(
    tmp_path: Path,
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from asac.adapters.state_sqlite import SqliteStateStore

    store = SqliteStateStore(tmp_path / "state.db")
    try:
        store.create_run("r1", "feature", "2026-01-01T00:00:00Z")

        def worker(idx: int) -> None:
            for step in range(20):
                store.set_step_status("r1", f"s{idx}", "running")
                store.append_audit(
                    "r1",
                    "cli",
                    "step.tick",
                    "2026-01-01T00:00:00Z",
                    f"s{idx}",
                    str(step),
                )
                rows = store.audit("r1")
                assert rows

        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = [pool.submit(worker, i) for i in range(6)]
            for f in futs:
                f.result()
        assert len(store.audit("r1")) == 120
    finally:
        store.close()
