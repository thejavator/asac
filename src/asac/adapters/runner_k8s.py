"""Kubernetes runner: one hardened pod per delegate step, driven through ``kubectl``.

Security posture:
- No service account token (``automountServiceAccountToken: false``)
- Read-only root filesystem with bounded ``emptyDir`` scratch mounts at ``/work`` and ``/tmp``
- Non-root execution with ``RuntimeDefault`` seccomp profile and ``capabilities.drop: [ALL]``
- ``activeDeadlineSeconds`` so orphaned step pods are reaped automatically
- Secret values are never embedded in manifests (only ``secretKeyRef`` references)
- Optional tar-stream worktree sync (``worktree_for``) copies repository files into ``/work``
  before execution and safely extracts modified files back out (blocking path traversal and
  preserving host ``.git`` metadata).
"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import tarfile
from collections.abc import Callable
from pathlib import Path

from asac.adapters.runner_local import container_name
from asac.ports.runner import ExecResult


def _pack_worktree(root: Path) -> bytes:
    """Pack a worktree directory into an in-memory tar archive, skipping ``.git``."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for item in sorted(root.rglob("*")):
            rel = item.relative_to(root)
            if ".git" in rel.parts or item.is_symlink():
                continue
            tf.add(item, arcname=rel.as_posix(), recursive=False)
    return buf.getvalue()


def _unpack_worktree(data: bytes, target: Path) -> None:
    """Safely extract tar bytes from a pod's ``/work`` back into ``target`` (skipping ``.git``)."""
    base = target.resolve()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
        for member in tf.getmembers():
            name = member.name.lstrip("./")
            if not name or name == ".":
                continue
            rel = Path(name)
            if rel.is_absolute() or ".." in rel.parts or ".git" in rel.parts:
                continue
            if member.issym() or member.islnk() or member.isdev():
                continue
            dest = (base / rel).resolve()
            if not dest.is_relative_to(base):
                continue
            if member.isdir():
                dest.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                dest.parent.mkdir(parents=True, exist_ok=True)
                extracted = tf.extractfile(member)
                if extracted is not None:
                    dest.write_bytes(extracted.read())


