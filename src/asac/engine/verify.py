"""Central verifier: ``asac verify`` (portail-entreprise.md § 7.1, V1).

Replays the step hooks of a branch/commit using rules read exclusively from the protected branch
(P4: what judges never comes from what is judged), keeping one working directory across
``pre_tool`` and ``post_step`` so stateful hooks (e.g. ``step-scope.sh``) produce the exact same
verdict as locally.

Exit codes (§ 7.1):
- 0: every step verified
- 3: verification failed (missing step commit, rule tampered, hook failed, bundle violation)
- 1: internal / usage error (not a git repo, unknown ref, unreadable bundle/key)
"""

from __future__ import annotations

import io
import re
import shutil
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asac.engine.plan import topo_order
from asac.governance.bundle import (
    BundleError,
    load_signed_bundle,
    materialize_bundle_rules,
    merge_strict,
    verify_bundle,
)
from asac.hooks import HookError, run_hooks
from asac.loader.load import load_manifest
from asac.validate.checks import Severity, validate

# Commit subject written by ``workspace.commit_step``: ``asac: <step> (run <id>)``.
_STEP_COMMIT_RE = re.compile(r"^asac:\s+(?P<step>\S+)\s+\(run\s+(?P<run>[^)]+)\)\s*$")
_PROTECTED_PREFIXES = ("asac.yaml", "asac.vars.yaml", ".asac/")


class VerifyError(Exception):
    """Internal error preventing verification from running (exit 1)."""


@dataclass(frozen=True)
class HookCheck:
    name: str
    moment: str
    passed: bool
    output: str


@dataclass(frozen=True)
class StepVerdict:
    step_id: str
    commit_sha: str | None
    passed: bool
    hooks: tuple[HookCheck, ...] = ()
    failures: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "commit_sha": self.commit_sha,
            "passed": self.passed,
            "hooks": [
                {"name": h.name, "moment": h.moment, "passed": h.passed, "output": h.output}
                for h in self.hooks
            ],
            "failures": list(self.failures),
        }


@dataclass(frozen=True)
class VerifyReport:
    verified: bool
    target_sha: str
    base_sha: str
    rules_sha: str
    pipeline: str
    run_id: str | None
    bundle_sha256: str | None
    steps: tuple[StepVerdict, ...]
    failures: tuple[str, ...] = ()

    @property
    def exit_code(self) -> int:
        return 0 if self.verified else 3

    def to_dict(self) -> dict[str, Any]:
        return {
            "verified": self.verified,
            "exit_code": self.exit_code,
            "target_sha": self.target_sha,
            "base_sha": self.base_sha,
            "rules_sha": self.rules_sha,
            "pipeline": self.pipeline,
            "run_id": self.run_id,
            "bundle_sha256": self.bundle_sha256,
            "steps": [s.to_dict() for s in self.steps],
            "failures": list(self.failures),
        }


def _git(repo: Path, *args: str, binary: bool = False) -> subprocess.CompletedProcess[Any]:
    if shutil.which("git") is None:
        raise VerifyError("git is not installed")
    env = {
        "PATH": "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "LC_ALL": "C",
    }
    proc: subprocess.CompletedProcess[Any] = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=not binary,
        check=False,
        timeout=120,
    )
    return proc


def _rev_parse(repo: Path, ref: str) -> str:
    proc = _git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")
    if proc.returncode != 0:
        raise VerifyError(f"cannot resolve git ref '{ref}': {proc.stderr.strip()}")
    return str(proc.stdout).strip()


def _extract_tree(repo: Path, sha: str, dest: Path, *, keep_state: bool = False) -> None:
    """Extract commit ``sha`` into ``dest`` via ``git archive`` (never runs repo hooks).

    With ``keep_state=True`` preserves ``.asac-state/`` (written by ``pre_tool`` hooks such as
    ``step-scope.sh``) while replacing every tracked file with the snapshot of ``sha``.
    """
    dest.mkdir(parents=True, exist_ok=True)
    for child in list(dest.iterdir()):
        if keep_state and child.name == ".asac-state":
            continue
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    proc = _git(repo, "archive", "--format=tar", sha, binary=True)
    if proc.returncode != 0:
        raise VerifyError(f"git archive failed for {sha}")
    with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:") as tf:
        root = dest.resolve()
        for member in tf.getmembers():
            if member.issym() or member.islnk():
                continue
            target = (root / member.name).resolve()
            if not target.is_relative_to(root):
                raise VerifyError(f"archive member escapes destination: {member.name}")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                extracted = tf.extractfile(member)
                if extracted is not None:
                    target.write_bytes(extracted.read())
                    if member.mode & 0o111:
                        target.chmod(0o755)


