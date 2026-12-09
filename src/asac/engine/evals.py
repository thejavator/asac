"""Configuration evaluation harness: ``asac eval run`` (MOTEUR § 12.5, P5).

Runs ``evals/*.json`` cases in disposable temporary workspaces when configuration changes
(``asac.yaml``, ``.asac/skills/**``, ``.asac/hooks/**``, ``.asac/policies/**``) and computes a
platform-verified ``eval_pass_rate`` payload with optional baseline comparison.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from asac.engine.apply import create_run, execute
from asac.engine.request import RunRequestData
from asac.engine.run_state import RunState
from asac.engine.runtime import make_context, open_store
from asac.governance.evidence import EvalPassRatePayload
from asac.governance.floor import matches_sensitive_path
from asac.loader.load import load_manifest
from asac.ports.runner import Runner

CONFIG_WATCH_PATTERNS: tuple[str, ...] = (
    "asac.yaml",
    ".asac/skills/**",
    ".asac/hooks/**",
    ".asac/policies/**",
)


class EvalError(Exception):
    """Invalid evaluation suite or case."""


class EvalCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=100)
    description: str = ""
    pipeline: str
    request: str = ""
    expected_exit: int = Field(default=2, ge=0, le=3)
    required_evidence: list[str] = Field(default_factory=list)
    expected_files: list[str] = Field(default_factory=list)
    max_cost_usd: float | None = Field(default=None, ge=0.0)


@dataclass(frozen=True)
class CaseResult:
    case_id: str
    passed: bool
    exit_code: int
    expected_exit: int
    cost_usd: float
    duration_seconds: float
    reasons: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "passed": self.passed,
            "exit_code": self.exit_code,
            "expected_exit": self.expected_exit,
            "cost_usd": round(self.cost_usd, 6),
            "duration_seconds": round(self.duration_seconds, 4),
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True)
class EvalReport:
    cases: tuple[CaseResult, ...]
    payload: EvalPassRatePayload

    def to_dict(self) -> dict[str, Any]:
        return {
            "summary": self.payload.model_dump(),
            "cases": [c.to_dict() for c in self.cases],
        }


def config_paths_changed(changed_files: Sequence[str]) -> bool:
    """True when a change touches manifest, skills, hooks or policies (triggers ``eval run``)."""
    return any(
        matches_sensitive_path(p, pat) for p in changed_files for pat in CONFIG_WATCH_PATTERNS
    )


def load_eval_cases(eval_dir: Path) -> list[EvalCase]:
    if not eval_dir.is_dir():
        raise EvalError(f"eval directory not found: {eval_dir}")
    files = sorted(eval_dir.glob("*.json"))
    if not files:
        raise EvalError(f"no *.json eval cases found in {eval_dir}")
    cases: list[EvalCase] = []
    for path in files:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise EvalError(f"cannot read eval case '{path.name}': {exc}") from None
        if isinstance(raw, list):
            for item in raw:
                cases.append(EvalCase.model_validate(item))
        elif isinstance(raw, dict):
            cases.append(EvalCase.model_validate(raw))
        else:
            raise EvalError(f"eval case '{path.name}' must be a JSON object or list")
    return cases


def _init_disposable_git(dest: Path) -> None:
    if (dest / ".git").exists():
        return
    env = {
        "PATH": "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "LC_ALL": "C",
    }
    for args in (
        ["git", "init", "-q", "-b", "main"],
        ["git", "add", "."],
        [
            "git",
            "-c",
            "user.name=ASAC Eval",
            "-c",
            "user.email=eval@localhost",
            "commit",
            "-q",
            "-m",
            "eval base",
        ],
    ):
        subprocess.run(args, cwd=dest, env=env, check=True, capture_output=True)


def run_evals(
    project_root: Path,
    eval_dir: Path | None = None,
    *,
    harness: str = "fake",
    baseline: EvalPassRatePayload | None = None,
    runner_factory: Callable[[Path], Runner] | None = None,
) -> EvalReport:
    """Execute every eval case in a disposable copy of ``project_root`` and score it."""
    cases = load_eval_cases(eval_dir or (project_root / "evals"))
    results: list[CaseResult] = []
    total_cost = 0.0
    total_duration = 0.0

    for case in cases:
        t0 = time.monotonic()
        with tempfile.TemporaryDirectory(prefix=f"asac-eval-{case.id}-") as tmp:
            dest = Path(tmp) / "repo"
            shutil.copytree(
                project_root,
                dest,
                ignore=shutil.ignore_patterns(".asac-state", ".git", ".venv", "__pycache__"),
            )
            _init_disposable_git(dest)
            manifest = load_manifest(dest / "asac.yaml")
            reasons: list[str] = []
            exit_code = 1
            cost = 0.0
            if case.pipeline not in manifest.pipelines:
                reasons.append(f"unknown pipeline '{case.pipeline}'")
            else:
                req = (
                    RunRequestData(
                        source="internal",
                        key=f"eval-{case.id}",
                        title=case.description or case.id,
                        body=case.request,
                        author="eval",
                    )
                    if case.request
                    else None
                )
                with open_store(dest / "asac.yaml") as store:
                    runner = runner_factory(dest) if runner_factory is not None else None
                    ctx = make_context(manifest, case.pipeline, store, dest, harness, runner=runner)
                    rid = f"eval_{case.id}"
                    create_run(ctx, rid, request=req)
                    outcome = execute(ctx, rid)
                    exit_code = int(outcome.code)
                    audit_rows = store.audit(rid)
                    state = RunState(audit_rows)
                    cost = state.spend.cost_usd
                    if exit_code != case.expected_exit:
                        reasons.append(f"exit {exit_code} != expected {case.expected_exit}")
                    have_ev = {e.evidence_id for e in store.list_evidence(rid)}
                    for want_ev in case.required_evidence:
                        if want_ev not in have_ev:
                            reasons.append(f"missing evidence '{want_ev}'")
                    work = state.workspace or dest
                    for rel in case.expected_files:
                        if not (work / rel).is_file():
                            reasons.append(f"missing expected file '{rel}'")
                    if case.max_cost_usd is not None and cost > case.max_cost_usd:
                        reasons.append(f"cost {cost:.4f} > max {case.max_cost_usd:.4f}")
        dt = time.monotonic() - t0
        total_cost += cost
        total_duration += dt
        results.append(
            CaseResult(
                case_id=case.id,
                passed=not reasons,
                exit_code=exit_code,
                expected_exit=case.expected_exit,
                cost_usd=cost,
                duration_seconds=dt,
                reasons=tuple(reasons),
            )
        )

    passed = sum(1 for r in results if r.passed)
    total = len(results)
    rate = passed / total if total else 0.0
    base_rate = baseline.pass_rate if baseline is not None else None
    delta = round(rate - base_rate, 4) if base_rate is not None else None
    payload = EvalPassRatePayload(
        total=total,
        passed=passed,
        failed=total - passed,
        pass_rate=round(rate, 4),
        baseline_pass_rate=base_rate,
        delta=delta,
        cost_usd=round(total_cost, 6),
        duration_seconds=round(total_duration, 4),
        assurance="verified",
    )
    return EvalReport(cases=tuple(results), payload=payload)
