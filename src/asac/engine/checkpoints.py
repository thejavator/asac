"""Run checkpoints, fork, and rewind with G1 gate invalidation (Étape 4 / L1).

Implements ``MOTEUR_WORKFLOW.md`` § 4 and ``portail-entreprise.md`` S22 / G1:
- Durable per-visit checkpoints (``step@n``) recording commit SHA, evidence snapshot,
  cumulative cost/tokens, and frozen provider routing.
- ``fork_run``: branches a new run from a checkpoint commit, carrying lineage
  (``resumed_from``) and **zero** approved gates from the source run (G1).
- ``rewind_run``: resets a run's branch to an earlier checkpoint commit and invalidates
  every gate whose approved commit SHA is no longer an ancestor of the new HEAD
  (``gate.invalidated``, G1), while preserving cumulative spend (G5).
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from asac.clock import now_iso
from asac.engine.rebase import is_ancestor
from asac.ports.state import StateStore


class CheckpointError(Exception):
    """Raised when a checkpoint cannot be found or git fork/rewind fails."""


class Checkpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    checkpoint_id: str
    run_id: str
    step_id: str
    visit: int = 1
    commit_sha: str
    created_at: str
    resumed_from: str | None = None
    cost_usd: float = 0.0
    tokens: int = 0
    evidence_ids: list[str] = Field(default_factory=list)
    provider_snapshot: dict[str, Any] = Field(default_factory=dict)

    @property
    def visit_label(self) -> str:
        return f"{self.step_id}@{self.visit}"


class CheckpointStore:
    """Append-friendly JSON checkpoint store under ``<state_dir>/checkpoints/``."""

    def __init__(self, root: Path) -> None:
        self.root = root / "checkpoints"
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, run_id: str) -> Path:
        return self.root / f"{run_id}.json"

    def list(self, run_id: str) -> list[Checkpoint]:
        p = self._path(run_id)
        if not p.is_file():
            return []
        raw = json.loads(p.read_text(encoding="utf-8"))
        return [Checkpoint.model_validate(item) for item in raw]

    def get(self, run_id: str, checkpoint_id: str) -> Checkpoint:
        for cp in self.list(run_id):
            if cp.checkpoint_id == checkpoint_id:
                return cp
        raise CheckpointError(f"checkpoint '{checkpoint_id}' not found for run '{run_id}'")

    def record(
        self,
        state_store: StateStore,
        checkpoint: Checkpoint,
        *,
        actor: str = "asac",
    ) -> Checkpoint:
        items = self.list(checkpoint.run_id)
        if any(c.checkpoint_id == checkpoint.checkpoint_id for c in items):
            raise CheckpointError(f"checkpoint '{checkpoint.checkpoint_id}' already exists")
        items.append(checkpoint)
        self._path(checkpoint.run_id).write_text(
            json.dumps([c.model_dump() for c in items], indent=2) + "\n",
            encoding="utf-8",
        )
        state_store.append_audit(
            checkpoint.run_id,
            actor,
            "checkpoint.written",
            checkpoint.created_at,
            checkpoint.step_id,
            f"id={checkpoint.checkpoint_id} visit={checkpoint.visit_label} "
            f"sha={checkpoint.commit_sha[:12]}",
        )
        return checkpoint


def _git(repo: Path, *args: str) -> str:
    env = dict(os.environ)
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        env.pop(k, None)
    proc = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        env=env,
    )
    if proc.returncode != 0:
        raise CheckpointError(
            f"git {' '.join(args[:2])} failed: {(proc.stderr or proc.stdout).strip()}"
        )
    return proc.stdout.strip()


@dataclass(frozen=True)
class ForkResult:
    new_run_id: str
    branch: str
    commit_sha: str
    resumed_from: str


@dataclass(frozen=True)
class RewindResult:
    run_id: str
    commit_sha: str
    invalidated_gates: tuple[str, ...]


def fork_run(
    repo: Path,
    state_store: StateStore,
    cp_store: CheckpointStore,
    source_run_id: str,
    checkpoint_id: str,
    new_run_id: str,
    *,
    actor: str = "asac",
) -> ForkResult:
    """Fork a new run from ``source_run_id`` at ``checkpoint_id`` without copying gate approvals."""
    source = state_store.get_run(source_run_id)
    cp = cp_store.get(source_run_id, checkpoint_id)
    branch = f"asac/{new_run_id}"
    _git(repo, "branch", branch, cp.commit_sha)

    at = now_iso()
    resumed_from = f"{source_run_id}:{checkpoint_id}"
    state_store.create_run(new_run_id, source.pipeline, at)
    state_store.append_audit(
        new_run_id,
        actor,
        "run.forked",
        at,
        detail=f"from={resumed_from} sha={cp.commit_sha} gates_copied=0",
    )
    state_store.append_audit(
        source_run_id,
        actor,
        "run.forked",
        at,
        cp.step_id,
        f"child={new_run_id} checkpoint={checkpoint_id}",
    )
    fork_cp = Checkpoint(
        checkpoint_id=f"{new_run_id}_origin",
        run_id=new_run_id,
        step_id=cp.step_id,
        visit=1,
        commit_sha=cp.commit_sha,
        created_at=at,
        resumed_from=resumed_from,
        cost_usd=0.0,
        tokens=0,
        evidence_ids=list(cp.evidence_ids),
        provider_snapshot=dict(cp.provider_snapshot),
    )
    cp_store.record(state_store, fork_cp, actor=actor)
    return ForkResult(
        new_run_id=new_run_id,
        branch=branch,
        commit_sha=cp.commit_sha,
        resumed_from=resumed_from,
    )


def rewind_run(
    repo: Path,
    state_store: StateStore,
    cp_store: CheckpointStore,
    run_id: str,
    checkpoint_id: str,
    *,
    actor: str = "asac",
    branch: str | None = None,
) -> RewindResult:
    """Rewind a run branch to ``checkpoint_id`` and invalidate non-ancestor gates (G1 / S22)."""
    cp = cp_store.get(run_id, checkpoint_id)
    target_branch = branch or f"asac/{run_id}"
    _git(repo, "branch", "-f", target_branch, cp.commit_sha)

    at = now_iso()
    invalidated: list[str] = []
    for gate in state_store.list_gates():
        if gate.run_id != run_id:
            continue
        still_valid = gate.subject is not None and is_ancestor(repo, gate.subject, cp.commit_sha)
        if not still_valid and gate.status in ("approved", "rejected"):
            state_store.invalidate_gate(gate.gate_id, subject=cp.commit_sha)
            invalidated.append(gate.gate_id)
            state_store.append_audit(
                run_id,
                actor,
                "gate.invalidated",
                at,
                gate.step_id,
                f"{gate.gate_id} subject={gate.subject or '-'} "
                f"not ancestor of {cp.commit_sha[:12]}",
            )

    state_store.set_run_status(run_id, "running")
    state_store.append_audit(
        run_id,
        actor,
        "run.rewound",
        at,
        cp.step_id,
        f"checkpoint={checkpoint_id} sha={cp.commit_sha[:12]} invalidated={len(invalidated)}",
    )
    return RewindResult(
        run_id=run_id,
        commit_sha=cp.commit_sha,
        invalidated_gates=tuple(invalidated),
    )
