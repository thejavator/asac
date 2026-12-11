"""Opt-in live Docker Compose smoke test against real containers (`compose.docker-e2e.yaml`).

Run manually or in a Docker-enabled CI job:
    ASAC_DOCKER_COMPOSE_LIVE=1 .venv/bin/python -m pytest tests/test_docker_compose_live.py -v
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent


def _docker_available() -> bool:
    if os.environ.get("ASAC_DOCKER_COMPOSE_LIVE") != "1":
        return False
    if shutil.which("docker") is None:
        return False
    res = subprocess.run(["docker", "info"], capture_output=True, check=False)
    return res.returncode == 0


pytestmark = pytest.mark.skipif(
    not _docker_available(),
    reason="set ASAC_DOCKER_COMPOSE_LIVE=1 with a running Docker daemon to run live compose E2E",
)


def _wait_health(url: str, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            r = httpx.get(url, timeout=2.0)
            if r.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(1.0)
    raise AssertionError(f"service did not become healthy at {url} within {timeout}s")


def test_compose_docker_e2e_stack_live_onboard_spec_and_worker(tmp_path: Path) -> None:
    repo_dir = tmp_path / "repo"
    state_dir = tmp_path / "state"
    shutil.copytree(ROOT / "examples" / "enterprise-showcase", repo_dir)
    shutil.copy(repo_dir / "asac.docker.yaml", repo_dir / "asac.yaml")
    state_dir.mkdir(parents=True)
    for p in (repo_dir, state_dir):
        p.chmod(0o777)

    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "ASAC Live E2E",
        "GIT_AUTHOR_EMAIL": "e2e@asac.local",
        "GIT_COMMITTER_NAME": "ASAC Live E2E",
        "GIT_COMMITTER_EMAIL": "e2e@asac.local",
    }
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, env=git_env)
    subprocess.run(["git", "add", "-A"], cwd=repo_dir, check=True, env=git_env)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, env=git_env)

    env = {
        **os.environ,
        "COMPOSE_PROJECT_NAME": f"asac_live_{os.getpid()}",
        "POSTGRES_PASSWORD": "live-test-password",
        "ASAC_PROJECT_DIR": str(repo_dir),
        "ASAC_HOST_STATE_DIR": str(state_dir),
        "ASAC_PORTAL_PORT": "18080",
        "ASAC_DAEMON_PORT": "18090",
        "ASAC_PROXY_PORT": "18095",
        "ASAC_HARNESS": "fake",
        "ASAC_RUNNER": "fake",
        "ASAC_SPEC_GRILLER_MODE": "deterministic",
        "ASAC_UPSTREAM_API_KEY": "dummy-upstream-key",
    }
    compose_file = str(ROOT / "compose.docker-e2e.yaml")
    try:
        subprocess.run(
            ["docker", "compose", "-f", compose_file, "--profile", "proxy", "up", "--build", "-d"],
            cwd=ROOT,
            env=env,
            check=True,
        )
        _wait_health("http://127.0.0.1:18080/healthz")
        _wait_health("http://127.0.0.1:18090/healthz")
        _wait_health("http://127.0.0.1:18095/healthz")

        with httpx.Client(base_url="http://127.0.0.1:18080", follow_redirects=False) as client:
            # Login as dev admin persona
            opts = client.get("/api/v1/login-options").json()
            admin_persona = next(p["id"] for p in opts["personas"] if "admin" in p["roles"])
            assert client.get(f"/login?persona={admin_persona}").status_code == 303
            csrf = client.get("/api/v1/me").json()["csrf"]

            # 1. Read-only /project returns clean 422 (never 500)
            ro_r = client.post(
                "/api/v1/projects/onboard",
                json={
                    "mode": "create",
                    "id": "should-fail-ro",
                    "name": "RO",
                    "target_dir": "/project/should-fail-ro",
                    "template": "bootstrap",
                },
                headers={"X-CSRF-Token": csrf},
            )
            assert ro_r.status_code == 422

            # 2. Empty target_dir succeeds inside shared /state/projects/demo-live
            ok_r = client.post(
                "/api/v1/projects/onboard",
                json={
                    "mode": "create",
                    "id": "demo-live",
                    "name": "Demo Live",
                    "target_dir": "",
                    "template": "bootstrap",
                },
                headers={"X-CSRF-Token": csrf},
            )
            assert ok_r.status_code == 201, ok_r.text

            # 3. Spec Studio works end-to-end
            spec_r = client.post(
                "/api/v1/projects/demo-live/specs",
                json={"title": "Live Spec", "request": "Verify live container spec studio"},
                headers={"X-CSRF-Token": csrf},
            )
            assert spec_r.status_code == 201, spec_r.text
    finally:
        subprocess.run(
            ["docker", "compose", "-f", compose_file, "--profile", "proxy", "down", "-v"],
            cwd=ROOT,
            env=env,
            check=False,
        )
