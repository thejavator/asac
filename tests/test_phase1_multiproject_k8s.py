"""Phase 1 tests: PostgresProjectRegistry, dynamic multi-project worker, and K8s runner."""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from asac.adapters import AdapterNotAvailable, open_jobs, open_projects
from asac.adapters.projects_postgres import PostgresProjectRegistry
from asac.adapters.projects_sqlite import SqliteProjectRegistry
from asac.adapters.runner_k8s import KubernetesRunner, _pack_worktree, _unpack_worktree
from asac.adapters.runner_local import FakeRunner, runner_from_vars
from asac.engine.runtime import store_for
from asac.engine.worker import (
    RunRequest,
    enqueue_run,
    execute_run_request,
    resolve_project,
    work_once,
)
from asac.ports.projects import Project, ProjectError

ROOT = Path(__file__).resolve().parents[1]


class _FakePgCursor:
    def __init__(self, cur: sqlite3.Cursor) -> None:
        self._cur = cur

    @property
    def rowcount(self) -> int:
        return self._cur.rowcount

    def fetchone(self) -> Any:
        return self._cur.fetchone()

    def fetchall(self) -> list[Any]:
        return self._cur.fetchall()


class _FakePgConn:
    """In-memory SQLite shim translating %s / BIGSERIAL / EXCLUDED for PostgresProjectRegistry."""

    def __init__(self) -> None:
        self._db = sqlite3.connect(":memory:")
        self._seq = 0

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> _FakePgCursor:
        translated = (
            sql.replace("BIGSERIAL", "INTEGER")
            .replace("%s", "?")
            .replace("EXCLUDED.", "excluded.")
            .replace("FALSE", "0")
            .replace("TRUE", "1")
        )
        cur = self._db.execute(translated, params)
        return _FakePgCursor(cur)

    def close(self) -> None:
        self._db.close()


def test_postgres_project_registry_full_crud_contract(tmp_path: Path) -> None:
    reg = PostgresProjectRegistry("postgresql://unused", conn=_FakePgConn())
    try:
        d0 = reg.load()
        assert d0.organization == "Organization"
        assert d0.projects == ()

        p1 = Project("alpha", "Alpha", tmp_path / "alpha" / "asac.yaml", team="core", repo="r1")
        reg.create(p1)
        with pytest.raises(ProjectError, match="already exists"):
            reg.create(p1)

        reg.set_organization("Acme Corp", frozenset({"auditor", "manager"}))
        reg.update(
            Project(
                "alpha",
                "Alpha Renamed",
                p1.manifest,
                team="platform",
                repo="r2",
                access=frozenset({"dev"}),
            )
        )
        d1 = reg.load()
        assert d1.organization == "Acme Corp"
        assert d1.org_roles == frozenset({"auditor", "manager"})
        assert len(d1.projects) == 1
        assert d1.projects[0].name == "Alpha Renamed"
        assert d1.projects[0].access == frozenset({"dev"})

        reg.set_archived("alpha", True)
        assert reg.load().projects == ()
        assert len(reg.load(include_archived=True).projects) == 1

        with pytest.raises(ProjectError, match="unknown project"):
            reg.set_archived("missing", False)
    finally:
        reg.close()


def test_open_projects_selects_sqlite_by_default_and_validates_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ASAC_STATE_URL", raising=False)
    reg = open_projects(tmp_path / "portal-data")
    assert isinstance(reg, SqliteProjectRegistry)

    monkeypatch.setenv("ASAC_STATE_URL", "mysql://invalid")
    with pytest.raises(AdapterNotAvailable, match="postgresql://"):
        open_projects(tmp_path / "portal-data")


