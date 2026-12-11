"""The worker: takes ``run`` jobs from the queue and runs them, one at a time.

A job is the request "run this pipeline": its payload names the pipeline, the run and the harness.
The worker creates the run (or finds it, when a job is delivered twice) and hands it to the engine,
as ``asac apply`` does. Delivery is at-least-once, so everything here is safe to repeat.

What counts as finished, and what is retried:

* the run is **done, waiting at a gate, or blocked** (exit 0, 2, 3): the engine gave a stable answer
  and a person acts next, so the job is complete. Running it again would change nothing.
* the engine **failed** (exit 1, or an error before it ran): the job goes back to the queue with the
  reason, up to ``MAX_ATTEMPTS`` times, then ends ``failed`` with that reason.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from asac import clock
from asac.engine.apply import Exit, Outcome
from asac.engine.concurrency import ConcurrencyController
from asac.engine.request import RequestError, RunRequestData
from asac.ports.forge import Forge
from asac.ports.jobs import Job, JobQueue
from asac.ports.projects import Project, ProjectRegistry
from asac.ports.runner import Runner

KIND = "run"
MAX_ATTEMPTS = 5
LEASE = timedelta(minutes=30)  # a worker that dies leaves its job; after this it is taken again
RETRY_AFTER = timedelta(seconds=30)


class BadJob(Exception):
    """A job whose payload cannot be run: retrying it cannot help."""


@dataclass(frozen=True)
class RunRequest:
    pipeline: str
    run_id: str
    harness: str | None = None
    request: RunRequestData | None = None
    repo: str | None = None
    branch: str | None = None
    project_id: str | None = None
    tenant_id: str | None = None

    def payload(self) -> str:
        data: dict[str, Any] = {"pipeline": self.pipeline, "run_id": self.run_id}
        if self.harness:
            data["harness"] = self.harness
        if self.request is not None:
            data["request"] = self.request.to_dict()
        if self.repo:
            data["repo"] = self.repo
        if self.branch:
            data["branch"] = self.branch
        if self.project_id:
            data["project_id"] = self.project_id
        if self.tenant_id:
            data["tenant_id"] = self.tenant_id
        return json.dumps(data)

    @staticmethod
    def parse(job: Job) -> RunRequest:
        try:
            data = json.loads(job.payload)
            raw_req = data.get("request")
            parsed_req = RunRequestData.from_dict(raw_req) if isinstance(raw_req, dict) else None
            return RunRequest(
                pipeline=str(data["pipeline"]),
                run_id=str(data["run_id"]),
                harness=data.get("harness"),
                request=parsed_req,
                repo=data.get("repo"),
                branch=data.get("branch"),
                project_id=data.get("project_id"),
                tenant_id=data.get("tenant_id"),
            )
        except (ValueError, KeyError, TypeError, RequestError) as exc:
            raise BadJob(f"job {job.job_id} has no usable payload ({exc})") from None


def prepare_checkout(
    forge: Forge, checkout_dir: Path, branch: str | None = None
) -> tuple[Path, str]:
    """Obtain the repository from ``forge`` outside any agent sandbox.

    Returns ``(checkout_dir, base_sha)``. The agent never sees the forge credentials or this
    directory: the engine creates an isolated worktree from it and mounts only that worktree.
    """
    sha = forge.checkout(checkout_dir, branch)
    return checkout_dir, sha


def resolve_project(registry: ProjectRegistry, project_id: str | None) -> Project | None:
    """Resolve an active project from ``registry`` for a queued job."""
    directory = registry.load(include_archived=False)
    if project_id:
        for p in directory.projects:
            if p.id == project_id:
                return p
        raise ValueError(f"unknown or archived project '{project_id}' in registry")
    if len(directory.projects) == 1:
        return directory.projects[0]
    return None


def execute_run_request(
    req: RunRequest,
    *,
    registry: ProjectRegistry | None = None,
    fallback_manifest: Path | None = None,
    runner: Runner | None = None,
    forge_override: Forge | None = None,
    products: Any | None = None,
) -> Outcome:
    """Execute one ``RunRequest``, resolving its project dynamically when a registry is provided.

    Supports both single-project workers (``fallback_manifest``) and multi-project worker pools
    sharing a ``ProjectRegistry`` (SQLite or PostgreSQL) without restarting containers.
    """
    from asac.adapters import state_dir
    from asac.adapters.forge_factory import forge_from_vars
    from asac.adapters.vars_file import FileVarsStore
    from asac.engine.apply import create_run, execute
    from asac.engine.run_state import RunState
    from asac.engine.runtime import make_context, project_root, store_for
    from asac.loader.load import load_manifest

    proj_key = req.project_id
    resolved: Project | None = None
    if registry is not None:
        resolved = resolve_project(registry, proj_key)
        if resolved is not None and not proj_key:
            proj_key = resolved.id

    manifest_path = resolved.manifest if resolved is not None else fallback_manifest
    if manifest_path is None:
        raise ValueError(
            "worker has no manifest to run: pass --file or register projects in ProjectRegistry"
        )

    run_root = project_root(manifest_path)
    forge: Forge | None = forge_override
    repo_target = req.repo or (
        resolved.repo if resolved is not None and not manifest_path.is_file() else None
    )
    if repo_target:
        sdir = state_dir(run_root, proj_key)
        if forge is None:
            vars_path = run_root / "asac.vars.yaml"
            forge = forge_from_vars(FileVarsStore(vars_path), sdir / "forge-cache")
        if forge is None:
            raise ValueError(f"job requests repo '{repo_target}' but no forge is configured")
        checkout_dir = sdir / "checkouts" / (proj_key or "default")
        run_root, _ = prepare_checkout(forge, checkout_dir, req.branch)
        manifest_path = run_root / "asac.yaml"

    run_manifest = load_manifest(manifest_path)
    if req.pipeline not in run_manifest.pipelines:
        raise ValueError(f"unknown pipeline '{req.pipeline}'")

    run_store = store_for(manifest_path, proj_key)
    ctx = make_context(
        run_manifest,
        req.pipeline,
        run_store,
        run_root,
        req.harness,
        runner=runner,
        project=proj_key,
        forge=forge,
    )
    try:
        create_run(ctx, req.run_id, request=req.request)
        if (
            req.request is not None
            and req.request.source in ("jira", "github", "gitlab")
            and req.request.key
            and RunState(run_store.audit(req.run_id)).trigger is None
        ):
            run_store.append_audit(
                req.run_id,
                "worker",
                "run.triggered",
                clock.now_iso(),
                detail=f"{req.request.source}:{req.request.key}:issue_opened",
            )
        outcome = execute(ctx, req.run_id)
        if outcome.code == Exit.COMPLETED and proj_key:
            _reconcile_product_initiatives(products, proj_key, req.run_id)
        return outcome
    finally:
        close_s = getattr(run_store, "close", None)
        if callable(close_s):
            close_s()


def _reconcile_product_initiatives(products: Any | None, project_id: str, run_id: str) -> None:
    """Best-effort L5 reconciliation: unlock ``merge_after`` locks when a child run finishes."""
    import contextlib

    store = products
    opened_locally = False
    if store is None:
        import os

        if not (os.environ.get("ASAC_STATE_URL") or os.environ.get("ASAC_STATE_DIR")):
            return
        with contextlib.suppress(Exception):
            from asac.adapters import open_products

            base = Path(os.environ.get("ASAC_STATE_DIR", ".asac-state")) / "portal"
            if os.environ.get("ASAC_STATE_URL") or (base / "portal-admin.db").is_file():
                store = open_products(base)
                opened_locally = True
    if store is None:
        return
    try:
        for prod in store.list_products():
            if not any(r.project_id == project_id for r in prod.repos):
                continue
            for init in store.list_initiatives(prod.id):
                if init.status == "completed":
                    continue
                for child in init.children:
                    if child.project_id == project_id and child.status != "merged":
                        with contextlib.suppress(Exception):
                            store.record_child_merge(
                                init.initiative_id, project_id, merged_sha=run_id
                            )
                            store.reconcile(init.initiative_id)
    except Exception:
        pass
    finally:
        if opened_locally:
            close_p = getattr(store, "close", None)
            if callable(close_p):
                with contextlib.suppress(Exception):
                    close_p()


def enqueue_run(queue: JobQueue, request: RunRequest) -> int:
    return queue.enqueue(KIND, request.payload(), clock.now_iso())


@dataclass(frozen=True)
class Done:
    """What the worker did with one job, for the line it prints."""

    job_id: int
    run_id: str
    result: str
    finished: bool


# What the worker needs from the engine, passed in so this module knows nothing of the CLI.
Execute = Callable[[RunRequest], Outcome]


def work_once(
    queue: JobQueue,
    execute: Execute,
    *,
    controller: ConcurrencyController | None = None,
) -> Done | None:
    """Take the next due ``run`` job and run it. None when no job is due.

    When ``controller`` is provided, enforces L5 bis cascading concurrency ceilings and
    re-queues deferred jobs cleanly instead of saturating the runner.
    """
    now = clock.now()
    job = queue.claim(clock.fmt(now), clock.fmt(now + LEASE), kind=KIND)
    if job is None:
        return None
    try:
        request = RunRequest.parse(job)
    except BadJob as exc:
        queue.fail(job.job_id, str(exc), None)
        return Done(job.job_id, "", f"failed: {exc}", True)

    admitted = False
    if controller is not None:
        key = request.request.key if request.request is not None and request.request.key else None
        decision = controller.admit(
            run_id=request.run_id,
            tenant_id=request.tenant_id or "default",
            project_id=request.project_id or "default",
            pipeline=request.pipeline,
            key=key,
        )
        if decision.action == "reuse":
            queue.complete(job.job_id)
            return Done(
                job.job_id, decision.existing_run_id or request.run_id, decision.reason, True
            )
        if decision.action == "reject":
            queue.fail(job.job_id, decision.reason, None)
            return Done(job.job_id, request.run_id, f"rejected: {decision.reason}", True)
        if decision.action == "queue":
            retry_at = clock.fmt(clock.now() + RETRY_AFTER)
            queue.fail(job.job_id, f"queued: {decision.reason}", retry_at, max_attempts=9999)
            return Done(job.job_id, request.run_id, f"queued: {decision.reason}", False)
        admitted = True

    try:
        outcome = execute(request)
    except Exception as exc:  # the engine or its set-up broke: retry, keep the reason
        if controller is not None and admitted:
            controller.release(request.run_id)
        return _retry(queue, job, "", str(exc) or type(exc).__name__)
    if controller is not None and admitted:
        if outcome.code == Exit.WAITING:
            # Waiting at a human gate frees execution slots immediately (MOTEUR § 1.4).
            controller.set_status(request.run_id, "gate_waiting")
        else:
            controller.release(request.run_id)
    if outcome.code == Exit.ERROR:
        return _retry(queue, job, request.run_id, outcome.message)
    queue.complete(job.job_id)
    return Done(job.job_id, request.run_id, outcome.message, True)


def _retry(queue: JobQueue, job: Job, run_id: str, reason: str) -> Done:
    retry_at = clock.fmt(clock.now() + RETRY_AFTER)
    queue.fail(job.job_id, reason, retry_at, max_attempts=MAX_ATTEMPTS)
    return Done(job.job_id, run_id, f"failed: {reason}", False)
