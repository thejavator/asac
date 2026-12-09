"""Audit hash-chaining, trace export, git trace refs, and mismatch detection (V4).

Implements ``portail-entreprise.md`` § 9.3 and § 13 (V4):
- Export a run's hash-chained audit log as a canonical ``TraceExport`` with ``trace_head``.
- Store and read traces under a dedicated git ref ``refs/asac/trace/<run_id>`` without
  touching the working tree or index.
- Detect tampering or local history rewrites against an anchored ``trace_head``
  (``verify.trace_invalid``), and detect declared-vs-verified discrepancies
  (``verify.mismatch``).
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from asac.ports.state import StateStore, compute_audit_hash

if TYPE_CHECKING:
    from asac.engine.verify import VerifyReport

_SAFE_RUN_ID = re.compile(r"^[A-Za-z0-9._-]+$")


class TraceError(Exception):
    """Raised when reading or writing a trace ref fails."""


class TraceEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seq: int
    at: str
    run_id: str | None = None
    step_id: str | None = None
    actor: str
    action: str
    detail: str = ""
    prev_hash: str | None = None
    entry_hash: str


class TraceExport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1"
    run_id: str
    trace_head: str | None = None
    entries: list[TraceEntry] = Field(default_factory=list)


@dataclass(frozen=True)
class TraceVerification:
    ok: bool
    trace_head: str | None
    errors: tuple[str, ...] = ()


def export_trace(store: StateStore, run_id: str) -> TraceExport:
    """Export a run's hash-chained audit entries as a ``TraceExport``."""
    rows = store.audit(run_id)
    entries: list[TraceEntry] = []
    for r in rows:
        eh = r.entry_hash or compute_audit_hash(
            r.prev_hash,
            at=r.at,
            run_id=r.run_id,
            step_id=r.step_id,
            actor=r.actor,
            action=r.action,
            detail=r.detail,
        )
        entries.append(
            TraceEntry(
                seq=r.seq,
                at=r.at,
                run_id=r.run_id,
                step_id=r.step_id,
                actor=r.actor,
                action=r.action,
                detail=r.detail,
                prev_hash=r.prev_hash,
                entry_hash=eh,
            )
        )
    head = entries[-1].entry_hash if entries else None
    return TraceExport(run_id=run_id, trace_head=head, entries=entries)


def verify_trace_chain(
    trace: TraceExport,
    *,
    anchored_head: str | None = None,
) -> TraceVerification:
    """Verify hash-chain integrity and optional anchored head (V4 / T12)."""
    errors: list[str] = []
    expected_prev: str | None = None
    for idx, entry in enumerate(trace.entries):
        if entry.prev_hash != expected_prev:
            errors.append(
                f"verify.trace_invalid: entry #{idx} (seq={entry.seq}) prev_hash mismatch "
                f"(expected {expected_prev!r}, got {entry.prev_hash!r})"
            )
        recomputed = compute_audit_hash(
            entry.prev_hash,
            at=entry.at,
            run_id=entry.run_id,
            step_id=entry.step_id,
            actor=entry.actor,
            action=entry.action,
            detail=entry.detail,
        )
        if entry.entry_hash != recomputed:
            errors.append(
                f"verify.trace_invalid: entry #{idx} (seq={entry.seq}) entry_hash mismatch "
                f"(expected {recomputed}, got {entry.entry_hash})"
            )
        expected_prev = entry.entry_hash

    computed_head = trace.entries[-1].entry_hash if trace.entries else None
    if trace.trace_head != computed_head:
        errors.append(
            f"verify.trace_invalid: trace_head {trace.trace_head!r} != last entry {computed_head!r}"
        )
    if anchored_head is not None and computed_head != anchored_head:
        errors.append(
            f"verify.trace_invalid: trace head {computed_head!r} differs from anchored head "
            f"{anchored_head!r} (possible local history rewrite)"
        )
    return TraceVerification(ok=not errors, trace_head=computed_head, errors=tuple(errors))


def compare_trace_to_verdict(trace: TraceExport, report: VerifyReport) -> tuple[str, ...]:
    """Compare declared step completions in a trace against central verification verdicts (V4).

    Returns ``verify.mismatch`` descriptions whenever the local trace declared a step as
    completed/passed while central verification failed it (or skipped an expected step).
    """
    declared_ok: set[str] = set()
    for e in trace.entries:
        if e.step_id and e.action in ("step.completed", "step.committed"):
            declared_ok.add(e.step_id)

    mismatches: list[str] = []
    for step in report.steps:
        if step.step_id in declared_ok and not step.passed:
            mismatches.append(
                f"verify.mismatch: step '{step.step_id}' declared completed in trace "
                f"but failed central verification ({'; '.join(step.failures)})"
            )
    return tuple(mismatches)


def _git_clean_env() -> dict[str, str]:
    env = dict(os.environ)
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        env.pop(k, None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.setdefault("GIT_AUTHOR_NAME", "ASAC Trace")
    env.setdefault("GIT_AUTHOR_EMAIL", "asac@localhost")
    env.setdefault("GIT_COMMITTER_NAME", "ASAC Trace")
    env.setdefault("GIT_COMMITTER_EMAIL", "asac@localhost")
    return env


def _git(repo: Path, *args: str, stdin_bytes: bytes | None = None) -> bytes:
    proc = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", *args],
        cwd=repo,
        input=stdin_bytes,
        capture_output=True,
        env=_git_clean_env(),
    )
    if proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", errors="replace").strip() or "git command failed"
        raise TraceError(f"git {' '.join(args[:2])}: {msg}")
    return proc.stdout


def _trace_ref(run_id: str, ref_prefix: str) -> str:
    if not _SAFE_RUN_ID.match(run_id):
        raise TraceError(f"unsafe run_id for trace ref: {run_id!r}")
    return f"{ref_prefix.rstrip('/')}/{run_id}"


def write_trace_ref(
    repo: Path,
    trace: TraceExport,
    *,
    ref_prefix: str = "refs/asac/trace",
) -> str:
    """Write ``trace`` as a self-contained git commit under ``refs/asac/trace/<run_id>``.

    Never modifies the working tree or index. Returns the created commit SHA.
    """
    ref = _trace_ref(trace.run_id, ref_prefix)
    payload = trace.model_dump_json(indent=2).encode("utf-8") + b"\n"
    blob_sha = _git(repo, "hash-object", "-w", "--stdin", stdin_bytes=payload).decode().strip()
    tree_line = f"100644 blob {blob_sha}\ttrace.json\n".encode()
    tree_sha = _git(repo, "mktree", stdin_bytes=tree_line).decode().strip()
    msg = f"asac trace {trace.run_id} (head={trace.trace_head or 'empty'})\n".encode()
    commit_sha = _git(repo, "commit-tree", tree_sha, stdin_bytes=msg).decode().strip()
    _git(repo, "update-ref", ref, commit_sha)
    return commit_sha


def read_trace_ref(
    repo: Path,
    run_id: str,
    *,
    ref_prefix: str = "refs/asac/trace",
) -> TraceExport:
    """Read and parse a ``TraceExport`` stored at ``refs/asac/trace/<run_id>``."""
    ref = _trace_ref(run_id, ref_prefix)
    raw = _git(repo, "show", f"{ref}:trace.json")
    try:
        return TraceExport.model_validate_json(raw)
    except Exception as exc:
        raise TraceError(f"invalid trace payload at {ref}: {exc}") from exc
