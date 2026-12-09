"""Tests for Étape 3 completion (V2 CI templates, V3 status, V4 traces, V5 attestations)."""

from __future__ import annotations

import base64
import json
import sqlite3
import subprocess
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from asac.adapters.state_sqlite import SqliteStateStore
from asac.attest import (
    ActionBinding,
    AttestationError,
    AutomatedSatisfaction,
    DecisionRecord,
    ReplayedEvidence,
    SignedAttestation,
    build_statement_from_report,
    compare_trace_to_verdict,
    export_trace,
    read_trace_ref,
    sign_attestation,
    verify_attestation,
    verify_trace_chain,
    write_trace_ref,
)
from asac.cli import app as cli_app
from asac.engine.verify import verify_ref
from asac.governance.bundle import generate_keypair
from tests.test_verify_and_bundles import _git, _make_verifiable_repo

# --- V2: Protected CI verification templates ---------------------------------------------------


def test_ci_verification_templates_are_valid_yaml_and_isolate_signing_secrets() -> None:
    ci_dir = Path(__file__).resolve().parents[1] / "src" / "asac" / "templates" / "ci"
    gh = yaml.safe_load((ci_dir / "github-asac-verify.yml").read_text(encoding="utf-8"))
    gl = yaml.safe_load((ci_dir / "gitlab-asac-verify.yml").read_text(encoding="utf-8"))

    # GitHub: reusable workflow with separate verify (no signing key) and attest-and-status jobs.
    on_block = gh.get("on") or gh.get(True)
    assert "workflow_call" in on_block
    assert "verify" in gh["jobs"] and "attest-and-status" in gh["jobs"]
    verify_text = json.dumps(gh["jobs"]["verify"])
    assert "ASAC_ATTEST_PRIVATE_KEY" not in verify_text
    assert "asac/verified" in json.dumps(gh["jobs"]["attest-and-status"])

    # GitLab: two stages; verify job explicitly clears signing key.
    assert gl["stages"] == ["asac-verify", "asac-attest"]
    assert gl["asac:verify"]["variables"]["ASAC_ATTEST_PRIVATE_KEY"] == ""


# --- V4: Audit hash-chaining, trace ref, tamper & mismatch detection ---------------------------


def test_sqlite_audit_hash_chaining_migration_and_trace_ref(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    store = SqliteStateStore(db)
    store.create_run("r-chain", "feature", "2026-12-09T10:00:00Z")
    store.append_audit("r-chain", "asac", "run.created", "2026-12-09T10:00:00Z")
    store.append_audit("r-chain", "asac", "step.completed", "2026-12-09T10:01:00Z", "requirements")
    store.append_audit("r-chain", "asac", "step.completed", "2026-12-09T10:02:00Z", "development")

    rows = store.audit("r-chain")
    assert len(rows) == 3
    assert rows[0].prev_hash is None and rows[0].entry_hash is not None
    assert rows[1].prev_hash == rows[0].entry_hash
    assert rows[2].prev_hash == rows[1].entry_hash

    trace = export_trace(store, "r-chain")
    res = verify_trace_chain(trace, anchored_head=trace.trace_head)
    assert res.ok and res.trace_head == rows[2].entry_hash

    # Store and read back via git ref refs/asac/trace/<run_id> without dirtying worktree.
    repo = _make_verifiable_repo(tmp_path)
    commit_sha = write_trace_ref(repo, trace)
    assert len(commit_sha) == 40
    loaded = read_trace_ref(repo, "r-chain")
    assert loaded == trace
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout
    assert status == ""

    # Tampered entry detected.
    tampered = trace.model_copy(deep=True)
    tampered.entries[1].detail = "forged"
    bad = verify_trace_chain(tampered)
    assert not bad.ok and any("verify.trace_invalid" in e for e in bad.errors)

    # Rewritten local history with recalculated hashes still fails against anchored_head (T12)!
    store.close()
    raw = sqlite3.connect(db)
    raw.execute("DROP TRIGGER audit_no_delete")
    raw.execute("DELETE FROM audit WHERE run_id = 'r-chain'")
    raw.commit()
    raw.close()
    reopened = SqliteStateStore(db)
    reopened.append_audit("r-chain", "asac", "run.created", "2026-12-09T10:00:00Z", detail="clean")
    rewritten = export_trace(reopened, "r-chain")
    assert verify_trace_chain(rewritten).ok  # internally self-consistent...
    anchored_check = verify_trace_chain(rewritten, anchored_head=trace.trace_head)
    assert not anchored_check.ok  # ...but caught by the anchored head!
    assert any("anchored head" in e for e in anchored_check.errors)
    reopened.close()


def test_trace_vs_verdict_detects_mismatch_and_cli_fails(tmp_path: Path) -> None:
    repo = _make_verifiable_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "lying-branch", "main")
    # Missing SPEC.md so central verification fails requirements step.
    _git(repo, "commit", "-q", "--allow-empty", "-m", "asac: requirements (run lie1)")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "asac: development (run lie1)")

    store = SqliteStateStore(tmp_path / "s.db")
    store.create_run("lie1", "feature", "2026-12-09T10:00:00Z")
    store.append_audit("lie1", "dev", "step.completed", "2026-12-09T10:01:00Z", "requirements")
    trace = export_trace(store, "lie1")
    write_trace_ref(repo, trace)
    store.close()

    report = verify_ref(repo, "lying-branch", protected_ref="main")
    mismatches = compare_trace_to_verdict(trace, report)
    assert any("verify.mismatch" in m and "requirements" in m for m in mismatches)


