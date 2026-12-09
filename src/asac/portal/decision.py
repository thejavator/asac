"""What a person needs to see before they sign a gate: how urgent it is, and what was checked.

Everything here is read from the run's audit and the clock. Nothing is invented: a hook that left
no record is not listed, and an old audit that did not record when a hook ran says so (empty).
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from asac.clock import parse_ts
from asac.ports.state import AuditRecord

SOON_SECONDS = 24 * 3600  # a decision due within a day is "soon"


@dataclass(frozen=True)
class Check:
    kind: str  # "hook"
    name: str
    moment: str  # "pre_tool" | "post_step" | "" for an audit that did not record it
    passed: bool
    output: str


def urgency(timeout_at: str | None, now: str) -> tuple[str, int | None]:
    """("late" | "soon" | "none", seconds until due; negative when late)."""
    if not timeout_at:
        return "none", None
    left = int((parse_ts(timeout_at) - parse_ts(now)).total_seconds())
    if left < 0:
        return "late", left
    return ("soon" if left <= SOON_SECONDS else "none"), left


def checks_from_audit(rows: list[AuditRecord], step_id: str) -> list[Check]:
    """The hook results of one step, in the order they ran."""
    out: list[Check] = []
    for a in rows:
        if a.step_id != step_id or a.action not in ("hook.passed", "hook.failed"):
            continue
        head, _, output = a.detail.partition("\n")
        moment, _, name = head.partition(" ")
        if moment not in ("pre_tool", "post_step") or not name:
            moment, name = "", head  # recorded before the moment was written
        out.append(Check("hook", name, moment, a.action == "hook.passed", output.strip()))
    return out


def started_at(rows: list[AuditRecord]) -> str | None:
    return next((a.at for a in rows if a.action == "run.created"), None)


@dataclass(frozen=True)
class ChangedFile:
    path: str
    change: str  # added | modified | deleted | renamed
    mounted: bool = (
        False  # written by ASAC for the tool (skill, CLAUDE.md...), not the agent's work
    )


# What the harnesses mount in the worktree. Anchored paths: a CLAUDE.md in a subfolder, or a
# settings file, is not ASAC's and stays in the agent's own list.
_MOUNTS = re.compile(
    r"^(\.claude/skills/[^/]+/SKILL\.md|\.bob/skills/[^/]+/SKILL\.md|\.agent/skills/[^/]+/SKILL\.md"
    r"|\.cursor/rules/asac-[^/]+\.mdc|\.github/instructions/asac-[^/]+\.instructions\.md"
    r"|CLAUDE\.md|AGENTS\.md|\.mcp\.json)$"
)


def is_asac_mount(path: str) -> bool:
    return bool(_MOUNTS.match(path))


_SHA = re.compile(r"^[0-9a-f]{40}$")
_KINDS = {"A": "added", "M": "modified", "D": "deleted", "R": "renamed", "T": "modified"}
_NOT_WORK = (".asac-state/", "__pycache__/")  # ASAC's bookkeeping and bytecode are not the work
MAX_PREVIEW_BYTES = 256 * 1024  # cap inline portal file previews at 256 KiB


def _safe_rel_path(rel_path: str) -> str | None:
    """Validate a relative repository path before handing it to git."""
    clean = rel_path.strip()
    if (
        not clean
        or "\x00" in clean
        or clean.startswith(("/", "-", "~"))
        or ".." in clean.split("/")
        or any(m in clean for m in _NOT_WORK)
    ):
        return None
    return clean


def read_commit_file(
    worktree: Path | None,
    sha: str,
    rel_path: str,
    root: Path | None = None,
) -> bytes | None:
    """Read raw bytes of ``rel_path`` at commit ``sha`` without trusting the worktree ``.git``.

    Returns None when the SHA, path, or object cannot be read safely.
    """
    clean = _safe_rel_path(rel_path)
    if clean is None or not _SHA.match(sha):
        return None
    try:
        from asac.engine.workspace import _NO_EXEC, WorkspaceError, real_gitdir

        cmd: list[str]
        cwd: Path
        if root is not None and worktree is not None and worktree.is_dir():
            try:
                gitdir = real_gitdir(root, worktree)
            except WorkspaceError:
                gitdir = None
            if gitdir is not None:
                cmd = [
                    "git",
                    "--git-dir",
                    str(gitdir),
                    *_NO_EXEC,
                    "cat-file",
                    "-p",
                    f"{sha}:{clean}",
                ]
                cwd = root
            else:
                cmd = ["git", *_NO_EXEC, "cat-file", "-p", f"{sha}:{clean}"]
                cwd = root
        elif root is not None and root.is_dir():
            cmd = ["git", *_NO_EXEC, "cat-file", "-p", f"{sha}:{clean}"]
            cwd = root
        elif worktree is not None and worktree.is_dir():
            cmd = ["git", *_NO_EXEC, "cat-file", "-p", f"{sha}:{clean}"]
            cwd = worktree
        else:
            return None
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def changed_files(worktree: Path, sha: str, root: Path | None = None) -> list[ChangedFile]:
    """The files the commit a gate approves changed, read from git. Empty if it cannot be read.

    ``sha`` comes from the database, but it is handed to git, so it must be a full commit id:
    anything else (an option, a ref name) is refused before git is run.

    With ``root`` (the main checkout) git reads the run's real git directory, found from the main
    repository. The worktree's own ``.git`` file is inside the folder the agent writes: trusted, it
    would let the agent show the reviewer the files of a repository it made up.
    """
    if not _SHA.match(sha) or not worktree.is_dir():
        return []
    try:
        if root is not None:
            from asac.engine.workspace import WorkspaceError, git_in_worktree

            try:
                proc = git_in_worktree(
                    root, worktree, "show", "--name-status", "--no-renames", "--format=", sha
                )
            except WorkspaceError:
                return []
        else:
            proc = subprocess.run(
                ["git", "show", "--name-status", "--no-renames", "--format=", sha],
                cwd=worktree, capture_output=True, text=True, timeout=20, check=False,
            )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    out: list[ChangedFile] = []
    for line in proc.stdout.splitlines():
        code, _, path = line.partition("\t")
        if not path or any(m in path for m in _NOT_WORK):
            continue
        out.append(ChangedFile(path, _KINDS.get(code[:1], "modified"), is_asac_mount(path)))
    return out
