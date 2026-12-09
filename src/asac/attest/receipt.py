"""Signed verification receipts and in-toto v1 / DSSE attestations (V5).

Implements ``portail-entreprise.md`` § 10.1–10.2 and § 13 (V5):
- Standard in-toto v1 Statement (``_type``, ``subject``, ``predicateType``, ``predicate``).
- DSSE v1 PAE (Pre-Authentication Encoding) signed with Ed25519.
- Enforces P8: an ``automated`` gate receipt is rejected unless every listed evidence item
  was replayed by the central verifier (``replayed=True``).
- Anchors the V4 ``trace_head`` hash so any later rewrite of local audit history is detected.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from typing import Any, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import BaseModel, ConfigDict, Field

from asac.engine.verify import VerifyReport

IN_TOTO_STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
ASAC_PREDICATE_TYPE = "https://asac.dev/attestations/verification/v1"
DSSE_PAYLOAD_TYPE = "application/vnd.in-toto+json"


class AttestationError(Exception):
    """Raised when an attestation cannot be parsed, signed, or verified."""


class Subject(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    digest: dict[str, str]


class ControlRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: str
    hook: str
    moment: str
    exit_code: int
    ok: bool


class ActionBinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["spec", "merge", "commit", "deploy"]
    digest: str
    of: dict[str, Any] = Field(default_factory=dict)


class DecisionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gate: str
    mode: Literal["auto", "approval_required", "disabled"] = "approval_required"
    mode_cause: str = "project_profile"
    role: str | None = None
    approver: str | None = None
    decided_at: str | None = None
    expires_at: str | None = None


class ReplayedEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str
    replayed: bool = False


class AutomatedSatisfaction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy: str
    evidence: list[ReplayedEvidence] = Field(default_factory=list)


class VerificationPredicate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: str = "default"
    project_id: str
    run_id: str | None = None
    pipeline: str
    commit_sha: str
    rules_sha: str
    bundle_sha256: str | None = None
    verified_by: str = "asac-verifier@ci"
    verified_at: str
    verified: bool
    controls: list[ControlRecord] = Field(default_factory=list)
    failures: list[str] = Field(default_factory=list)
    action: ActionBinding | None = None
    decision: DecisionRecord | None = None
    satisfied_by: AutomatedSatisfaction | None = None
    trace_head: str | None = None


class InTotoStatement(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    type_: str = Field(default=IN_TOTO_STATEMENT_TYPE, alias="_type")
    subject: list[Subject]
    predicateType: str = ASAC_PREDICATE_TYPE
    predicate: VerificationPredicate


class DsseSignature(BaseModel):
    model_config = ConfigDict(extra="forbid")

    keyid: str
    alg: Literal["Ed25519"] = "Ed25519"
    sig: str


class SignedAttestation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payloadType: str = DSSE_PAYLOAD_TYPE
    payload: str  # base64-encoded canonical JSON of InTotoStatement
    signatures: list[DsseSignature]


def _dsse_pae(payload_type: str, payload: bytes) -> bytes:
    """DSSE v1 Pre-Authentication Encoding."""
    pt = payload_type.encode("utf-8")
    return (
        b"DSSEv1 "
        + str(len(pt)).encode()
        + b" "
        + pt
        + b" "
        + str(len(payload)).encode()
        + b" "
        + payload
    )


def build_statement_from_report(
    report: VerifyReport,
    *,
    project_id: str,
    tenant_id: str = "default",
    verified_by: str = "asac-verifier@ci",
    verified_at: str | None = None,
    action: ActionBinding | None = None,
    decision: DecisionRecord | None = None,
    satisfied_by: AutomatedSatisfaction | None = None,
    trace_head: str | None = None,
) -> InTotoStatement:
    """Create an in-toto v1 Statement from a ``VerifyReport``."""
    controls = [
        ControlRecord(
            step_id=step.step_id,
            hook=h.name,
            moment=h.moment,
            exit_code=0 if h.passed else 1,
            ok=h.passed,
        )
        for step in report.steps
        for h in step.hooks
    ]
    all_failures = list(report.failures)
    for step in report.steps:
        all_failures.extend(f"{step.step_id}: {f}" for f in step.failures)

    predicate = VerificationPredicate(
        tenant_id=tenant_id,
        project_id=project_id,
        run_id=report.run_id,
        pipeline=report.pipeline,
        commit_sha=report.target_sha,
        rules_sha=report.rules_sha,
        bundle_sha256=report.bundle_sha256,
        verified_by=verified_by,
        verified_at=verified_at or datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        verified=report.verified,
        controls=controls,
        failures=all_failures,
        action=action,
        decision=decision,
        satisfied_by=satisfied_by,
        trace_head=trace_head,
    )
    return InTotoStatement(
        subject=[Subject(name=project_id, digest={"gitCommit": report.target_sha})],
        predicate=predicate,
    )


def sign_attestation(
    statement: InTotoStatement,
    private_key_pem: bytes,
    *,
    key_id: str = "org-default",
) -> SignedAttestation:
    """Sign an in-toto v1 Statement in a DSSE v1 envelope with Ed25519."""
    key = serialization.load_pem_private_key(private_key_pem, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise AttestationError("signing key must be an Ed25519 private key")
    payload_bytes = statement.model_dump_json(by_alias=True).encode("utf-8")
    pae = _dsse_pae(DSSE_PAYLOAD_TYPE, payload_bytes)
    sig_b64 = base64.b64encode(key.sign(pae)).decode("ascii")
    return SignedAttestation(
        payloadType=DSSE_PAYLOAD_TYPE,
        payload=base64.b64encode(payload_bytes).decode("ascii"),
        signatures=[DsseSignature(keyid=key_id, sig=sig_b64)],
    )


def verify_attestation(
    envelope: SignedAttestation,
    public_key_pem: bytes,
    *,
    expected_sha: str | None = None,
    expected_bundle_sha: str | None = None,
    expected_trace_head: str | None = None,
    require_verified: bool = True,
) -> InTotoStatement:
    """Verify DSSE Ed25519 signature, in-toto statement, and governance invariants (V5 / P8)."""
    if envelope.payloadType != DSSE_PAYLOAD_TYPE:
        raise AttestationError(f"unsupported DSSE payloadType: {envelope.payloadType!r}")
    if not envelope.signatures:
        raise AttestationError("attestation envelope has no signatures")

    pub = serialization.load_pem_public_key(public_key_pem)
    if not isinstance(pub, Ed25519PublicKey):
        raise AttestationError("verification key must be an Ed25519 public key")

    try:
        payload_bytes = base64.b64decode(envelope.payload, validate=True)
    except Exception as exc:
        raise AttestationError(f"invalid base64 payload: {exc}") from exc

    pae = _dsse_pae(envelope.payloadType, payload_bytes)
    verified_sig = False
    for s in envelope.signatures:
        try:
            sig_bytes = base64.b64decode(s.sig, validate=True)
            pub.verify(sig_bytes, pae)
            verified_sig = True
            break
        except (InvalidSignature, ValueError):
            continue
    if not verified_sig:
        raise AttestationError("attestation Ed25519 signature verification failed")

    try:
        stmt = InTotoStatement.model_validate_json(payload_bytes)
    except Exception as exc:
        raise AttestationError(f"invalid in-toto statement payload: {exc}") from exc

    if stmt.type_ != IN_TOTO_STATEMENT_TYPE or stmt.predicateType != ASAC_PREDICATE_TYPE:
        raise AttestationError("unexpected in-toto statement or predicate type")

    pred = stmt.predicate
    if require_verified and not pred.verified:
        raise AttestationError("attestation records a failed verification verdict")
    if expected_sha is not None and pred.commit_sha != expected_sha:
        raise AttestationError(
            f"attestation commit_sha {pred.commit_sha} does not match expected {expected_sha}"
        )
    if expected_bundle_sha is not None and pred.bundle_sha256 != expected_bundle_sha:
        raise AttestationError(
            f"attestation bundle_sha256 {pred.bundle_sha256!r} != expected {expected_bundle_sha!r}"
        )
    if expected_trace_head is not None and pred.trace_head != expected_trace_head:
        raise AttestationError(
            f"attestation trace_head {pred.trace_head!r} != expected {expected_trace_head!r}"
        )

    # P8: an automated gate receipt is valid only if ALL satisfying evidence was replayed centrally.
    if pred.satisfied_by is not None:
        if not pred.satisfied_by.evidence:
            raise AttestationError("automated gate receipt lists no replayed evidence (P8)")
        not_replayed = [e.type for e in pred.satisfied_by.evidence if not e.replayed]
        if not_replayed:
            raise AttestationError(
                f"automated gate receipt has non-replayed evidence (P8): {', '.join(not_replayed)}"
            )
        if pred.decision is not None and pred.decision.approver is not None:
            raise AttestationError("automated gate receipt must not carry a human approver")

    return stmt