def test_dynamic_multiproject_worker_executes_two_projects_without_static_manifest(
    sandbox_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-01-01T00:00:00Z")
    monkeypatch.setenv("ASAC_STATE_DIR", str(tmp_path / "state"))

    proj_a = tmp_path / "alpha"
    proj_b = tmp_path / "beta"
    shutil.copytree(sandbox_project, proj_a)
    shutil.copytree(sandbox_project, proj_b)

    registry = SqliteProjectRegistry(tmp_path / "portal-admin.db")
    registry.create(Project("alpha", "Alpha", proj_a / "asac.yaml"))
    registry.create(Project("beta", "Beta", proj_b / "asac.yaml"))

    assert resolve_project(registry, "alpha") is not None
    with pytest.raises(ValueError, match="unknown or archived"):
        resolve_project(registry, "missing")

    queue = open_jobs(tmp_path)
    try:
        enqueue_run(queue, RunRequest("feature", "run_a1", harness="fake", project_id="alpha"))
        enqueue_run(queue, RunRequest("feature", "run_b1", harness="fake", project_id="beta"))

        def run_job(req: RunRequest):  # type: ignore[no-untyped-def]
            return execute_run_request(req, registry=registry, runner=FakeRunner())

        d1 = work_once(queue, run_job)
        d2 = work_once(queue, run_job)
        assert d1 is not None and d1.run_id == "run_a1" and "waiting for gate" in d1.result
        assert d2 is not None and d2.run_id == "run_b1" and "waiting for gate" in d2.result
    finally:
        queue.close()

    # Each project received its own isolated state store
    store_a = store_for(proj_a / "asac.yaml", "alpha")
    store_b = store_for(proj_b / "asac.yaml", "beta")
    try:
        assert [r.run_id for r in store_a.list_runs()] == ["run_a1"]
        assert [r.run_id for r in store_b.list_runs()] == ["run_b1"]
    finally:
        store_a.close()
        store_b.close()


def test_k8s_runner_hardening_tmp_seccomp_deadline_and_openshift_uid(tmp_path: Path) -> None:
    r = KubernetesRunner(
        "asac-agent:0.1.0", secret="asac-agent-llm", env={"ANTHROPIC_API_KEY": "sk"}
    )
    spec = r.manifest("run_1", "development")
    pod: Any = spec["spec"]
    c = pod["containers"][0]

    assert pod["activeDeadlineSeconds"] == 3600
    assert pod["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    assert {"name": "HOME", "value": "/tmp"} in c["env"]
    assert {"name": "TMPDIR", "value": "/tmp"} in c["env"]
    assert any(vm["mountPath"] == "/tmp" for vm in c["volumeMounts"])
    assert any(
        v["name"] == "work" and v["emptyDir"]["sizeLimit"] == "512Mi" for v in pod["volumes"]
    )

    # OpenShift arbitrary UID mode omits fixed runAsUser / fsGroup
    r_ocp = runner_from_vars(
        tmp_path,
        {"runner_kind": "kubernetes", "runner_k8s_uid": "openshift", "runner_k8s_namespace": "ocp"},
    )
    assert isinstance(r_ocp, KubernetesRunner)
    ocp_pod: Any = r_ocp.manifest("run_1", "dev")["spec"]
    assert "runAsUser" not in ocp_pod["containers"][0]["securityContext"]
    assert "fsGroup" not in ocp_pod["securityContext"]


def test_k8s_runner_worktree_tar_sync_roundtrip_and_traversal_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = tmp_path / "wt"
    (wt / ".git").mkdir(parents=True)
    (wt / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (wt / "app.py").write_text("x = 1\n")

    packed = _pack_worktree(wt)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    _unpack_worktree(packed, out_dir)
    assert (out_dir / "app.py").read_text() == "x = 1\n"
    assert not (out_dir / ".git").exists()

    # Sync-in & sync-out during start() and exec()
    updated_src = tmp_path / "pod_work"
    updated_src.mkdir()
    (updated_src / "app.py").write_text("x = 42\n")
    (updated_src / "SPEC.md").write_text("# Spec\n")
    updated_tar = _pack_worktree(updated_src)

    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[Any]:
        calls.append(cmd)
        if "tar" in cmd and "-cf" in cmd:
            return subprocess.CompletedProcess(cmd, 0, updated_tar, b"")
        return subprocess.CompletedProcess(cmd, 0, "ok", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    r = KubernetesRunner("img:1", kubectl="kubectl", worktree_for=lambda rid: wt)
    handle = r.start("r1", "dev")
    res = r.exec(handle, ["echo", "hi"], 10)
    r.stop(handle)
    assert res.exit_code == 0
    assert (wt / "app.py").read_text() == "x = 42\n"
    assert (wt / "SPEC.md").read_text() == "# Spec\n"
    # Host .git metadata was never touched
    assert (wt / ".git" / "HEAD").read_text() == "ref: refs/heads/main\n"


def test_kubernetes_manifests_include_worker_rbac_and_step_network_policy() -> None:
    docs = list(yaml.safe_load_all((ROOT / "deploy" / "kubernetes" / "asac.yaml").read_text()))
    by_kind_name = {(d["kind"], d["metadata"]["name"]): d for d in docs if d}

    assert ("ServiceAccount", "asac-worker") in by_kind_name
    assert ("RoleBinding", "asac-worker") in by_kind_name

    # Least-privilege RBAC: pods + pods/exec ONLY, never secrets
    role = by_kind_name[("Role", "asac-worker")]
    resources = {r for rule in role["rules"] for r in rule["resources"]}
    assert resources == {"pods", "pods/exec"}

    # Worker runs dynamically in --multi-project mode with Kubernetes runner
    worker_dep = by_kind_name[("Deployment", "asac-worker")]
    wc = worker_dep["spec"]["template"]["spec"]["containers"][0]
    assert "--multi-project" in wc["args"]
    assert wc["securityContext"]["readOnlyRootFilesystem"] is True
    assert wc["securityContext"]["allowPrivilegeEscalation"] is False

    # NetworkPolicy blocks ingress and metadata IP 169.254.0.0/16 on step pods
    netpol = by_kind_name[("NetworkPolicy", "asac-step-isolation")]
    assert netpol["spec"]["podSelector"]["matchLabels"] == {"app": "asac-step"}
    assert netpol["spec"]["ingress"] == []
    egress_except = netpol["spec"]["egress"][1]["to"][0]["ipBlock"]["except"]
    assert "169.254.0.0/16" in egress_except
