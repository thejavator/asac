"""Platform delivery lifecycle: push branch, open MR/PR, human merge gate, merge, tracker sync.

All git push and forge API calls happen here, outside any agent sandbox. A change request opened
by ASAC is never merged without a human approval bound to the exact commit sha (C4 / G1 / G12).
"""

from __future__ import annotations

from contextlib import suppress
from datetime import timedelta
from typing import TYPE_CHECKING

from asac import clock
from asac.clock import fmt, now_iso, parse_ts
from asac.engine.run_state import RunState
from asac.governance.digest import check_approval_freshness, mr_digest
from asac.governance.floor import OrgFloor, effective_mode
from asac.ports.forge import Conflict, ForgeError
from asac.ports.forge import NotFound as ForgeNotFound
from asac.ports.notifier import Notification, NotifyError
from asac.ports.state import GateRecord, NotFound
from asac.ports.tracker import TrackerError

if TYPE_CHECKING:
    from asac.engine.apply import Context, Outcome

MERGE_STEP = "__merge"
MERGE_EVIDENCE = "cr_merged"


def merge_gate_id_for(run_id: str) -> str:
    return f"gate_{run_id}__merge"


def _ticket_of(state: RunState) -> tuple[str, str] | None:
    req = state.request
    if req is not None and req.key:
        return req.source, req.key
    trig = state.trigger
    if trig is not None:
        return trig[0], trig[1]
    return None


def report_to_tracker(
    ctx: Context, run_id: str, message: str, *, status: str | None = None
) -> None:
    """Best-effort write-back to the originating tracker. Never breaks the run or leaks secrets."""
    tracker = ctx.tracker
    if tracker is None:
        return
    state = RunState(ctx.store.audit(run_id))
    ticket = _ticket_of(state)
    if ticket is None:
        return
    provider, key = ticket
    if tracker.provider != provider or not tracker.valid_key(key):
        return
    try:
        tracker.comment(key, message)
        if status is not None:
            tracker.set_status(key, status)
    except TrackerError as exc:
        ctx.store.append_audit(
            run_id, ctx.actor, "tracker.failed", now_iso(), detail=f"{provider}:{key} {exc}"
        )
        return
    detail = f"{provider}:{key}" + (f" status={status}" if status else " comment")
    ctx.store.append_audit(run_id, ctx.actor, "tracker.updated", now_iso(), detail=detail)


def _cr_title_and_body(ctx: Context, run_id: str, state: RunState) -> tuple[str, str]:
    req = state.request
    if req is not None and req.title:
        prefix = f"[{req.key}] " if req.key and req.key not in ("cli", "web") else ""
        title = f"{prefix}{req.title}"[:200]
    else:
        title = f"ASAC {ctx.pipeline_name}: {run_id}"
    ev_list = [e.evidence_id for e in ctx.store.list_evidence(run_id)]
    lines = [
        f"Automated delivery for ASAC run `{run_id}` (pipeline `{ctx.pipeline_name}`).",
        "",
    ]
    if req is not None:
        lines.append(f"- Request source: `{req.source}` ({req.key or '-'})")
        lines.append(f"- Request digest: `sha256:{req.sha256}`")
        if req.url:
            lines.append(f"- Ticket: {req.url}")
    if ev_list:
        lines.append(f"- Produced evidence: {', '.join(f'`{e}`' for e in ev_list)}")
    return title, "\n".join(lines) + "\n"


def advance_delivery(ctx: Context, run_id: str) -> Outcome:
    """Push branch, open MR/PR, wait for human merge gate, then merge and sync tracker."""
    from asac.engine.apply import Exit, Outcome

    forge = ctx.forge
    assert forge is not None
    store = ctx.store
    state = RunState(store.audit(run_id))
    existing = state.change_request

    if existing is not None and existing.merged:
        store.set_run_status(run_id, "completed")
        store.append_audit(run_id, ctx.actor, "run.completed", now_iso())
        return Outcome(Exit.COMPLETED, run_id, f"merged {existing.url}")

    if existing is None:
        return _publish_and_open_gate(ctx, run_id, state)

    return _resolve_merge_gate(
        ctx,
        run_id,
        existing.cr_id,
        existing.url,
        existing.source_branch,
        existing.head_sha,
    )