class KubernetesRunner:
    def __init__(
        self,
        image: str,
        namespace: str = "asac",
        kubectl: str | None = None,
        context: str | None = None,
        pvc: str | None = None,
        secret: str | None = None,
        env: dict[str, str] | None = None,
        cpus: str = "1",
        memory: str = "512Mi",
        work_size_limit: str = "512Mi",
        tmp_size_limit: str = "256Mi",
        run_as_user: int | None = 10001,
        active_deadline_seconds: int = 3600,
        worktree_for: Callable[[str], Path | None] | None = None,
        image_pull_policy: str = "IfNotPresent",
        proxy_url: str | None = None,
    ) -> None:
        self.image, self.namespace, self.pvc, self.secret = image, namespace, pvc, secret
        self.context, self.cpus, self.memory = context, cpus, memory
        self.work_size_limit = work_size_limit
        self.tmp_size_limit = tmp_size_limit
        self.run_as_user = run_as_user
        self.active_deadline_seconds = active_deadline_seconds
        self.worktree_for = worktree_for
        self.image_pull_policy = image_pull_policy
        self.proxy_url = proxy_url
        self.env = dict(env or {})
        self.kubectl = kubectl if kubectl is not None else shutil.which("kubectl")
        self._handle_worktree: dict[str, Path] = {}

    def _base(self) -> list[str]:
        cmd = [self.kubectl or "kubectl", "--namespace", self.namespace]
        return [*cmd, "--context", self.context] if self.context else cmd

    def manifest(self, run_id: str, step_id: str) -> dict[str, object]:
        """The pod spec. Env values are never written here: only the names, read from a Secret."""
        name = container_name(run_id, step_id).lower().replace("_", "-").replace(".", "-")
        container_sc: dict[str, object] = {
            "readOnlyRootFilesystem": True,
            "allowPrivilegeEscalation": False,
            "runAsNonRoot": True,
            "capabilities": {"drop": ["ALL"]},
        }
        pod_sc: dict[str, object] = {
            "runAsNonRoot": True,
            "seccompProfile": {"type": "RuntimeDefault"},
        }
        if self.run_as_user is not None:
            container_sc["runAsUser"] = self.run_as_user
            pod_sc["fsGroup"] = self.run_as_user

        env_entries: list[dict[str, object]] = [
            {"name": "ASAC_RUN_ID", "value": run_id},
            {"name": "ASAC_STEP", "value": step_id},
            {"name": "HOME", "value": "/tmp"},
            {"name": "TMPDIR", "value": "/tmp"},
        ]
        if self.proxy_url:
            env_entries.append({"name": "ASAC_LLM_PROXY_URL", "value": self.proxy_url})
            env_entries.append({"name": "ANTHROPIC_BASE_URL", "value": self.proxy_url})
        if self.secret:  # each listed name is read from the Secret; values never pass here
            env_entries.extend(
                {
                    "name": n,
                    "valueFrom": {"secretKeyRef": {"name": self.secret, "key": n}},
                }
                for n in sorted(self.env)
            )

        volume_mounts: list[dict[str, object]] = [
            {"name": "work", "mountPath": "/work"},
        ]
        volumes: list[dict[str, object]] = [
            {"name": "work", "emptyDir": {"sizeLimit": self.work_size_limit}},
        ]
        if self.pvc:
            volumes.append(
                {
                    "name": "project",
                    "persistentVolumeClaim": {"claimName": self.pvc, "readOnly": True},
                }
            )
            volume_mounts.append({"name": "project", "mountPath": "/project", "readOnly": True})
        volumes.append({"name": "tmp", "emptyDir": {"sizeLimit": self.tmp_size_limit}})
        volume_mounts.append({"name": "tmp", "mountPath": "/tmp"})

        container: dict[str, object] = {
            "name": "step",
            "image": self.image,
            "imagePullPolicy": self.image_pull_policy,
            "command": ["sleep", str(self.active_deadline_seconds)],
            "workingDir": "/work",
            "resources": {
                "limits": {"cpu": self.cpus, "memory": self.memory},
                "requests": {"cpu": "100m", "memory": "128Mi"},
            },
            "securityContext": container_sc,
            "env": env_entries,
            "volumeMounts": volume_mounts,
        }
        return {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {"name": name, "labels": {"app": "asac-step", "asac-run": name[:50]}},
            "spec": {
                "restartPolicy": "Never",
                "activeDeadlineSeconds": self.active_deadline_seconds,
                "automountServiceAccountToken": False,
                "securityContext": pod_sc,
                "containers": [container],
                "volumes": volumes,
            },
        }

    def available(self) -> bool:
        if not self.kubectl:
            return False
        try:
            proc = subprocess.run(
                [*self._base(), "auth", "can-i", "create", "pods"],
                capture_output=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return proc.returncode == 0

    def _sync_in(self, handle: str, worktree: Path) -> None:
        payload = _pack_worktree(worktree)
        proc = subprocess.run(
            [*self._base(), "exec", "-i", handle, "--", "tar", "-xf", "-", "-C", "/work"],
            input=payload,
            capture_output=True,
            timeout=120,
            check=False,
        )
        if proc.returncode != 0:
            raw = proc.stderr
            err = raw.decode(errors="replace").strip() if isinstance(raw, bytes) else str(raw)
            raise RuntimeError(f"worktree sync-in failed: {err}")

    def _sync_out(self, handle: str, worktree: Path) -> None:
        proc = subprocess.run(
            [*self._base(), "exec", handle, "--", "tar", "-cf", "-", "-C", "/work", "."],
            capture_output=True,
            timeout=120,
            check=False,
        )
        if proc.returncode == 0 and isinstance(proc.stdout, bytes) and proc.stdout:
            _unpack_worktree(proc.stdout, worktree)

    def start(self, run_id: str, step_id: str) -> str:
        spec = self.manifest(run_id, step_id)
        name = str(spec["metadata"]["name"])  # type: ignore[index]
        payload = json.dumps(spec)
        made = subprocess.run(
            [*self._base(), "apply", "-f", "-"],
            input=payload,
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
        )
        # Pod specs are immutable in Kubernetes: if a leftover pod from a prior retry blocks apply,
        # delete it and recreate once cleanly.
        if made.returncode != 0 and any(
            tok in (made.stderr or "").lower()
            for tok in ("immutable", "forbidden", "alreadyexists")
        ):
            subprocess.run(
                [*self._base(), "delete", "pod", name, "--ignore-not-found=true", "--wait=true"],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            made = subprocess.run(
                [*self._base(), "apply", "-f", "-"],
                input=payload,
                text=True,
                capture_output=True,
                timeout=60,
                check=False,
            )
        if made.returncode != 0:
            raise RuntimeError(f"kubectl apply failed: {made.stderr.strip()}")
        ready = subprocess.run(
            [*self._base(), "wait", "--for=condition=Ready", f"pod/{name}", "--timeout=120s"],
            capture_output=True,
            text=True,
            timeout=150,
            check=False,
        )
        if ready.returncode != 0:
            self.stop(name)
            raise RuntimeError(f"pod not ready: {ready.stderr.strip()}")
        wt = self.worktree_for(run_id) if self.worktree_for is not None else None
        if wt is not None and wt.is_dir():
            try:
                self._sync_in(name, wt)
                self._handle_worktree[name] = wt
            except Exception:
                self.stop(name)
                raise
        return name

    def exec(self, handle: str, argv: list[str], timeout: int) -> ExecResult:
        cmd = [*self._base(), "exec", handle, "--", *argv]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            return ExecResult(124, "", f"timed out after {timeout}s")
        wt = self._handle_worktree.get(handle)
        if wt is not None and wt.is_dir():
            self._sync_out(handle, wt)
        return ExecResult(proc.returncode, self._redact(proc.stdout), self._redact(proc.stderr))

    def _redact(self, text: str) -> str:
        for value in self.env.values():
            if len(value) >= 4:
                text = text.replace(value, "[redacted]")
        return text

    def stop(self, handle: str) -> None:
        self._handle_worktree.pop(handle, None)
        subprocess.run(
            [*self._base(), "delete", f"pod/{handle}", "--wait=false", "--ignore-not-found"],
            capture_output=True,
            timeout=60,
            check=False,
        )
