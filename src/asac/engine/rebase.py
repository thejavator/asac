"""Moving-base detection, rebase + re-test, and merge-gate invalidation (L5 bis / D15).

When a target branch advances while a run is active or waiting at its merge gate, ASAC
never merges against a stale base:
1. Check whether ``target_ref`` is already an ancestor of the run branch ``HEAD``.
2. If the target moved, rebase the run branch onto ``target_ref`` in its isolated worktree.
   On conflict, abort the rebase cleanly and report ``conflict``.
3. Run ``retest_fn`` against the rebased tree.
4. Because the commit SHA changed, invalidate the merge gate (``gate.stale``, G1) so a
   human re-approves the rebased commit before merging.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Literal

from asac import clock
from asac.clock import fmt, now_iso
from asac.engine.delivery import MERGE_STEP, merge_gate_id_for
from asac.governance.digest import mr_digest
from asac.ports.state import NotFound, StateStore

RebaseStatus = Literal["up_to_date", "rebased", "conflict", "retest_failed"]


@dataclass(frozen=True)
class RebaseResult:
    status: RebaseStatus
    base_sha: str
    target_sha: str
    new_head_sha: str
    retest_ok: bool
    detail: str = ""


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        env.pop(k, None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.setdefault("GIT_AUTHOR_NAME", "ASAC")
    env.setdefault("GIT_AUTHOR_EMAIL", "asac@localhost")
    env.setdefault("GIT_COMMITTER_NAME", "ASAC")
    env.setdefault("GIT_COMMITTER_EMAIL", "asac@localhost")
    return env


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        env=_git_env(),
    )


def is_ancestor(repo: Path, ancestor_ref: str, descendant_ref: str = "HEAD") -> bool:
    """Return True iff ``ancestor_ref`` is an ancestor of ``descendant_ref``."""
    res = _git(repo, "merge-base", "--is-ancestor", ancestor_ref, descendant_ref)
    return res.returncode == 0


def check_and_rebase_if_moved(
    worktree: Path,
    branch: str,
    target_ref: str,
    *,
    retest_fn: Callable[[Path], tuple[bool, str]] | None = None,
) -> RebaseResult:
    """Check whether ``target_ref`` advanced; if so, rebase ``branch`` and re-test (D15)."""
    head_before = _git(worktree, "rev-parse", branch).stdout.strip()
    target_sha = _git(worktree, "rev-parse", target_ref).stdout.strip()
    if is_ancestor(worktree, target_sha, head_before):
        return RebaseResult(
            status="up_to_date",
            base_sha=target_sha,
            target_sha=target_sha,
            new_head_sha=head_before,
            retest_ok=True,
            detail="target branch has not advanced",
        )

    co = _git(worktree, "checkout", "-q", branch)
    if co.returncode != 0:
        return RebaseResult(
            status="conflict",
            base_sha=head_before,
            target_sha=target_sha,
            new_head_sha=head_before,
            retest_ok=False,
            detail=f"checkout failed: {co.stderr.strip()}",
        )

    rb = _git(worktree, "rebase", target_ref)
    if rb.returncode != 0:
        _git(worktree, "rebase", "--abort")
        return RebaseResult(
            status="conflict",
            base_sha=head_before,
            target_sha=target_sha,
            new_head_sha=head_before,
            retest_ok=False,
            detail=(
                f"rebase conflict against {target_ref}: {(rb.stderr or rb.stdout).strip()[:300]}"
            ),
        )

    new_head = _git(worktree, "rev-parse", "HEAD").stdout.strip()
    if retest_fn is not None:
        ok, detail = retest_fn(worktree)
        if not ok:
            return RebaseResult(
                status="retest_failed",
                base_sha=head_before,
                target_sha=target_sha,
                new_head_sha=new_head,
                retest_ok=False,
                detail=detail,
            )

    return RebaseResult(
        status="rebased",
        base_sha=head_before,
        target_sha=target_sha,
        new_head_sha=new_head,
        retest_ok=True,
        detail=f"rebased onto {target_sha[:8]} -> {new_head[:8]}",
    )


def invalidate_merge_gate_after_rebase(
    store: StateStore,
    run_id: str,
    repo_label: str,
    cr_id: str,
    new_head_sha: str,
    *,
    actor: str = "asac",
    ttl_seconds: int = 86400,
) -> bool:
    """Invalidate the run's merge gate after a moving-base rebase (G1: commit SHA changed)."""
    gid = merge_gate_id_for(run_id)
    try:
        store.get_gate(gid)
    except NotFound:
        return False
    new_digest = mr_digest(repo_label, cr_id, new_head_sha)
    new_exp = fmt(clock.now() + timedelta(seconds=ttl_seconds))
    store.invalidate_gate(gid, subject=new_head_sha, action_digest=new_digest, expires_at=new_exp)
    store.set_step_status(run_id, MERGE_STEP, "gate_waiting")
    store.set_run_status(run_id, "gate_waiting")
    at = now_iso()
    store.append_audit(run_id, actor, "branch.rebased", at, MERGE_STEP, f"new_head={new_head_sha}")
    store.append_audit(
        run_id,
        actor,
        "gate.stale",
        at,
        MERGE_STEP,
        f"{gid} invalidated after moving-base rebase to {new_head_sha}",
    )
    return True
