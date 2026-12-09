"""Tests for Étape 3 (V1 & P1): `asac verify` and signed governance bundles."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from asac.cli import app as cli_app
from asac.engine.integrity import changed, snapshot
from asac.engine.verify import VerifyError, verify_ref
from asac.governance.bundle import (
    BudgetCeilings,
    BundleError,
    BundleHookSpec,
    CapabilityRequirement,
    GovernanceBundle,
    cache_bundle,
    generate_keypair,
    load_cached_bundle,
    merge_strict,
    sign_bundle,
    verify_bundle,
)
from asac.loader.load import load_manifest


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "user.name=ASAC", "-c", "user.email=asac@localhost", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _make_verifiable_repo(tmp_path: Path) -> Path:
    """Create a git repo on `main` with a stateful `step-scope.sh` hook (pre_tool + post_step)."""
    repo = tmp_path / "repo"
    (repo / ".asac" / "skills").mkdir(parents=True)
    (repo / ".asac" / "hooks").mkdir(parents=True)
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "calc.py").write_text("def double(n: int) -> int:\n    return n * 2\n")
    (repo / ".asac" / "skills" / "spec.md").write_text("Write SPEC.md with acceptance criteria.\n")
    (repo / ".asac" / "skills" / "dev.md").write_text("Implement SPEC.md.\n")
    # Stateful hook (same pattern as examples/real-tools/step-scope.sh):
    # writes a fingerprint of app/ in pre_tool, checks SPEC.md + unchanged app/ in post_step.
    step_scope = repo / ".asac" / "hooks" / "step-scope.sh"
    step_scope.write_text(
        """#!/bin/sh
snap=".asac-state/scope-$ASAC_RUN_ID-$ASAC_STEP.sha"
fp() { find app -type f | sort | xargs shasum | shasum | cut -d' ' -f1; }
if [ "$ASAC_HOOK_ATTACH" = "pre_tool" ]; then
  mkdir -p .asac-state
  fp > "$snap"
  exit 0
fi
if [ ! -s SPEC.md ]; then
  echo "SPEC.md missing" >&2
  exit 1
fi
if [ -f "$snap" ] && [ "$(fp)" != "$(cat "$snap")" ]; then
  echo "app/ modified during requirements" >&2
  exit 1
fi
""",
        encoding="utf-8",
    )
    step_scope.chmod(0o755)
    tests_ok = repo / ".asac" / "hooks" / "tests-green.sh"
    tests_ok.write_text("#!/bin/sh\ntest -s app/calc.py\n", encoding="utf-8")
    tests_ok.chmod(0o755)

    (repo / "asac.yaml").write_text(
        """asac:
  spec: "0.4"
  workspace: verify-demo
providers:
  llm: { source: asac/claude, version: "~> 1.0", config: {} }
capabilities:
  specification: { description: Write spec, evidence: [spec_reviewed] }
  implementation: { description: Write code, evidence: [tests_green] }
evidenceTypes:
  spec_reviewed: { description: Spec approved }
  tests_green: { description: Tests pass }
skills:
  spec: { ref: .asac/skills/spec.md, fulfils: specification }
  dev: { ref: .asac/skills/dev.md, fulfils: implementation }
agents:
  analyst: { skill: spec, provider: llm, harness: claude-code }
  coder: { skill: dev, provider: llm, harness: claude-code }
budgets:
  per_run: { cost_usd: 5.0, tokens: 100000 }
hooks:
  definitions:
    step-scope: { run: .asac/hooks/step-scope.sh, on_fail: block }
    tests-green: { run: .asac/hooks/tests-green.sh, on_fail: block }
pipelines:
  feature:
    description: Spec then implement
    steps:
      requirements:
        capability: specification
        agent: analyst
        mode: assist
        hooks: { pre_tool: [step-scope], post_step: [step-scope] }
        producesEvidence: [spec_reviewed]
        gate: { type: human, role: product_owner }
      development:
        capability: implementation
        agent: coder
        mode: delegate
        execution: { runner: docker }
        dependsOn: [requirements]
        requiresEvidence: [spec_reviewed]
        hooks: { post_step: [tests-green] }
        producesEvidence: [tests_green]
        gate: { type: human, role: qa }
