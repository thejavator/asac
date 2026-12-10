"""Tests for Étape 3 bis (L5 bis): multi-run concurrency, footprints, and moving-base rebase."""

from __future__ import annotations

import subprocess
from pathlib import Path

from asac.adapters.jobs_sqlite import SqliteJobQueue
from asac.adapters.state_sqlite import SqliteStateStore
from asac.engine.apply import Exit, Outcome
from asac.engine.concurrency import (
    ConcurrencyController,
    ConcurrencyPolicy,
    RunFootprint,
    detect_overlaps,
    effective_concurrency,
    make_run_id,
    observe_git_footprint,
)
from asac.engine.delivery import MERGE_STEP, merge_gate_id_for
from asac.engine.rebase import (
    check_and_rebase_if_moved,
    invalidate_merge_gate_after_rebase,
)
from asac.engine.request import RunRequestData
from asac.engine.worker import RunRequest, enqueue_run, work_once
from asac.governance.digest import mr_digest
from asac.ports.state import GateRecord


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@e.x", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def test_cascading_ceilings_slot_accounting_per_key_budget_and_fairness() -> None:
    # Strictest ceiling wins (G11).
    org = ConcurrencyPolicy(org_max_slots=3, project_max_slots=2, conflict_policy="gate")
    proj = ConcurrencyPolicy(org_max_slots=10, project_max_slots=8, conflict_policy="warn")
    eff = effective_concurrency(org, proj)
    assert eff.org_max_slots == 3 and eff.project_max_slots == 2 and eff.conflict_policy == "gate"

    # Execution slots (not runs): parallel=2 occupies 2 slots; gate_waiting frees slots!
    ctl = ConcurrencyController(
        ConcurrencyPolicy(
            project_max_slots=2,
            per_key=1,
            project_budget_usd=10.0,
        )
    )
    d1 = ctl.admit(
        run_id="r1",
        tenant_id="acme",
        project_id="pay",
        pipeline="feature",
        key="PAY-1",
        parallel=2,
        estimated_budget_usd=4.0,
    )
    assert d1.action == "admit" and ctl.active_slots(project_id="pay") == 2

    # Same ticket key reuses existing active run (never duplicates).
    dup = ctl.admit(
        run_id="r1-dup", tenant_id="acme", project_id="pay", pipeline="feature", key="PAY-1"
    )
    assert dup.action == "reuse" and dup.existing_run_id == "r1"

    # Another run queues because 2/2 slots are held.
    d2 = ctl.admit(run_id="r2", tenant_id="acme", project_id="pay", pipeline="feature", key="PAY-2")
    assert d2.action == "queue" and d2.queue_position == 1

    # Once r1 enters gate_waiting, it holds 0 execution slots -> r2 is admitted immediately!
    ctl.set_status("r1", "gate_waiting")
    assert ctl.active_slots(project_id="pay") == 0
    d2_now = ctl.admit(
        run_id="r2",
        tenant_id="acme",
        project_id="pay",
        pipeline="feature",
        key="PAY-2",
        estimated_budget_usd=4.0,
    )
    assert d2_now.action == "admit"

    # Aggregated project budget reservation (G5): 4 + 4 + 5 = 13 > 10 -> deferred!
    d3 = ctl.admit(
        run_id="r3",
        tenant_id="acme",
        project_id="pay",
        pipeline="feature",
        key="PAY-3",
        estimated_budget_usd=5.0,
    )
    assert d3.action == "queue" and "budget" in d3.reason

    # Round-robin fairness across projects so a noisy project cannot starve another.
    queued = {"alpha": ["a1", "a2"], "beta": ["b1"]}
    p1 = ctl.pick_next_fair(queued)
    assert p1 == ("alpha", "a1")
    queued["alpha"].pop(0)
    p2 = ctl.pick_next_fair(queued)
    assert p2 == ("beta", "b1")
    queued["beta"].pop(0)
    p3 = ctl.pick_next_fair(queued)
    assert p3 == ("alpha", "a2")

    # Collision-free tenant + provider run IDs.
    id_gh = make_run_id("feature", "github", "12", tenant_id="acme")
    id_gl = make_run_id("feature", "gitlab", "12", tenant_id="acme")
    id_t2 = make_run_id("feature", "github", "12", tenant_id="globex")
    assert len({id_gh, id_gl, id_t2}) == 3


