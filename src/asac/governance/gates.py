"""Automated gate evaluation and separation-of-duties / service-account checks (G6, G11, G12)."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Literal

from asac.governance.floor import OrgFloor, ProjectGateProfile, RunContext, effective_mode

SERVICE_ROLES: frozenset[str] = frozenset({"service", "service_account", "automation", "bot"})
SERVICE_PREFIXES: tuple[str, ...] = (
    "svc:",
    "svc-",
    "service:",
    "service-",
    "bot:",
    "automation:",
    "policy:",
)


def _normalize_identity(actor: str) -> str:
    """Extract canonical identity (e.g. ``'Alice (alice-sub)'`` -> ``'alice-sub'``)."""
    text = actor.strip()
    if text.endswith(")") and "(" in text:
        inner = text[text.rfind("(") + 1 : -1].strip()
        if inner:
            return inner.lower()
    return text.lower()


def is_service_actor(
    actor: str,
    roles: Collection[str] = (),
    *,
    actor_type: str = "human",
) -> bool:
    """True when the caller is a service account, automation, bot or policy actor (G12)."""
    if actor_type.strip().lower() != "human":
        return True
    if any(r.strip().lower() in SERVICE_ROLES for r in roles):
        return True
    low = actor.strip().lower()
    norm = _normalize_identity(actor)
    return low.startswith(SERVICE_PREFIXES) or norm.startswith(SERVICE_PREFIXES)


def check_human_decision(
    actor: str,
    roles: Collection[str],
    *,
    actor_type: str = "human",
    run_initiator: str | None = None,
    step_producer: str | None = None,
    four_eyes: bool = False,
) -> tuple[bool, str | None]:
    """Enforce G12 (no service accounts on human gates) and G6 (separation of duties)."""
    if is_service_actor(actor, roles, actor_type=actor_type):
        return False, "service accounts cannot decide human gates (G12)"
    actor_id = _normalize_identity(actor)
    if step_producer and _normalize_identity(step_producer) == actor_id:
        return False, "separation of duties: author cannot approve their own work (G6)"
    if four_eyes and run_initiator and _normalize_identity(run_initiator) == actor_id:
        return (
            False,
            "separation of duties: run initiator cannot approve this gate (four-eyes)",
        )
    return True, None


AutoOutcome = Literal["approved", "escalate_human", "disabled"]


@dataclass(frozen=True)
class AutoGateResult:
    """Decision of an ``automated`` gate (MOTEUR § 7.5c)."""

    outcome: AutoOutcome
    reasons: tuple[str, ...]
    actor: str = ""
    evidence: tuple[str, ...] = ()


def evaluate_automated_gate(
    *,
    transition: str,
    required_evidence: tuple[str, ...],
    present_evidence: set[str],
    policy_name: str,
    floor: OrgFloor,
    profile: ProjectGateProfile | None = None,
    context: RunContext | None = None,
) -> AutoGateResult:
    """Evaluate an ``automated`` gate.

    - Never silently skips a gate: approval carries ``actor="policy:<name>"`` and evidence list.
    - Respects ``effective_mode(floor, profile, context)``: mandatory or context-escalated gates
      require a human (``escalate_human``); ``disabled`` blocks the transition.
    - Missing required evidence never fails silently: escalates to human (G4).
    """
    eff = effective_mode(transition, floor, profile, context)
    if eff.mode == "disabled":
        return AutoGateResult(outcome="disabled", reasons=eff.reasons)
    if eff.mode == "approval_required":
        return AutoGateResult(outcome="escalate_human", reasons=eff.reasons)
    missing = sorted(e for e in required_evidence if e not in present_evidence)
    if missing:
        return AutoGateResult(
            outcome="escalate_human",
            reasons=(f"missing required evidence for automated gate: {', '.join(missing)}",),
        )
    return AutoGateResult(
        outcome="approved",
        reasons=eff.reasons,
        actor=f"policy:{policy_name}",
        evidence=tuple(sorted(required_evidence)),
    )
