"""Opt-in real-cluster Kubernetes E2E smoke test for KubernetesRunner & deploy manifests.

Skipped by default in offline CI; run against any real kind/k3s/OpenShift cluster with:
    ASAC_TEST_K8S_LIVE=1 ASAC_K8S_NAMESPACE=asac ASAC_K8S_IMAGE=python:3.13-slim \\
      pytest tests/test_k8s_live.py -v
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from asac.adapters.runner_k8s import KubernetesRunner

pytestmark = pytest.mark.skipif(
    os.environ.get("ASAC_TEST_K8S_LIVE") != "1",
    reason="Set ASAC_TEST_K8S_LIVE=1 against a live Kubernetes cluster to run",
)


def test_k8s_runner_live_pod_sync_isolation_and_cleanup(tmp_path: Path) -> None:
    ns = os.environ.get("ASAC_K8S_NAMESPACE", "asac")
    image = os.environ.get("ASAC_K8S_IMAGE", "python:3.13-slim")
    context = os.environ.get("ASAC_K8S_CONTEXT") or None
    worktree = tmp_path / "wt"
    worktree.mkdir()
    (worktree / "hello.txt").write_text("from-host\n", encoding="utf-8")

    runner = KubernetesRunner(
        image=image,
        namespace=ns,
        context=context,
        worktree_for=lambda _rid: worktree,
        run_as_user=None if os.environ.get("ASAC_RUNNER_K8S_UID") == "openshift" else 10001,
    )
    assert runner.available(), f"kubectl cannot create pods in namespace '{ns}'"

    handle = runner.start("e2e-live-1", "smoke")
    try:
        res = runner.exec(
            handle,
            [
                "sh",
                "-c",
                "test \"$(cat /work/hello.txt)\" = 'from-host' "
                "&& echo 'from-pod' > /work/out.txt "
                "&& id -u",
            ],
            timeout=60,
        )
        assert res.exit_code == 0, res.stderr
        assert int(res.stdout.strip()) != 0, "step pod must never run as UID 0"
    finally:
        runner.stop(handle)

    assert (worktree / "out.txt").read_text(encoding="utf-8").strip() == "from-pod"