def _repo_label(ctx: Context) -> str:
    forge = ctx.forge
    return str(
        getattr(forge, "repo", None)
        or getattr(forge, "project", None)
        or getattr(forge, "remote", None)
        or ctx.manifest.asac.workspace
    )


def _publish_and_open_gate(ctx: Context, run_id: str, state: RunState) -> Outcome:
    from asac.engine.apply import Exit, Outcome

    forge = ctx.forge
    assert forge is not None
    store = ctx.store
    branch = state.branch
    if not branch or ctx.root is None:
        reason = "cannot deliver run without an isolated git branch"
        store.set_step_status(run_id, MERGE_STEP, "failed")
        store.set_run_status(run_id, "failed")
        store.append_audit(run_id, ctx.actor, "step.failed", now_iso(), MERGE_STEP, reason)
        return Outcome(Exit.ERROR, run_id, f"failed at {MERGE_STEP}: {reason}")

    try:
        pushed_sha = forge.push_branch(ctx.root, branch)
    except (Conflict, ForgeError) as exc:
        reason = f"push failed for {branch}: {exc}"
        store.set_step_status(run_id, MERGE_STEP, "failed")
        store.set_run_status(run_id, "failed")
        store.append_audit(run_id, ctx.actor, "step.failed", now_iso(), MERGE_STEP, reason)
        report_to_tracker(ctx, run_id, f"ASAC run `{run_id}` failed to push `{branch}`: {exc}")
        return Outcome(Exit.ERROR, run_id, f"failed at {MERGE_STEP}: {reason}")

    store.append_audit(
        run_id,
        ctx.actor,
        "branch.pushed",
        now_iso(),
        MERGE_STEP,
        f"branch={branch} sha={pushed_sha}",
    )

    if not forge.capabilities().change_requests:
        store.set_step_status(run_id, MERGE_STEP, "completed")
        store.set_run_status(run_id, "completed")
        store.append_audit(run_id, ctx.actor, "run.completed", now_iso())
        report_to_tracker(
            ctx, run_id, f"ASAC run `{run_id}` pushed branch `{branch}` ({pushed_sha[:8]})."
        )
        return Outcome(Exit.COMPLETED, run_id, f"pushed {branch}")

    try:
        target = forge.default_branch()
        # Day-0 empty remote repositories have no target branch yet: push the local base
        # branch first so opening the bootstrap MR/PR succeeds against target.
        with suppress(ForgeError):
            try:
                forge.head(target)
            except ForgeNotFound:
                base_sha = forge.push_branch(ctx.root, target)
                store.append_audit(
                    run_id,
                    ctx.actor,
                    "branch.pushed",
                    now_iso(),
                    MERGE_STEP,
                    f"branch={target} sha={base_sha} (initialized remote base)",
                )
        title, desc = _cr_title_and_body(ctx, run_id, state)
        cr = forge.open_change_request(branch, target, title, desc)
    except ForgeError as exc:
        reason = f"open change request failed: {exc}"
        store.set_step_status(run_id, MERGE_STEP, "failed")
        store.set_run_status(run_id, "failed")
        store.append_audit(run_id, ctx.actor, "step.failed", now_iso(), MERGE_STEP, reason)
        report_to_tracker(ctx, run_id, f"ASAC run `{run_id}` failed to open MR/PR: {exc}")
        return Outcome(Exit.ERROR, run_id, f"failed at {MERGE_STEP}: {reason}")

    store.append_audit(
        run_id,
        ctx.actor,
        "cr.opened",
        now_iso(),
        MERGE_STEP,
        f"id={cr.id} url={cr.url} source={cr.source_branch} "
        f"target={cr.target_branch} sha={pushed_sha}",
    )

    floor = ctx.org_floor or OrgFloor()
    eff = effective_mode("pr_merge", floor, ctx.project_profile, ctx.run_context)
    if eff.mode == "disabled":
        reason = f"pr_merge disabled: {'; '.join(eff.reasons)}"
        store.set_step_status(run_id, MERGE_STEP, "blocked")
        store.set_run_status(run_id, "blocked")
        store.append_audit(run_id, ctx.actor, "step.blocked", now_iso(), MERGE_STEP, reason)
        return Outcome(Exit.BLOCKED, run_id, f"blocked at {MERGE_STEP}: {reason}")

    digest = mr_digest(_repo_label(ctx), cr.id, pushed_sha)
    expires_at = fmt(clock.now() + timedelta(seconds=floor.approval_ttl_seconds))
    gid = merge_gate_id_for(run_id)
    try:
        store.get_gate(gid)
    except NotFound:
        store.open_gate(
            GateRecord(
                gate_id=gid,
                run_id=run_id,
                step_id=MERGE_STEP,
                type="human",
                role=ctx.merge_role,
                status="pending",
                requested_at=now_iso(),
                timeout_at=None,
                evidence_ids=(MERGE_EVIDENCE,),
                subject=pushed_sha,
                action_digest=digest,
                expires_at=expires_at,
            )
        )
    store.set_step_status(run_id, MERGE_STEP, "gate_waiting")
    store.set_run_status(run_id, "gate_waiting")
    store.append_audit(run_id, ctx.actor, "gate.opened", now_iso(), MERGE_STEP, gid)
    if ctx.notifier is not None:
        try:
            ctx.notifier.send(
                Notification(
                    "gate.opened",
                    f"Merge approval needed: {gid}",
                    f"MR/PR {cr.url} is ready for human merge approval ({pushed_sha[:8]}).",
                    run_id,
                    MERGE_STEP,
                    gate_id=gid,
                    role=ctx.merge_role,
                )
            )
        except NotifyError as exc:
            store.append_audit(run_id, ctx.actor, "notify.failed", now_iso(), MERGE_STEP, str(exc))
    report_to_tracker(
        ctx,
        run_id,
        f"ASAC run `{run_id}` opened MR/PR {cr.url} (commit `{pushed_sha[:8]}`), "
        f"waiting for human merge approval (`{gid}`).",
    )
    return Outcome(Exit.WAITING, run_id, f"waiting for merge gate {gid}", gates=(gid,))


