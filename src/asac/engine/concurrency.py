"""Multi-run concurrency control, slot accounting, fairness, and footprint overlap (L5 bis).

Implements ``MOTEUR_WORKFLOW.md`` § 1.4 and decisions D9 / D14 / D16 / C10:
- Cascading ceilings (organisation/tenant → project → pipeline → per-key), strictest wins (G11).
- Counts execution **slots** rather than total runs: a run in ``gate_waiting`` / ``awaiting_gate``
  holds 0 slots so waiting for a human never starves other runs.
- Reserves aggregated project budget at admission time (G5).
- Round-robin fairness across projects within a tenant.
- Run footprint (declared ``touches`` superseded by Git diff observed paths) and overlap
  detection with project conflict policy ``warn`` | ``gate`` | ``serialize``.
- Collision-free run IDs scoped by tenant + provider + pipeline + key.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

OnFullPolicy = Literal["queue", "reject"]
FairnessPolicy = Literal["fifo", "round_robin"]
ConflictPolicy = Literal["warn", "gate", "serialize"]

_INACTIVE_STATUSES = frozenset(
    {
        "gate_waiting",
        "awaiting_gate",
        "waiting",
        "queued",
        "completed",
        "failed",
        "blocked",
        "killed",
    }
)
_CONFLICT_RANK: dict[ConflictPolicy, int] = {"warn": 1, "gate": 2, "serialize": 3}
_SAFE_PART = re.compile(r"[^a-zA-Z0-9._-]+")


def _slug(value: str, fallback: str = "default") -> str:
    cleaned = _SAFE_PART.sub("-", value.strip()).strip("-")
    return cleaned[:40] if cleaned else fallback


def make_run_id(
    pipeline: str,
    provider: str,
    key: str,
    *,
    tenant_id: str = "default",
) -> str:
    """Build a collision-free run ID scoped by tenant, provider, pipeline, and ticket key."""
    return (
        f"run_{_slug(tenant_id)}_{_slug(provider)}_{_slug(pipeline, 'pipe')}_{_slug(key, 'item')}"
    )


class ConcurrencyPolicy(BaseModel):
    """Concurrency ceilings and conflict policy (D14: local=2, platform=4, perKey=1, gate)."""

    model_config = ConfigDict(extra="forbid")

    org_max_slots: int | None = None
    project_max_slots: int = 4
    per_pipeline: dict[str, int] = Field(default_factory=dict)
    per_key: int = 1
    on_full: OnFullPolicy = "queue"
    fairness: FairnessPolicy = "round_robin"
    conflict_policy: ConflictPolicy = "gate"
    project_budget_usd: float | None = None


def effective_concurrency(
    org_floor: ConcurrencyPolicy | None,
    project_policy: ConcurrencyPolicy | None,
) -> ConcurrencyPolicy:
    """Merge organisation floor and project policy: strictest ceiling always wins (G11)."""
    org = org_floor or ConcurrencyPolicy()
    proj = project_policy or ConcurrencyPolicy()

    def _min_opt(a: int | None, b: int | None) -> int | None:
        if a is None:
            return b
        if b is None:
            return a
        return min(a, b)

    def _min_float(a: float | None, b: float | None) -> float | None:
        if a is None:
            return b
        if b is None:
            return a
        return min(a, b)

    pipelines = set(org.per_pipeline) | set(proj.per_pipeline)
    merged_pipes: dict[str, int] = {}
    for p in pipelines:
        vals = [d[p] for d in (org.per_pipeline, proj.per_pipeline) if p in d]
        merged_pipes[p] = min(vals)

    conflict: ConflictPolicy = (
        org.conflict_policy
        if _CONFLICT_RANK[org.conflict_policy] >= _CONFLICT_RANK[proj.conflict_policy]
        else proj.conflict_policy
    )
    on_full: OnFullPolicy = "reject" if "reject" in (org.on_full, proj.on_full) else "queue"

    return ConcurrencyPolicy(
        org_max_slots=_min_opt(org.org_max_slots, proj.org_max_slots),
        project_max_slots=min(org.project_max_slots, proj.project_max_slots),
        per_pipeline=merged_pipes,
        per_key=min(org.per_key, proj.per_key),
        on_full=on_full,
        fairness=org.fairness if org.fairness == "round_robin" else proj.fairness,
        conflict_policy=conflict,
        project_budget_usd=_min_float(org.project_budget_usd, proj.project_budget_usd),
    )


@dataclass
class ActiveRunSlot:
    run_id: str
    tenant_id: str
    project_id: str
    pipeline: str
    key: str | None = None
    status: str = "running"
    parallel: int = 1
    reserved_budget_usd: float = 0.0

    @property
    def slots_held(self) -> int:
        if self.status in _INACTIVE_STATUSES:
            return 0
        return max(1, self.parallel)


@dataclass(frozen=True)
class AdmissionDecision:
    action: Literal["admit", "queue", "reject", "reuse"]
    reason: str = ""
    existing_run_id: str | None = None
    queue_position: int | None = None


class ConcurrencyController:
    """Thread-safe admission, execution-slot accounting, budget reservation, and fairness."""

    def __init__(self, policy: ConcurrencyPolicy | None = None) -> None:
        self.policy = policy or ConcurrencyPolicy()
        self._lock = threading.RLock()
        self._active: dict[str, ActiveRunSlot] = {}
        self._spent_by_project: dict[str, float] = {}
        self._queued: deque[tuple[str, str]] = deque()  # (project_id, run_id)
        self._rr_cursor: int = 0

    def active_slots(
        self,
        *,
        tenant_id: str | None = None,
        project_id: str | None = None,
        pipeline: str | None = None,
    ) -> int:
        with self._lock:
            total = 0
            for slot in self._active.values():
                if tenant_id is not None and slot.tenant_id != tenant_id:
                    continue
                if project_id is not None and slot.project_id != project_id:
                    continue
                if pipeline is not None and slot.pipeline != pipeline:
                    continue
                total += slot.slots_held
            return total

    def project_committed_budget(self, project_id: str) -> float:
        with self._lock:
            reserved = sum(
                s.reserved_budget_usd
                for s in self._active.values()
                if s.project_id == project_id and s.status not in ("completed", "failed", "killed")
            )
            return self._spent_by_project.get(project_id, 0.0) + reserved

    def admit(
        self,
        *,
        run_id: str,
        tenant_id: str,
        project_id: str,
        pipeline: str,
        key: str | None = None,
        parallel: int = 1,
        estimated_budget_usd: float = 0.0,
    ) -> AdmissionDecision:
        """Check ceilings and reserve execution slots + budget atomically."""
        with self._lock:
            requested_slots = max(1, parallel)

            # 1. perKey deduplication: never launch a second active run for the same ticket key.
            if key is not None and self.policy.per_key >= 1:
                matching = [
                    s
                    for s in self._active.values()
                    if s.tenant_id == tenant_id
                    and s.project_id == project_id
                    and s.key == key
                    and s.run_id != run_id
                    and s.status not in ("completed", "failed", "blocked", "killed")
                ]
                if len(matching) >= self.policy.per_key:
                    return AdmissionDecision(
                        action="reuse",
                        reason=(
                            f"active run already exists for key '{key}' "
                            f"(perKey={self.policy.per_key})"
                        ),
                        existing_run_id=matching[0].run_id,
                    )

            # 2. Aggregated project budget ceiling (G5).
            if self.policy.project_budget_usd is not None and estimated_budget_usd > 0:
                committed = self.project_committed_budget(project_id)
                if committed + estimated_budget_usd > self.policy.project_budget_usd + 1e-9:
                    return self._defer(
                        project_id,
                        run_id,
                        f"project budget ceiling exceeded ({committed + estimated_budget_usd:.2f} "
                        f"> {self.policy.project_budget_usd:.2f} USD)",
                    )

            # 3. Cascading execution-slot ceilings: org/tenant -> project -> pipeline.
            if self.policy.org_max_slots is not None:
                used_org = self.active_slots(tenant_id=tenant_id)
                if used_org + requested_slots > self.policy.org_max_slots:
                    return self._defer(
                        project_id,
                        run_id,
                        f"organisation slot ceiling reached "
                        f"({used_org}+{requested_slots} > {self.policy.org_max_slots})",
                    )

            used_proj = self.active_slots(project_id=project_id)
            if used_proj + requested_slots > self.policy.project_max_slots:
                return self._defer(
                    project_id,
                    run_id,
                    f"project '{project_id}' slot ceiling reached "
                    f"({used_proj}+{requested_slots} > {self.policy.project_max_slots})",
                )

            pipe_cap = self.policy.per_pipeline.get(pipeline)
            if pipe_cap is not None:
                used_pipe = self.active_slots(project_id=project_id, pipeline=pipeline)
                if used_pipe + requested_slots > pipe_cap:
                    return self._defer(
                        project_id,
                        run_id,
                        f"pipeline '{pipeline}' slot ceiling reached "
                        f"({used_pipe}+{requested_slots} > {pipe_cap})",
                    )

            self._active[run_id] = ActiveRunSlot(
                run_id=run_id,
                tenant_id=tenant_id,
                project_id=project_id,
                pipeline=pipeline,
                key=key,
                status="running",
                parallel=requested_slots,
                reserved_budget_usd=max(0.0, estimated_budget_usd),
            )
            self._remove_from_queue(run_id)
            return AdmissionDecision(action="admit", reason="admitted")

    def _defer(self, project_id: str, run_id: str, reason: str) -> AdmissionDecision:
        if self.policy.on_full == "reject":
            return AdmissionDecision(action="reject", reason=reason)
        if not any(rid == run_id for _, rid in self._queued):
            self._queued.append((project_id, run_id))
        pos = next((i + 1 for i, (_, rid) in enumerate(self._queued) if rid == run_id), 1)
        return AdmissionDecision(action="queue", reason=reason, queue_position=pos)

    def _remove_from_queue(self, run_id: str) -> None:
        self._queued = deque((p, r) for p, r in self._queued if r != run_id)

    def set_status(self, run_id: str, status: str, *, actual_cost_usd: float | None = None) -> None:
        """Update run status (e.g. ``gate_waiting`` frees execution slots immediately)."""
        with self._lock:
            slot = self._active.get(run_id)
            if slot is None:
                return
            slot.status = status
            if actual_cost_usd is not None and status in ("completed", "failed", "killed"):
                self._spent_by_project[slot.project_id] = self._spent_by_project.get(
                    slot.project_id, 0.0
                ) + max(0.0, actual_cost_usd)
                slot.reserved_budget_usd = 0.0

    def release(self, run_id: str, *, actual_cost_usd: float = 0.0) -> None:
        """Release a finished run's slots and convert reserved budget to actual spend."""
        with self._lock:
            slot = self._active.pop(run_id, None)
            if slot is not None and actual_cost_usd > 0:
                self._spent_by_project[slot.project_id] = (
                    self._spent_by_project.get(slot.project_id, 0.0) + actual_cost_usd
                )
            self._remove_from_queue(run_id)

    def pick_next_fair(self, queued_by_project: dict[str, list[str]]) -> tuple[str, str] | None:
        """Pick next ``(project_id, run_id)`` using configured fairness (FIFO or round-robin)."""
        with self._lock:
            projects = sorted(p for p, items in queued_by_project.items() if items)
            if not projects:
                return None
            if self.policy.fairness == "fifo":
                proj = projects[0]
                return proj, queued_by_project[proj][0]
            idx = self._rr_cursor % len(projects)
            self._rr_cursor = (idx + 1) % len(projects)
            proj = projects[idx]
            return proj, queued_by_project[proj][0]


