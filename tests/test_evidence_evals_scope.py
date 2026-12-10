"""Tests for Étape 2 bis: P1/P2 typed verified evidence, P3 denyWritePaths, P5 eval run."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from asac.adapters.runner_local import FakeRunner
from asac.adapters.sandbox import SandboxPolicy, build_settings
from asac.cli import app as cli_app
from asac.engine.apply import Exit, create_run, execute
from asac.engine.evals import config_paths_changed, run_evals
from asac.engine.run_state import RunState
from asac.engine.runtime import make_context, open_store
from asac.governance.evidence import (
    EvidencePayloadError,
    policy_inputs_from_evidence,
    tally_review_findings,
    validate_evidence_payload,
    verify_intent_doc,
    verify_plan_diff_match,
    verify_plan_doc,
    verify_spec_doc,
)
from asac.loader.load import load_manifest
from asac.ports.runner import ExecResult
from tests.conftest import init_git

# --- P1 & P2: platform-verified typed evidence -------------------------------------------------


def test_intent_spec_plan_and_plan_diff_match_verification(tmp_path: Path) -> None:
    (tmp_path / "INTENT.md").write_text(
        "# Instant SEPA payouts\n\n## Goals\n- Lower payout latency under 5s\n- Keep audit trail\n",
        encoding="utf-8",
    )
    (tmp_path / "SPEC.md").write_text(
        "# SEPA spec\n\n## Acceptance criteria\n- Returns 202 on valid transfer\n"
        "## Flagged concerns\n- Partner bank rate limit\n",
        encoding="utf-8",
    )
    (tmp_path / "PLAN.md").write_text(
        "# Implementation plan\n\n## Fichiers modifiés\n"
        "- `src/sepa.py` (new client)\n- `tests/test_sepa.py`\n",
        encoding="utf-8",
    )

    intent = verify_intent_doc(tmp_path)
    assert intent.assurance == "verified" and len(intent.goals) == 2 and len(intent.sha256) == 64

    spec = verify_spec_doc(tmp_path)
    assert spec.acceptance_criteria == ["Returns 202 on valid transfer"]
    assert spec.flagged_concerns == ["Partner bank rate limit"]

    plan = verify_plan_doc(tmp_path)
    assert plan.planned_files == ["src/sepa.py", "tests/test_sepa.py"]

    # P2: deterministic verified match when PLAN.md lists planned files.
    exact = verify_plan_diff_match(plan, ["src/sepa.py", "tests/test_sepa.py"])
    assert exact.assurance == "verified" and exact.matched is True and not exact.unplanned_files

    drift = verify_plan_diff_match(plan, ["src/sepa.py", "src/extra.py"])
    assert drift.assurance == "verified" and drift.matched is False
    assert drift.unplanned_files == ["src/extra.py"] and drift.missing_files == [
        "tests/test_sepa.py"
    ]

    # P2: unstructured PLAN.md (no files section) degrades to `declared`.
    (tmp_path / "PLAN_LOOSE.md").write_text("# Loose plan\nJust do the thing.\n", encoding="utf-8")
    loose_plan = verify_plan_doc(tmp_path, "PLAN_LOOSE.md")
    loose_match = verify_plan_diff_match(loose_plan, ["src/sepa.py"])
    assert loose_match.assurance == "declared" and loose_match.matched is False


def test_review_tally_and_policy_inputs_reject_declared_evidence() -> None:
    findings = [
        {"severity": "important", "pass": "security", "msg": "SQL injection"},
        {"severity": "high", "pass": "bugs", "msg": "null deref"},
        {"severity": "nit", "pass": "compliance", "msg": "missing docstring"},
    ]
    verified_tally = tally_review_findings(
        findings, review_policy_path="docs/REVIEW_POLICY.md", independent_context=True
    )
    assert verified_tally.assurance == "verified"
    assert verified_tally.important_count == 2 and verified_tally.nit_count == 1
    assert verified_tally.by_pass.security == 1 and verified_tally.by_pass.bugs == 1
    assert verified_tally.review_policy_path == "docs/REVIEW_POLICY.md"

    # D21/D23: non-independent review is downgraded to `declared` and excluded from Rego inputs!
    self_tally = tally_review_findings(findings, independent_context=False)
    assert self_tally.assurance == "declared"
    assert policy_inputs_from_evidence([self_tally]) == {}

    # Verified tally populates real Rego inputs (fills the historical findings_count gap!).
    inputs = policy_inputs_from_evidence([verified_tally])
    assert inputs["findings_count"] == 3
    assert inputs["important_count"] == 2
    assert inputs["sast_high_count"] == 1

    # Strict schema validation rejects unknown evidence types.
    with pytest.raises(EvidencePayloadError):
        validate_evidence_payload("unknown_type", {})


# --- P3: scope.denyWritePaths ------------------------------------------------------------------


def test_sandbox_policy_populates_srt_deny_write(tmp_path: Path) -> None:
    pol = SandboxPolicy(workdir=tmp_path.resolve(), deny_write=("tests/**", "migrations/"))
    settings = build_settings(pol)
    assert settings["filesystem"]["denyWrite"] == [
        str(tmp_path.resolve() / "tests/**"),
        str(tmp_path.resolve() / "migrations/"),
    ]


def test_deny_write_paths_blocks_tdd_fix_step_editing_tests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P3: bugfix-tdd `fix` step with denyWritePaths: ['tests/**'] blocks any edit under tests/."""
    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-12-09T10:00:00Z")
    monkeypatch.setenv("ASAC_ISOLATE", "1")
    monkeypatch.setenv("ASAC_FAKE_DELEGATE", "1")
    monkeypatch.setenv("ASAC_STATE_DIR", str(tmp_path / "state"))

    proj = tmp_path / "tdd-repo"
    (proj / ".asac" / "skills").mkdir(parents=True)
    (proj / ".asac" / "skills" / "fix.md").write_text("Fix the bug without editing tests.\n")
    (proj / "tests").mkdir()
    (proj / "tests" / "test_calc.py").write_text("assert 1 + 1 == 2\n")
    (proj / "app").mkdir()
    (proj / "app" / "calc.py").write_text("def add(a, b): return a - b\n")
    (proj / "asac.yaml").write_text(
        """asac:
  spec: "0.4"
  workspace: tdd-demo
providers:
  llm: { source: asac/claude, version: "~> 1.0", config: {} }
capabilities:
  fix: { description: Fix bug, evidence: [tests_green] }
evidenceTypes:
  tests_green: { description: Tests pass }
skills:
  fix: { ref: .asac/skills/fix.md, fulfils: fix }
agents:
  coder: { skill: fix, provider: llm, harness: claude-code }
pipelines:
  bugfix-tdd:
    description: Fix without weakening tests
    steps:
      fix:
        capability: fix
        agent: coder
        mode: delegate
        execution: { runner: docker }
        scope:
          denyWritePaths: ["tests/**"]
        producesEvidence: [tests_green]
""",
        encoding="utf-8",
    )
    init_git(proj)
    manifest = load_manifest(proj / "asac.yaml")
    report = '{"type":"result","is_error":false,"total_cost_usd":0.01,"usage":{},"result":"ok"}\n'

    # Cheating agent edits tests/test_calc.py -> blocked with scope.violated!
    with open_store(proj / "asac.yaml") as store:

        class CheatingRunner(FakeRunner):
            def exec(self, handle: str, argv: list[str], timeout: int) -> ExecResult:
                wt = RunState(store.audit("tdd-bad")).workspace
                assert wt is not None
                (wt / "tests" / "test_calc.py").write_text("assert True\n")
                return ExecResult(0, report)

        ctx = make_context(manifest, "bugfix-tdd", store, proj, "fake", runner=CheatingRunner())
        create_run(ctx, "tdd-bad")
        out = execute(ctx, "tdd-bad")
        assert out.code == Exit.BLOCKED and "denied paths" in out.message
        assert any(a.action == "scope.violated" for a in store.audit("tdd-bad"))

    # Honest agent edits only app/calc.py -> passes cleanly!
    with open_store(proj / "asac.yaml") as store:

        class HonestRunner(FakeRunner):
            def exec(self, handle: str, argv: list[str], timeout: int) -> ExecResult:
                wt = RunState(store.audit("tdd-ok")).workspace
                assert wt is not None
                (wt / "app" / "calc.py").write_text("def add(a, b): return a + b\n")
                return ExecResult(0, report)

        ctx = make_context(manifest, "bugfix-tdd", store, proj, "fake", runner=HonestRunner())
        create_run(ctx, "tdd-ok")
        out = execute(ctx, "tdd-ok")
        assert out.code == Exit.COMPLETED


