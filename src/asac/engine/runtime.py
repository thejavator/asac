"""Glue between the CLI and the engine: builds a context from a manifest path."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

from asac.adapters import AdapterContext, harness_factory, open_state, state_dir
from asac.adapters.artifacts_fs import FsArtifactStore
from asac.adapters.forge_factory import forge_from_vars
from asac.adapters.links_factory import tracker_from_vars
from asac.adapters.notify import from_project
from asac.adapters.opa_policy import OpaPolicyEngine
from asac.adapters.runner_local import runner_from_vars
from asac.adapters.vars_file import FileVarsStore
from asac.engine.apply import Context
from asac.engine.locked import LockedStore
from asac.engine.routing import parse_routing_table
from asac.engine.run_state import RunState
from asac.engine.workspace import create_workspace
from asac.governance.floor import OrgFloor, ProjectGateProfile, RunContext
from asac.loader.load import load_manifest, load_vars
from asac.model import Manifest
from asac.ports.forge import Forge, ForgeError
from asac.ports.harness import Harness
from asac.ports.runner import Runner
from asac.ports.state import StateError, StateStore
from asac.ports.tracker import Tracker, TrackerError


def project_root(manifest_path: Path) -> Path:
    return manifest_path.resolve().parent


def load(manifest_path: Path) -> Manifest:
    return load_manifest(manifest_path)


def _vars(root: Path) -> dict[str, Any]:
    path = root / "asac.vars.yaml"
    return load_vars(path).values if path.is_file() else {}


def resolve_harness_name(value: str, values: dict[str, Any]) -> str:
    """``var.x`` is looked up in layer 2; anything else is the harness id itself."""
    if value.startswith("var."):
        key = value[4:]
        if key not in values:
            raise StateError(f"harness variable '{value}' is not set in asac.vars.yaml")
        return str(values[key])
    return value


def _as_bool(raw: Any, default: bool = False) -> bool:
    """Parse YAML booleans AND string values written by the Portal Variables store."""
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
        return default
    return bool(raw)


def _flag(env: str | None, default: bool) -> bool:
    """The environment variable, when set, overrides the vars file (1/true/yes or 0/false/no)."""
    if env is None or env == "":
        return default
    return _as_bool(env, default)


def _retries(values: dict[str, Any]) -> int:
    """``retries`` (vars file) or ``ASAC_RETRIES``: extra attempts per failed step, capped at 5."""
    raw = os.environ.get("ASAC_RETRIES", values.get("retries", 0))
    try:
        return max(0, min(5, int(raw)))
    except (TypeError, ValueError):
        return 0


def _parallel(values: dict[str, Any]) -> int:
    """``parallel`` (vars file) or ``ASAC_PARALLEL``: steps run together per wave, 1 to 8."""
    raw = os.environ.get("ASAC_PARALLEL", values.get("parallel", 1))
    try:
        return max(1, min(8, int(raw)))
    except (TypeError, ValueError):
        return 1


def make_context(
    manifest: Manifest,
    pipeline: str,
    store: StateStore,
    root: Path,
    harness_name: str | None = None,
    runner: Runner | None = None,
    project: str | None = None,
    *,
    forge: Forge | None = None,
    tracker: Tracker | None = None,
    deliver: bool | None = None,
    org_floor: OrgFloor | None = None,
    project_profile: ProjectGateProfile | None = None,
    run_context: RunContext | None = None,
) -> Context:
    values = _vars(root)
    parallel = _parallel(values)
    # Wrap once before capturing store in closures (harness_for, workdir_for, runner) so worker
    # threads in a parallel wave never touch the raw connection outside the lock.
    shared_store: StateStore = (
        LockedStore(store) if (parallel > 1 and not isinstance(store, LockedStore)) else store
    )
    sdir = state_dir(root, project)
    isolated = _isolation(harness_name, values)
    deliver_on = (
        deliver
        if deliver is not None
        else _flag(os.environ.get("ASAC_DELIVER"), _as_bool(values.get("deliver"), False))
    )
    vars_store = FileVarsStore(root / "asac.vars.yaml")
    resolved_forge = forge
    delivery_error: str | None = None
    if resolved_forge is None and deliver_on:
        try:
            resolved_forge = forge_from_vars(vars_store, sdir / "forge-cache")
            if resolved_forge is None:
                delivery_error = (
                    "deliver is enabled but forge_kind / forge_repo are not set in asac.vars.yaml"
                )
        except ForgeError as exc:
            resolved_forge = None
            delivery_error = str(exc)
    resolved_tracker = tracker
    if resolved_tracker is None and (deliver_on or values.get("tracker_kind")):
        try:
            resolved_tracker = tracker_from_vars(vars_store)
        except TrackerError:
            resolved_tracker = None
    merge_role = str(
        os.environ.get("ASAC_MERGE_ROLE") or values.get("merge_role") or "developer"
    ).strip()

    def workspace(run_id: str) -> tuple[Path, str, str] | None:
        # The worktree is created with the run; its path and base sha go to the audit.
        if not isolated:
            return None
        ws = create_workspace(root, sdir, run_id)
        return ws.path, ws.branch, ws.base

    adapter_ctx = AdapterContext(
        root=root,
        manifest=manifest,
        state_dir=sdir,
        autorun=_flag(os.environ.get("ASAC_AUTORUN"), _as_bool(values.get("autorun"), False)),
        autorun_timeout=int(
            os.environ.get("ASAC_AUTORUN_TIMEOUT", values.get("autorun_timeout", 900))
        ),
        sandbox=_flag(os.environ.get("ASAC_SANDBOX"), _as_bool(values.get("sandbox"), False)),
        sandbox_domains=_domains(os.environ.get("ASAC_SANDBOX_DOMAINS"), values),
    )
    # One harness per (run, harness): mounted skills accumulate within a run, and a
    # context shared by several runs (daemon, portal) never writes into another run's tree.
    cache: dict[tuple[str, str], Harness] = {}

    def harness_for(agent: str, run_id: str = "") -> Harness:
        name = harness_name or resolve_harness_name(manifest.agents[agent].harness, values)
        key = (run_id, name)
        if key not in cache:
            work = recorded_workspace(shared_store, run_id) if isolated and run_id else None
            cache[key] = harness_factory(name, replace(adapter_ctx, work=work))
        return cache[key]

    return Context(
        manifest=manifest,
        pipeline_name=pipeline,
        store=shared_store,
        harness_for=harness_for,
        root=root,
        policy_engine=OpaPolicyEngine(root),
        runner=runner
        if runner is not None
        else runner_from_vars(root, values, lambda rid: recorded_workspace(shared_store, rid)),
        notifier=from_project(values, dict(os.environ)),
        artifacts=FsArtifactStore(sdir / "artifacts"),
        retries=_retries(values),
        parallel=parallel,
        workspace=workspace if isolated else None,
        workdir_for=(lambda rid: recorded_workspace(shared_store, rid)) if isolated else None,
        state_dir=sdir,
        autorun=adapter_ctx.autorun,
        forge=resolved_forge,
        tracker=resolved_tracker,
        deliver=deliver_on,
        delivery_error=delivery_error,
        merge_role=merge_role,
        org_floor=org_floor,
        project_profile=project_profile,
        run_context=run_context,
        routing_rules=tuple(parse_routing_table(values)),
        critic_distinct=_critic_distinct(values),
        proxy_url=os.environ.get("ASAC_LLM_PROXY_URL")
        or (str(values["llm_proxy_url"]).strip() if values.get("llm_proxy_url") else None),
    )


def _critic_distinct(values: dict[str, Any]) -> Literal["provider", "model"] | None:
    raw = str(values.get("critic_distinct") or "").strip().lower()
    if raw == "provider":
        return "provider"
    if raw == "model":
        return "model"
    return None


def recorded_workspace(store: StateStore, run_id: str) -> Path | None:
    """The worktree of a run, as its audit records it; an error if that folder is gone."""
    path = RunState(store.audit(run_id)).workspace
    if path is not None and not path.is_dir():
        raise StateError(f"the worktree of run '{run_id}' is missing ({path})")
    return path


def _domains(env: str | None, values: dict[str, Any]) -> tuple[str, ...]:
    """Domains the sandboxed tool may reach: the model gateway, plus what the team lists."""
    if env:
        raw = env
    else:
        val = values.get("sandbox_domains")
        if isinstance(val, str):
            raw = val
        elif isinstance(val, (list, tuple)):
            raw = ",".join(str(d) for d in val)
        else:
            raw = ""
    return tuple(d.strip() for d in raw.split(",") if d.strip())


def _isolation(harness_name: str | None, values: dict[str, Any]) -> bool:
    """Isolation is on for the real tools. ``ASAC_ISOLATE=0|1`` or ``isolate:`` overrides."""
    env = os.environ.get("ASAC_ISOLATE")
    if env is not None and env != "":
        return _as_bool(env, True)
    if "isolate" in values:
        return _as_bool(values["isolate"], harness_name != "fake")
    return harness_name != "fake"


def store_for(manifest_path: Path, project: str | None = None) -> StateStore:
    return open_state(project_root(manifest_path), project)


@contextmanager
def open_store(manifest_path: Path, project: str | None = None) -> Iterator[StateStore]:
    """A store that is closed when the request or command is done (no leaked connections)."""
    store = store_for(manifest_path, project)
    try:
        yield store
    finally:
        close = getattr(store, "close", None)
        if callable(close):
            close()


__all__ = [
    "load",
    "make_context",
    "open_store",
    "project_root",
    "resolve_harness_name",
    "store_for",
]