def _diff_paths(repo: Path, parent_sha: str, commit_sha: str) -> list[str]:
    proc = _git(repo, "diff", "--name-only", f"{parent_sha}..{commit_sha}")
    if proc.returncode != 0:
        raise VerifyError(f"git diff failed: {proc.stderr.strip()}")
    return [line.strip() for line in str(proc.stdout).splitlines() if line.strip()]


def _touches_rules(paths: list[str]) -> list[str]:
    return [p for p in paths if p in ("asac.yaml", "asac.vars.yaml") or p.startswith(".asac/")]


def _step_commits(
    repo: Path, base_sha: str, target_sha: str, run_id: str | None
) -> tuple[dict[str, str], str | None]:
    """Scan ``base_sha..target_sha`` in chronological order for ``asac: <step> (run <id>)``."""
    proc = _git(repo, "log", "--reverse", "--format=%H\t%s", f"{base_sha}..{target_sha}")
    if proc.returncode != 0:
        raise VerifyError(f"git log failed: {proc.stderr.strip()}")
    found: dict[str, str] = {}
    inferred_run = run_id
    for line in str(proc.stdout).splitlines():
        sha, _, subject = line.partition("\t")
        m = _STEP_COMMIT_RE.match(subject.strip())
        if not m:
            continue
        step, rid = m.group("step"), m.group("run")
        if inferred_run is None:
            inferred_run = rid
        if rid == inferred_run:
            found[step] = sha.strip()
    return found, inferred_run