def test_worker_respects_concurrency_controller_and_frees_gate_waiting_slots(
    tmp_path: Path,
) -> None:
    q = SqliteJobQueue(tmp_path / "jobs.db")
    ctl = ConcurrencyController(ConcurrencyPolicy(project_max_slots=1, per_key=1))
    req1 = RunRequest(
        pipeline="feature",
        run_id="r1",
        project_id="pay",
        tenant_id="acme",
        request=RunRequestData(source="jira", key="PAY-1", title="First"),
    )
    req2 = RunRequest(
        pipeline="feature",
        run_id="r2",
        project_id="pay",
        tenant_id="acme",
        request=RunRequestData(source="jira", key="PAY-2", title="Second"),
    )
    enqueue_run(q, req1)
    enqueue_run(q, req2)

    # First run enters WAITING (human gate) -> frees its slot -> second run runs right away.
    done1 = work_once(
        q, lambda r: Outcome(Exit.WAITING, r.run_id, "waiting", gates=("g1",)), controller=ctl
    )
    assert done1 is not None and done1.finished is True and ctl.active_slots(project_id="pay") == 0

    done2 = work_once(q, lambda r: Outcome(Exit.COMPLETED, r.run_id, "done"), controller=ctl)
    assert done2 is not None and done2.run_id == "r2" and done2.finished is True


def test_footprint_observation_and_overlap_policies(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "src").mkdir()
    (repo / "src" / "pay.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    base = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "-q", "-b", "asac/r1")
    (repo / "src" / "pay.py").write_text("x = 2\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "edit pay")

    observed = observe_git_footprint(repo, base, "HEAD")
    assert observed == ("src/pay.py",)

    fp1 = RunFootprint("r1", "pay", declared_paths=("docs/",), observed_paths=observed)
    assert fp1.assurance == "observed" and fp1.effective_paths == ("src/pay.py",)

    fp2 = RunFootprint("r2", "pay", declared_paths=("src/",))
    ov_gate = detect_overlaps([fp1], fp2, policy="gate")
    assert ov_gate.action == "open_conflict_gate" and ov_gate.matches[0].other_run_id == "r1"

    ov_ser = detect_overlaps([fp1], fp2, policy="serialize")
    assert ov_ser.action == "serialize" and ov_ser.blocked_by == ("r1",)

    ov_warn = detect_overlaps([fp1], fp2, policy="warn")
    assert ov_warn.action == "warn"


def test_moving_base_rebase_retest_conflict_and_gate_invalidation(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("base\n", encoding="utf-8")
    (repo / "b.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")

    # Feature branch edits a.txt.
    _git(repo, "checkout", "-q", "-b", "asac/r1")
    (repo / "a.txt").write_text("feature-a\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "feature a")
    orig_head = _git(repo, "rev-parse", "HEAD")

    # Target hasn't moved yet -> up_to_date.
    up = check_and_rebase_if_moved(repo, "asac/r1", "main")
    assert up.status == "up_to_date" and up.new_head_sha == orig_head

    # Target moves cleanly (edits b.txt) -> rebase succeeds & retest runs.
    _git(repo, "checkout", "-q", "main")
    (repo / "b.txt").write_text("main-b\n", encoding="utf-8")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-q", "-m", "main moved")

    retested: list[Path] = []
    rb = check_and_rebase_if_moved(
        repo, "asac/r1", "main", retest_fn=lambda wt: (retested.append(wt) is None, "tests green")
    )
    assert rb.status == "rebased" and rb.retest_ok is True
    assert rb.new_head_sha != orig_head and len(retested) == 1

    # G1: invalidate approved merge gate because commit SHA changed after rebase!
    store = SqliteStateStore(tmp_path / "state.db")
    store.create_run("r1", "feature", "2026-12-09T10:00:00Z")
    gid = merge_gate_id_for("r1")
    store.open_gate(
        GateRecord(
            gate_id=gid,
            run_id="r1",
            step_id=MERGE_STEP,
            type="human",
            role="approver",
            status="pending",
            requested_at="2026-12-09T10:00:00Z",
            subject=orig_head,
            action_digest=mr_digest("o/r", "1", orig_head),
        )
    )
    store.decide_gate(gid, "approved", "alice", "2026-12-09T10:05:00Z", None)
    assert invalidate_merge_gate_after_rebase(store, "r1", "o/r", "1", rb.new_head_sha) is True
    g = store.get_gate(gid)
    assert g.status == "pending" and g.subject == rb.new_head_sha
    assert any(a.action == "gate.stale" for a in store.audit("r1"))
    store.close()

    # Target moves with conflicting edit on a.txt -> rebase cleanly aborted, reports conflict!
    _git(repo, "checkout", "-q", "main")
    (repo / "a.txt").write_text("conflicting-main\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "conflict on main")
    conf = check_and_rebase_if_moved(repo, "asac/r1", "main")
    assert conf.status == "conflict" and not conf.retest_ok
    assert _git(repo, "status", "--porcelain") == ""