def _resolve_merge_gate(
    ctx: Context, run_id: str, cr_id: str, cr_url: str, source_branch: str, head_sha: str
) -> Outcome:
    from asac.engine.apply import Exit, Outcome

    forge = ctx.forge
    assert forge is not None
    store = ctx.store
    gid = merge_gate_id_for(run_id)
    gate = store.get_gate(gid)
    if gate.status == "pending":
        if gate.timeout_at and clock.now() > parse_ts(gate.timeout_at):
            store.decide_gate(gid, "expired", "system", now_iso(), None)
            store.append_audit(run_id, ctx.actor, "gate.expired", now_iso(), MERGE_STEP, gid)
            store.set_step_status(run_id, MERGE_STEP, "failed")
            store.set_run_status(run_id, "failed")
            return Outcome(Exit.ERROR, run_id, f"failed at {MERGE_STEP}: gate {gid} expired")
        store.set_run_status(run_id, "gate_waiting")
        return Outcome(Exit.WAITING, run_id, f"waiting for merge gate {gid}", gates=(gid,))
    if gate.status != "approved":
        reason = f"merge gate {gid} {gate.status}"
        store.set_step_status(run_id, MERGE_STEP, "failed")
        store.set_run_status(run_id, "failed")
        store.append_audit(run_id, ctx.actor, "step.failed", now_iso(), MERGE_STEP, reason)
        report_to_tracker(ctx, run_id, f"ASAC run `{run_id}` merge rejected ({cr_url}).")
        return Outcome(Exit.ERROR, run_id, f"failed at {MERGE_STEP}: {reason}")

    # G1 / G0: verify the approval is neither expired nor stale (branch received a new commit).
    live_head = gate.subject or head_sha
    if source_branch:
        with suppress(ForgeError):
            live_head = forge.head(source_branch)
    repo = _repo_label(ctx)
    live_digest = mr_digest(repo, cr_id, live_head) if live_head else gate.action_digest
    fresh, stale_reason = check_approval_freshness(gate, live_digest, now_iso())
    if not fresh and stale_reason is not None:
        floor = ctx.org_floor or OrgFloor()
        new_exp = fmt(clock.now() + timedelta(seconds=floor.approval_ttl_seconds))
        store.invalidate_gate(gid, subject=live_head, action_digest=live_digest, expires_at=new_exp)
        store.set_step_status(run_id, MERGE_STEP, "gate_waiting")
        store.set_run_status(run_id, "gate_waiting")
        store.append_audit(
            run_id,
            ctx.actor,
            stale_reason,
            now_iso(),
            MERGE_STEP,
            f"{gid} approved_sha={gate.subject or '-'} live_sha={live_head or '-'}",
        )
        report_to_tracker(
            ctx,
            run_id,
            f"ASAC run `{run_id}` merge approval invalidated ({stale_reason}) on {cr_url}; "
            f"re-approval required for `{live_head[:8]}`.",
        )
        return Outcome(
            Exit.WAITING, run_id, f"waiting for merge gate {gid} ({stale_reason})", gates=(gid,)
        )

    expected_sha = gate.subject or head_sha
    try:
        merged = forge.merge_change_request(cr_id, expected_head_sha=expected_sha or None)
    except Conflict as exc:
        reason = f"merge blocked: {exc}"
        store.set_step_status(run_id, MERGE_STEP, "blocked")
        store.set_run_status(run_id, "blocked")
        store.append_audit(run_id, ctx.actor, "cr.merge_conflict", now_iso(), MERGE_STEP, str(exc))
        report_to_tracker(ctx, run_id, f"ASAC run `{run_id}` merge blocked ({cr_url}): {exc}")
        return Outcome(Exit.BLOCKED, run_id, f"blocked at {MERGE_STEP}: {reason}")
    except ForgeError as exc:
        reason = f"merge failed: {exc}"
        store.set_step_status(run_id, MERGE_STEP, "failed")
        store.set_run_status(run_id, "failed")
        store.append_audit(run_id, ctx.actor, "step.failed", now_iso(), MERGE_STEP, reason)
        report_to_tracker(ctx, run_id, f"ASAC run `{run_id}` merge failed ({cr_url}): {exc}")
        return Outcome(Exit.ERROR, run_id, f"failed at {MERGE_STEP}: {reason}")

    at = now_iso()
    store.append_audit(
        run_id,
        ctx.actor,
        "cr.merged",
        at,
        MERGE_STEP,
        f"id={merged.id} url={merged.url} sha={expected_sha}",
    )
    if not store.has_evidence(run_id, MERGE_EVIDENCE):
        store.add_evidence(
            run_id, MERGE_EVIDENCE, produced_by=MERGE_STEP, at=at, approved_by=gate.decided_by
        )
        store.append_audit(run_id, ctx.actor, "evidence.produced", at, MERGE_STEP, MERGE_EVIDENCE)
    store.set_step_status(run_id, MERGE_STEP, "completed")
    store.append_audit(run_id, ctx.actor, "step.completed", at, MERGE_STEP)
    store.set_run_status(run_id, "completed")
    store.append_audit(run_id, ctx.actor, "run.completed", at)
    report_to_tracker(
        ctx,
        run_id,
        f"ASAC run `{run_id}` merged {merged.url} (approved by {gate.decided_by or 'reviewer'}).",
        status="Done",
    )
    return Outcome(Exit.COMPLETED, run_id, f"merged {merged.url}")