# --- P5: asac eval run -------------------------------------------------------------------------


def test_config_paths_changed_and_asac_eval_run_cli(
    sandbox_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert config_paths_changed(["asac.yaml"])
    assert config_paths_changed([".asac/skills/spec.md"])
    assert config_paths_changed([".asac/hooks/tests-green.sh"])
    assert not config_paths_changed(["src/app.py", "README.md"])

    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-12-09T10:00:00Z")
    monkeypatch.setenv("ASAC_ISOLATE", "1")
    eval_dir = sandbox_project / "evals"
    eval_dir.mkdir()
    (eval_dir / "01-spec-gate.json").write_text(
        json.dumps(
            {
                "id": "spec-gate",
                "description": "Feature pipeline reaches requirements gate with REQUEST.md",
                "pipeline": "feature",
                "request": "Add healthz endpoint",
                "expected_exit": 2,
                "expected_files": ["REQUEST.md"],
            }
        ),
        encoding="utf-8",
    )
    (eval_dir / "02-failing-expectation.json").write_text(
        json.dumps(
            {
                "id": "wrong-exit",
                "description": "Expects exit 0 without approvals (fails)",
                "pipeline": "feature",
                "expected_exit": 0,
            }
        ),
        encoding="utf-8",
    )

    # First run via engine API directly.
    rep = run_evals(sandbox_project, eval_dir, harness="fake")
    assert rep.payload.total == 2 and rep.payload.passed == 1 and rep.payload.failed == 1
    assert rep.payload.pass_rate == 0.5 and rep.payload.assurance == "verified"

    # CLI run with --out, --baseline, and --min-pass-rate.
    baseline_file = tmp_path / "baseline.json"
    baseline_file.write_text(json.dumps(rep.to_dict()), encoding="utf-8")
    out_file = tmp_path / "latest.json"

    cli = CliRunner()
    # 0.5 < default min-pass-rate 1.0 -> exits 3 (blocked).
    blocked = cli.invoke(
        cli_app,
        [
            "eval",
            "run",
            "-f",
            str(sandbox_project / "asac.yaml"),
            "--baseline",
            str(baseline_file),
            "--out",
            str(out_file),
            "--json",
        ],
    )
    assert blocked.exit_code == 3, blocked.output
    data = json.loads(blocked.output)
    assert data["summary"]["pass_rate"] == 0.5 and data["summary"]["delta"] == 0.0
    assert out_file.is_file()

    # With --min-pass-rate 0.5 -> exits 0!
    ok = cli.invoke(
        cli_app,
        [
            "eval",
            "run",
            "-f",
            str(sandbox_project / "asac.yaml"),
            "--min-pass-rate",
            "0.5",
        ],
    )
    assert ok.exit_code == 0, ok.output
    # Source project stayed untouched (no .asac-state created inside sandbox_project).
    assert not (sandbox_project / ".asac-state").exists()