# --- Run footprint & overlap detection (D16 / D9 / C10) ----------------------------------------


@dataclass(frozen=True)
class RunFootprint:
    """Paths touched by a run. Observed Git diff always takes precedence over declared paths."""

    run_id: str
    project_id: str
    declared_paths: tuple[str, ...] = ()
    observed_paths: tuple[str, ...] = ()

    @property
    def effective_paths(self) -> tuple[str, ...]:
        return self.observed_paths if self.observed_paths else self.declared_paths

    @property
    def assurance(self) -> Literal["observed", "declared"]:
        return "observed" if self.observed_paths else "declared"


@dataclass(frozen=True)
class OverlapMatch:
    other_run_id: str
    shared_paths: tuple[str, ...]


@dataclass(frozen=True)
class OverlapResult:
    policy: ConflictPolicy
    matches: tuple[OverlapMatch, ...] = ()
    action: Literal["none", "warn", "open_conflict_gate", "serialize"] = "none"
    blocked_by: tuple[str, ...] = field(default_factory=tuple)


def observe_git_footprint(repo: Path, base_ref: str, head_ref: str = "HEAD") -> tuple[str, ...]:
    """Observe changed file paths between ``base_ref`` and ``head_ref`` from Git."""
    env = dict(os.environ)
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        env.pop(k, None)
    proc = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "diff", "--name-only", f"{base_ref}..{head_ref}"],
        cwd=repo,
        capture_output=True,
        text=True,
        env=env,
    )
    if proc.returncode != 0:
        return ()
    return tuple(sorted({line.strip() for line in proc.stdout.splitlines() if line.strip()}))