def verify_ref(
    repo: Path,
    target_ref: str,
    *,
    protected_ref: str = "main",
    pipeline_name: str | None = None,
    run_id: str | None = None,
    bundle_path: Path | None = None,
    pubkey_path: Path | None = None,
) -> VerifyReport:
    """Verify ``target_ref`` against rules extracted exclusively from ``protected_ref``."""
    if not (repo / ".git").exists() and _git(repo, "rev-parse", "--git-dir").returncode != 0:
        raise VerifyError(f"{repo} is not a git repository")

    rules_sha = _rev_parse(repo, protected_ref)
    target_sha = _rev_parse(repo, target_ref)
    mb = _git(repo, "merge-base", rules_sha, target_sha)
    if mb.returncode != 0 or not str(mb.stdout).strip():
        raise VerifyError(f"no common ancestor between '{protected_ref}' and '{target_ref}'")
    base_sha = str(mb.stdout).strip()

    # Check ancestor relationship: base_sha must be an ancestor of target_sha.
    anc = _git(repo, "merge-base", "--is-ancestor", base_sha, target_sha)
    if anc.returncode != 0:
        raise VerifyError("base commit is not an ancestor of target ref")

    with tempfile.TemporaryDirectory(prefix="asac-verify-") as tmp:
        rules_dir = Path(tmp) / "rules"
        work_dir = Path(tmp) / "work"
        _extract_tree(repo, rules_sha, rules_dir)

        manifest_file = rules_dir / "asac.yaml"
        if not manifest_file.is_file():
            raise VerifyError(f"protected ref '{protected_ref}' has no asac.yaml")
        try:
            manifest = load_manifest(manifest_file)
        except Exception as exc:
            return VerifyReport(
                verified=False,
                target_sha=target_sha,
                base_sha=base_sha,
                rules_sha=rules_sha,
                pipeline=pipeline_name or "",
                run_id=run_id,
                bundle_sha256=None,
                steps=(),
                failures=(f"protected manifest invalid: {exc}",),
            )

        findings = validate(manifest, rules_dir)
        errs = tuple(
            f"{f.code} {f.path}: {f.message}" for f in findings if f.severity is Severity.ERROR
        )
        if errs:
            return VerifyReport(
                verified=False,
                target_sha=target_sha,
                base_sha=base_sha,
                rules_sha=rules_sha,
                pipeline=pipeline_name or "",
                run_id=run_id,
                bundle_sha256=None,
                steps=(),
                failures=errs,
            )

        bundle_sha: str | None = None
        if bundle_path is not None:
            if pubkey_path is None or not pubkey_path.is_file():
                raise VerifyError("--pubkey is required when --bundle is given")
            try:
                signed = load_signed_bundle(bundle_path)
                bundle, bundle_sha, _ = verify_bundle(signed, pubkey_path.read_bytes())
            except BundleError as exc:
                return VerifyReport(
                    verified=False,
                    target_sha=target_sha,
                    base_sha=base_sha,
                    rules_sha=rules_sha,
                    pipeline=pipeline_name or "",
                    run_id=run_id,
                    bundle_sha256=None,
                    steps=(),
                    failures=(f"bundle rejected: {exc}",),
                )
            merged = merge_strict(bundle, manifest)
            if not merged.ok:
                return VerifyReport(
                    verified=False,
                    target_sha=target_sha,
                    base_sha=base_sha,
                    rules_sha=rules_sha,
                    pipeline=pipeline_name or "",
                    run_id=run_id,
                    bundle_sha256=bundle_sha,
                    steps=(),
                    failures=tuple(
                        f"bundle violation ({v.path}): {v.message}" for v in merged.violations
                    ),
                )
            manifest = merged.effective
            materialize_bundle_rules(bundle, rules_dir)

        if pipeline_name is None:
            if len(manifest.pipelines) != 1:
                raise VerifyError("multiple pipelines declared; pass --pipeline <name>")
            pipe_name = next(iter(manifest.pipelines))
        else:
            if pipeline_name not in manifest.pipelines:
                raise VerifyError(f"unknown pipeline '{pipeline_name}' in protected manifest")
            pipe_name = pipeline_name

        pipe = manifest.pipelines[pipe_name]
        ordered_steps = topo_order(pipe.steps)
        commits_by_step, resolved_run = _step_commits(repo, base_sha, target_sha, run_id)

        top_failures: list[str] = []
        # Also verify the overall branch diff never touched protected rule files (P4).
        overall_tampered = _touches_rules(_diff_paths(repo, base_sha, target_sha))
        if overall_tampered:
            top_failures.append(
                f"branch modifies protected rule files: {', '.join(overall_tampered)}"
            )

        verdicts: list[StepVerdict] = []
        prev_sha = base_sha
        for sid in ordered_steps:
            step = pipe.steps[sid]
            step_sha = commits_by_step.get(sid)
            if step_sha is None:
                verdicts.append(
                    StepVerdict(
                        step_id=sid,
                        commit_sha=None,
                        passed=False,
                        failures=(f"missing step commit 'asac: {sid} (run ...)'",),
                    )
                )
                continue

            step_failures: list[str] = []
            step_hooks: list[HookCheck] = []

            tampered = _touches_rules(_diff_paths(repo, prev_sha, step_sha))
            if tampered:
                step_failures.append(f"step modified protected rules: {', '.join(tampered)}")

            # Single working directory across pre_tool (parent) and post_step (step commit).
            _extract_tree(repo, prev_sha, work_dir, keep_state=False)
            base_env = {
                "ASAC_RUN_ID": resolved_run or "verify",
                "ASAC_STEP": sid,
                "ASAC_WORKTREE": str(work_dir),
                "ASAC_ROOT": str(rules_dir),
            }
            try:
                pre_results = run_hooks(
                    manifest,
                    rules_dir,
                    "pre_tool",
                    env={**base_env, "ASAC_HOOK_ATTACH": "pre_tool"},
                    workdir=work_dir,
                    step=step,
                )
            except HookError as exc:
                step_failures.append(f"pre_tool hook error: {exc}")
                pre_results = []
            for r in pre_results:
                step_hooks.append(HookCheck(r.name, "pre_tool", r.passed, r.output))
                if not r.passed and r.on_fail == "block":
                    step_failures.append(f"pre_tool hook '{r.name}' failed: {r.output}")

            _extract_tree(repo, step_sha, work_dir, keep_state=True)
            try:
                post_results = run_hooks(
                    manifest,
                    rules_dir,
                    "post_step",
                    env={**base_env, "ASAC_HOOK_ATTACH": "post_step"},
                    workdir=work_dir,
                    step=step,
                )
            except HookError as exc:
                step_failures.append(f"post_step hook error: {exc}")
                post_results = []
            for r in post_results:
                step_hooks.append(HookCheck(r.name, "post_step", r.passed, r.output))
                if not r.passed and r.on_fail == "block":
                    step_failures.append(f"post_step hook '{r.name}' failed: {r.output}")

            verdicts.append(
                StepVerdict(
                    step_id=sid,
                    commit_sha=step_sha,
                    passed=not step_failures,
                    hooks=tuple(step_hooks),
                    failures=tuple(step_failures),
                )
            )
            prev_sha = step_sha

    all_ok = (not top_failures) and all(v.passed for v in verdicts)
    return VerifyReport(
        verified=all_ok,
        target_sha=target_sha,
        base_sha=base_sha,
        rules_sha=rules_sha,
        pipeline=pipe_name,
        run_id=resolved_run,
        bundle_sha256=bundle_sha,
        steps=tuple(verdicts),
        failures=tuple(top_failures),
    )
