"""Tests for Étape 4 (L1–L2): checkpoints, fork/rewind (G1), and conditional graph execution."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from asac.adapters.state_sqlite import SqliteStateStore
from asac.engine.checkpoints import Checkpoint, CheckpointStore, fork_run, rewind_run
from asac.engine.graph import (
    GraphContext,
    GraphError,
    StepExecutionResult,
    eval_when,
    execute_graph,
    validate_pipeline_graph,
)
from asac.model.manifest import NextEdge, Pipeline, Step
from asac.ports.state import GateRecord


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@e.x", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _step(
    *,
    next_edges: list[NextEdge] | None = None,
    max_visits: int | None = None,
    goal_gate: bool = False,
) -> Step:
    return Step(
        capability="implementation",
        agent="dev",
        next=next_edges or [],
        maxVisits=max_visits,
        goalGate=goal_gate,
    )


# --- L1: Checkpoints, Fork & Rewind with G1 gate invalidation ----------------------------------


def test_checkpoints_fork_and_rewind_enforce_g1_gate_invalidation(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("init\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")

    _git(repo, "checkout", "-q", "-b", "asac/r1")
    (repo / "SPEC.md").write_text("# Spec\n")
    _git(repo, "add", "SPEC.md")
    _git(repo, "commit", "-q", "-m", "asac: requirements (run r1)")
    sha_req = _git(repo, "rev-parse", "HEAD")

    (repo / "app.py").write_text("x = 1\n")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-q", "-m", "asac: development (run r1)")
    sha_dev = _git(repo, "rev-parse", "HEAD")

    store = SqliteStateStore(tmp_path / "state.db")
    cp_store = CheckpointStore(tmp_path / "state")
    store.create_run("r1", "feature", "2026-12-09T10:00:00Z")

    cp1 = cp_store.record(
        store,
        Checkpoint(
            checkpoint_id="cp1",
            run_id="r1",
            step_id="requirements",
            visit=1,
            commit_sha=sha_req,
            created_at="2026-12-09T10:01:00Z",
            evidence_ids=["spec_reviewed"],
        ),
    )
    cp_store.record(
        store,
        Checkpoint(
            checkpoint_id="cp2",
            run_id="r1",
            step_id="development",
            visit=1,
            commit_sha=sha_dev,
            created_at="2026-12-09T10:02:00Z",
            evidence_ids=["spec_reviewed", "tests_green"],
        ),
    )
    assert cp1.visit_label == "requirements@1"

    # Both gates approved on r1 (g_req on sha_req, g_dev on sha_dev).
    store.open_gate(
        GateRecord(
            "gate_r1_requirements",
            "r1",
            "requirements",
            "human",
            "product_owner",
            "pending",
            "2026-12-09T10:01:00Z",
            subject=sha_req,
        )
    )
    store.decide_gate("gate_r1_requirements", "approved", "po", "2026-12-09T10:01:30Z", None)
    store.open_gate(
        GateRecord(
            "gate_r1_development",
            "r1",
            "development",
            "human",
            "tech_lead",
            "pending",
            "2026-12-09T10:02:00Z",
            subject=sha_dev,
        )
    )
    store.decide_gate("gate_r1_development", "approved", "tl", "2026-12-09T10:02:30Z", None)

    # Fork from cp1: creates asac/r1-fork at sha_req with ZERO copied gates (G1)!
    forked = fork_run(repo, store, cp_store, "r1", "cp1", "r1-fork", actor="alice")
    assert forked.commit_sha == sha_req and forked.resumed_from == "r1:cp1"
    assert _git(repo, "rev-parse", "asac/r1-fork") == sha_req
    assert [g for g in store.list_gates() if g.run_id == "r1-fork"] == []

    # Rewind r1 back to cp1 (sha_req): gate_r1_development (on sha_dev) MUST be invalidated,
    # while gate_r1_requirements (on sha_req, ancestor of sha_req) remains approved!
    _git(repo, "checkout", "-q", "main")
    rewound = rewind_run(repo, store, cp_store, "r1", "cp1", actor="alice")
    assert rewound.commit_sha == sha_req
    assert rewound.invalidated_gates == ("gate_r1_development",)
    assert store.get_gate("gate_r1_development").status == "pending"
    assert store.get_gate("gate_r1_requirements").status == "approved"
    assert any(a.action == "gate.invalidated" for a in store.audit("r1"))
    store.close()


# --- L2: Conditional graph transitions, cycle guards, failure signatures & goalGate -----------


def test_graph_validation_rejects_unbounded_cycles_and_unsafe_when_expressions() -> None:
    unbounded = Pipeline(
        steps={
            "verify": _step(next_edges=[NextEdge(to="fix")]),
            "fix": _step(next_edges=[NextEdge(to="verify")]),
        }
    )
    errs = validate_pipeline_graph(unbounded)
    assert any("ASAC030" in e and "maxVisits" in e for e in errs)

    unsafe = Pipeline(
        steps={
            "a": _step(next_edges=[NextEdge(to="END", when="__import__('os').system('id')")]),
        }
    )
    unsafe_errs = validate_pipeline_graph(unsafe)
    assert any("ASAC030" in e for e in unsafe_errs)

    # Safe read-only expression evaluates deterministically.
    assert eval_when(
        'outcome == "succeeded" and evidence.tests_green == True and visits <= 2',
        GraphContext(outcome="succeeded", visits=1, evidence={"tests_green": True}),
    )


def test_graph_execution_loop_governance_block_failure_breaker_and_goal_gate() -> None:
    pipe = Pipeline(
        steps={
            "implement": _step(next_edges=[NextEdge(to="verify", when='outcome == "succeeded"')]),
            "verify": _step(
                max_visits=3,
                goal_gate=True,
                next_edges=[
                    NextEdge(to="END", when="evidence.tests_green == True", weight=10),
                    NextEdge(to="fix"),
                ],
            ),
            "fix": _step(max_visits=3, next_edges=[NextEdge(to="verify")]),
        }
    )

    # 1. Happy loop: implement@1 -> verify@1 (red) -> fix@1 -> verify@2 (green) -> END.
    def happy(step_id: str, visit: int) -> StepExecutionResult:
        if step_id == "verify":
            return StepExecutionResult("succeeded", evidence={"tests_green": visit >= 2})
        return StepExecutionResult("succeeded")

    r_ok = execute_graph(pipe, "implement", happy)
    assert r_ok.final_status == "completed"
    assert r_ok.visits == ("implement@1", "verify@1", "fix@1", "verify@2")

    # 2. Governance outcome (blocked / gate_waiting) is NEVER routed by `next`.
    r_blk = execute_graph(pipe, "implement", lambda _s, _v: StepExecutionResult("blocked"))
    assert r_blk.final_status == "blocked" and r_blk.visits == ("implement@1",)

    # 3. Repeated identical failure signature stops loop early into needs_attention!
    def stuck(step_id: str, _visit: int) -> StepExecutionResult:
        if step_id == "verify":
            return StepExecutionResult("succeeded", evidence={"tests_green": False})
        if step_id == "fix":
            return StepExecutionResult(
                "failed", error_signature="AssertionError: expected 4", touched_files=("app.py",)
            )
        return StepExecutionResult("succeeded")

    r_stuck = execute_graph(pipe, "implement", stuck, max_identical_failures=2)
    assert r_stuck.final_status == "needs_attention"
    assert "repeated identical failure" in r_stuck.reason

    # 4. goalGate: if graph reaches END without succeeding the goalGate step, run fails!
    skip_pipe = Pipeline(
        steps={
            "start": _step(next_edges=[NextEdge(to="END")]),
            "must_pass": _step(goal_gate=True),
        }
    )
    r_goal = execute_graph(skip_pipe, "start", lambda _s, _v: StepExecutionResult("succeeded"))
    assert r_goal.final_status == "failed" and r_goal.unmet_goal_gates == ("must_pass",)

    # 5. Unbounded visits hit maxVisits -> needs_attention.
    def never_green(step_id: str, _visit: int) -> StepExecutionResult:
        if step_id == "verify":
            return StepExecutionResult("succeeded", evidence={"tests_green": False})
        return StepExecutionResult("succeeded")

    r_cap = execute_graph(pipe, "implement", never_green)
    assert r_cap.final_status == "needs_attention" and "maxVisits" in r_cap.reason

    with pytest.raises(GraphError):
        execute_graph(pipe, "ghost", happy)