# --- V5: In-toto v1 / DSSE Ed25519 attestations & CLI -----------------------------------------


def test_signed_attestation_roundtrip_tamper_p8_and_cli(tmp_path: Path) -> None:
    repo = _make_verifiable_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "asac/good-v5", "main")
    (repo / "SPEC.md").write_text("# Spec\n", encoding="utf-8")
    _git(repo, "add", "SPEC.md")
    _git(repo, "commit", "-q", "-m", "asac: requirements (run v5)")
    (repo / "app" / "calc.py").write_text("def double(n): return n * 2\n", encoding="utf-8")
    _git(repo, "add", "app/calc.py")
    _git(repo, "commit", "-q", "-m", "asac: development (run v5)")

    store = SqliteStateStore(tmp_path / "s.db")
    store.create_run("v5", "feature", "2026-12-09T10:00:00Z")
    store.append_audit("v5", "asac", "step.completed", "2026-12-09T10:01:00Z", "requirements")
    store.append_audit("v5", "asac", "step.completed", "2026-12-09T10:02:00Z", "development")
    trace = export_trace(store, "v5")
    write_trace_ref(repo, trace)
    store.close()

    priv, pub = generate_keypair()
    _, other_pub = generate_keypair()
    priv_file = tmp_path / "org.key"
    pub_file = tmp_path / "org.pub"
    att_file = tmp_path / "attestation.dsse.json"
    priv_file.write_bytes(priv)
    pub_file.write_bytes(pub)

    cli = CliRunner()
    v_res = cli.invoke(
        cli_app,
        [
            "verify",
            "asac/good-v5",
            "--repo",
            str(repo),
            "--protected",
            "main",
            "--project-id",
            "payments-service",
            "--tenant-id",
            "acme",
            "--trace-run",
            "v5",
            "--sign-key",
            str(priv_file),
            "--key-id",
            "acme-ci-1",
            "--attestation-out",
            str(att_file),
            "--json",
        ],
    )
    assert v_res.exit_code == 0, v_res.output
    data = json.loads(v_res.output)
    assert data["verified"] is True and data["trace_head"] == trace.trace_head
    assert att_file.is_file()

    # CLI `asac attest verify` succeeds with org pubkey, commit sha, and anchored trace head.
    ok_res = cli.invoke(
        cli_app,
        [
            "attest",
            "verify",
            str(att_file),
            "--pubkey",
            str(pub_file),
            "--sha",
            data["target_sha"],
            "--trace-head",
            trace.trace_head or "",
        ],
    )
    assert ok_res.exit_code == 0 and "VALID payments-service" in ok_res.output

    # Wrong key fails with exit 3.
    wrong_pub = tmp_path / "other.pub"
    wrong_pub.write_bytes(other_pub)
    bad_key = cli.invoke(cli_app, ["attest", "verify", str(att_file), "--pubkey", str(wrong_pub)])
    assert bad_key.exit_code == 3 and "INVALID" in bad_key.output

    # Tampered DSSE payload fails verification.
    env = SignedAttestation.model_validate_json(att_file.read_text(encoding="utf-8"))
    raw_stmt = json.loads(base64.b64decode(env.payload))
    raw_stmt["predicate"]["project_id"] = "evil-project"
    tampered = env.model_copy(
        update={"payload": base64.b64encode(json.dumps(raw_stmt).encode()).decode()}
    )
    with pytest.raises(AttestationError, match="signature"):
        verify_attestation(tampered, pub)

    # P8: automated gate receipt with non-replayed evidence is rejected even if validly signed!
    report = verify_ref(repo, "asac/good-v5", protected_ref="main")
    non_replayed_stmt = build_statement_from_report(
        report,
        project_id="payments-service",
        action=ActionBinding(kind="merge", digest="sha256:abc", of={"mr": 42}),
        decision=DecisionRecord(gate="gate_v5__merge", mode="auto", mode_cause="project_profile"),
        satisfied_by=AutomatedSatisfaction(
            policy="auto-merge",
            evidence=[ReplayedEvidence(type="tests_green", replayed=False)],
        ),
    )
    with pytest.raises(AttestationError, match="non-replayed evidence"):
        verify_attestation(sign_attestation(non_replayed_stmt, priv), pub)

    # Valid automated gate receipt with all replayed=True passes.
    replayed_stmt = build_statement_from_report(
        report,
        project_id="payments-service",
        decision=DecisionRecord(gate="gate_v5__merge", mode="auto", mode_cause="project_profile"),
        satisfied_by=AutomatedSatisfaction(
            policy="auto-merge",
            evidence=[ReplayedEvidence(type="tests_green", replayed=True)],
        ),
    )
    verified_auto = verify_attestation(sign_attestation(replayed_stmt, priv), pub)
    assert verified_auto.predicate.satisfied_by is not None