def _paths_overlap(a: str, b: str) -> bool:
    na = a.rstrip("/")
    nb = b.rstrip("/")
    return na == nb or na.startswith(nb + "/") or nb.startswith(na + "/")


def detect_overlaps(
    active_footprints: list[RunFootprint],
    candidate: RunFootprint,
    *,
    policy: ConflictPolicy = "gate",
) -> OverlapResult:
    """Detect path overlaps between ``candidate`` and other active runs in the same project."""
    matches: list[OverlapMatch] = []
    cand_paths = candidate.effective_paths
    for other in active_footprints:
        if other.run_id == candidate.run_id or other.project_id != candidate.project_id:
            continue
        shared = sorted(
            {p for p in cand_paths for q in other.effective_paths if _paths_overlap(p, q)}
        )
        if shared:
            matches.append(OverlapMatch(other_run_id=other.run_id, shared_paths=tuple(shared)))
    if not matches:
        return OverlapResult(policy=policy, matches=(), action="none")
    action_map: dict[ConflictPolicy, Literal["warn", "open_conflict_gate", "serialize"]] = {
        "warn": "warn",
        "gate": "open_conflict_gate",
        "serialize": "serialize",
    }
    blocked_by = tuple(m.other_run_id for m in matches) if policy == "serialize" else ()
    return OverlapResult(
        policy=policy,
        matches=tuple(matches),
        action=action_map[policy],
        blocked_by=blocked_by,
    )