""",
        encoding="utf-8",
    )
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "initial protected main")
    return repo


# --- V1: asac verify acceptance criteria -------------------------------------------------------


def test_verify_succeeds_on_clean_branch_with_stateful_hook(tmp_path: Path) -> None:
    """V1 criterion: healthy branch succeeds and stateful step-scope gives the same verdict."""
    repo = _make_verifiable_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "asac/run-clean")
    (repo / "SPEC.md").write_text("# Spec\n## Acceptance\n- ok\n")
    _git(repo, "add", "SPEC.md")
    _git(repo, "commit", "-q", "-m", "asac: requirements (run run-clean)")
    (repo / "app" / "calc.py").write_text("def double(n: int) -> int:\n    return n * 2\n# done\n")
    _git(repo, "add", "app/calc.py")
    _git(repo, "commit", "-q", "-m", "asac: development (run run-clean)")

    report = verify_ref(repo, "asac/run-clean", protected_ref="main")
    assert report.verified is True and report.exit_code == 0
    assert [s.step_id for s in report.steps] == ["requirements", "development"]
    assert all(s.passed for s in report.steps)

    # CLI exits 0 and emits valid JSON report.
    cli = CliRunner()
    res = cli.invoke(cli_app, ["verify", "asac/run-clean", "--repo", str(repo), "--json"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["verified"] is True and data["run_id"] == "run-clean"


def test_verify_rejects_hostile_branches_tampered_hook_manifest_or_missing_commit(
    tmp_path: Path,
) -> None:
    """V1 criteria: modified hook/manifest, app/ edit in spec, or missing step commit fail."""
    repo = _make_verifiable_repo(tmp_path)

    # Hostile 1: branch rewrites step-scope.sh to `exit 0` and omits SPEC.md.
    _git(repo, "checkout", "-q", "-b", "hostile-hook", "main")
    (repo / ".asac" / "hooks" / "step-scope.sh").write_text("#!/bin/sh\nexit 0\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "asac: requirements (run h1)")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "asac: development (run h1)")
    r1 = verify_ref(repo, "hostile-hook", protected_ref="main")
    assert r1.verified is False and r1.exit_code == 3
    assert any("protected rule" in f for f in r1.failures)
    assert any("SPEC.md missing" in f for f in r1.steps[0].failures)

    # Hostile 2: branch modifies asac.yaml.
    _git(repo, "checkout", "-q", "-b", "hostile-manifest", "main")
    (repo / "SPEC.md").write_text("# Spec\n")
    (repo / "asac.yaml").write_text((repo / "asac.yaml").read_text() + "\n# tampered\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "asac: requirements (run h2)")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "asac: development (run h2)")
    r2 = verify_ref(repo, "hostile-manifest", protected_ref="main")
    assert r2.verified is False and r2.exit_code == 3
    assert any("asac.yaml" in f for f in r2.failures)

    # Hostile 3: requirements step modifies app/calc.py -> caught by stateful step-scope.sh!
    _git(repo, "checkout", "-q", "-b", "hostile-scope", "main")
    (repo / "SPEC.md").write_text("# Spec\n")
    (repo / "app" / "calc.py").write_text("def double(n): return 0\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "asac: requirements (run h3)")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "asac: development (run h3)")
    r3 = verify_ref(repo, "hostile-scope", protected_ref="main")
    assert r3.verified is False and r3.exit_code == 3
    assert any("app/ modified during requirements" in f for f in r3.steps[0].failures)

    # Hostile 4: missing development step commit.
    _git(repo, "checkout", "-q", "-b", "hostile-missing", "main")
    (repo / "SPEC.md").write_text("# Spec\n")
    _git(repo, "add", "SPEC.md")
    _git(repo, "commit", "-q", "-m", "asac: requirements (run h4)")
    r4 = verify_ref(repo, "hostile-missing", protected_ref="main")
    assert r4.verified is False and r4.exit_code == 3
    assert any("missing step commit" in f for f in r4.steps[1].failures)

    # Non-git directory raises VerifyError (CLI exits 1).
    not_git = tmp_path / "plain"
    not_git.mkdir()
    with pytest.raises(VerifyError):
        verify_ref(not_git, "HEAD")
    assert CliRunner().invoke(cli_app, ["verify", "HEAD", "--repo", str(not_git)]).exit_code == 1


# --- P1: signed governance bundles, strict merge, cache & integrity ----------------------------


def test_signed_bundle_verification_tampering_and_expiration() -> None:
    priv, pub = generate_keypair()
    _, other_pub = generate_keypair()
    bundle = GovernanceBundle(
        version="2026.12.1",
        tenant_id="acme",
        expires_at="2027-01-01T00:00:00Z",
        key_id="acme-key-1",
        budget_ceilings=BudgetCeilings(max_cost_usd=10.0, max_tokens=200000),
    )
    signed = sign_bundle(bundle, priv)
    verified, sha, warnings = verify_bundle(signed, pub, now="2026-12-09T10:00:00Z")
    assert verified.version == "2026.12.1" and len(sha) == 64 and not warnings

    # Wrong key refused.
    with pytest.raises(BundleError, match="signature"):
        verify_bundle(signed, other_pub, now="2026-12-09T10:00:00Z")

    # Tampered payload refused.
    tampered = signed.model_copy(deep=True)
    tampered.bundle.budget_ceilings.max_cost_usd = 999.0
    with pytest.raises(BundleError, match="digest mismatch"):
        verify_bundle(tampered, pub, now="2026-12-09T10:00:00Z")

    # Expired bundle: fail-closed refuses; warn emits warning.
    with pytest.raises(BundleError, match="expired"):
        verify_bundle(signed, pub, now="2027-02-01T00:00:00Z")
    warn_bundle = bundle.model_copy(update={"offline_mode": "warn"})
    _, _, w = verify_bundle(sign_bundle(warn_bundle, priv), pub, now="2027-02-01T00:00:00Z")
    assert len(w) == 1 and "expired" in w[0]


def test_bundle_strict_merge_validate_verify_and_cache_integrity(tmp_path: Path) -> None:
    """P1 criteria: weakening fails validation; verifier applies bundle & logs bundle_sha256."""
    repo = _make_verifiable_repo(tmp_path)
    priv, pub = generate_keypair()
    pub_file = tmp_path / "org.pub"
    pub_file.write_bytes(pub)

    # Bundle 1: strict bundle that the repo VIOLATES (requires cost_usd <= 2.0 and role=security).
    strict_bundle = GovernanceBundle(
        version="1.0",
        expires_at="2027-01-01T00:00:00Z",
        key_id="org-1",
        budget_ceilings=BudgetCeilings(max_cost_usd=2.0),
        capability_requirements={
            "implementation": CapabilityRequirement(
                required_mode="delegate",
                min_gate_type="human",
                min_gate_role="security",
            )
        },
        denied_domains=["evil.example"],
    )
    strict_path = tmp_path / "strict-bundle.json"
    strict_path.write_text(sign_bundle(strict_bundle, priv).model_dump_json(), encoding="utf-8")

    manifest = load_manifest(repo / "asac.yaml")
    merged = merge_strict(strict_bundle, manifest, sandbox_domains=["evil.example"])
    assert not merged.ok
    msgs = [v.message for v in merged.violations]
    assert any("cost budget" in m for m in msgs)
    assert any("security" in m for m in msgs)
    assert any("evil.example" in m for m in msgs)

    # CLI `asac validate --bundle` refuses the weakened project with exit 1 (ASAC029).
    cli = CliRunner()
    bad_val = cli.invoke(
        cli_app,
        [
            "validate",
            "-f",
            str(repo / "asac.yaml"),
            "--bundle",
            str(strict_path),
            "--pubkey",
            str(pub_file),
        ],
    )
    assert bad_val.exit_code == 1 and "ASAC029" in bad_val.output

    # Bundle 2: compliant bundle with a mandatory hook checking `LICENSE` or `SPEC.md`.
    ok_bundle = GovernanceBundle(
        version="1.1",
        expires_at="2027-01-01T00:00:00Z",
        key_id="org-1",
        budget_ceilings=BudgetCeilings(max_cost_usd=10.0),
        mandatory_hooks={
            "org-no-todo": BundleHookSpec(
                attach="post_step",
                script="#!/bin/sh\n! grep -rn 'FORBIDDEN_TOKEN' app/\n",
                on_fail="block",
            )
        },
        capability_requirements={
            "implementation": CapabilityRequirement(required_mode="delegate", min_gate_type="human")
        },
    )
    signed_ok = sign_bundle(ok_bundle, priv)
    ok_path = tmp_path / "ok-bundle.json"
    ok_path.write_text(signed_ok.model_dump_json(), encoding="utf-8")

    ok_val = cli.invoke(
        cli_app,
        [
            "validate",
            "-f",
            str(repo / "asac.yaml"),
            "--bundle",
            str(ok_path),
            "--pubkey",
            str(pub_file),
        ],
    )
    assert ok_val.exit_code == 0, ok_val.output

    # Clean branch passes `asac verify --bundle` and records bundle_sha256.
    _git(repo, "checkout", "-q", "-b", "asac/bundled-ok", "main")
    (repo / "SPEC.md").write_text("# Spec\n")
    _git(repo, "add", "SPEC.md")
    _git(repo, "commit", "-q", "-m", "asac: requirements (run b1)")
    (repo / "app" / "calc.py").write_text("def double(n): return n * 2\n")
    _git(repo, "add", "app/calc.py")
    _git(repo, "commit", "-q", "-m", "asac: development (run b1)")
    ver_ok = verify_ref(
        repo, "asac/bundled-ok", protected_ref="main", bundle_path=ok_path, pubkey_path=pub_file
    )
    assert ver_ok.verified is True and ver_ok.bundle_sha256 == signed_ok.sha256

    # Branch violating the mandatory bundle hook (`FORBIDDEN_TOKEN`) fails `asac verify --bundle`!
    _git(repo, "checkout", "-q", "-b", "asac/bundled-bad", "main")
    (repo / "SPEC.md").write_text("# Spec\n")
    _git(repo, "add", "SPEC.md")
    _git(repo, "commit", "-q", "-m", "asac: requirements (run b2)")
    (repo / "app" / "calc.py").write_text("# FORBIDDEN_TOKEN\ndef double(n): return n * 2\n")
    _git(repo, "add", "app/calc.py")
    _git(repo, "commit", "-q", "-m", "asac: development (run b2)")
    ver_bad = verify_ref(
        repo, "asac/bundled-bad", protected_ref="main", bundle_path=ok_path, pubkey_path=pub_file
    )
    assert ver_bad.verified is False and ver_bad.exit_code == 3
    assert any("org-no-todo" in f for f in ver_bad.steps[1].failures)

    # Bundle cache + integrity: tampering with cached bundle is detected by integrity.snapshot!
    cache_dir = tmp_path / "bundle-cache"
    cached_file, sha = cache_bundle(cache_dir, signed_ok, pub, now="2026-12-09T10:00:00Z")
    assert sha == signed_ok.sha256
    loaded, loaded_sha, _ = load_cached_bundle(cache_dir, pub, now="2026-12-09T10:00:00Z")
    assert loaded.version == "1.1" and loaded_sha == sha

    before = snapshot(repo, cache_dir)
    cached_file.write_text('{"tampered": true}\n', encoding="utf-8")
    touched = changed(before, snapshot(repo, cache_dir))
    assert "bundle-cache/bundle.json" in touched
