"""Platform-verified typed evidence payloads (MOTEUR § 12.5, P1 & P2).

Invariants (D23, D24, D21):
- Self-declared evidence never feeds a Rego policy: only ``assurance == "verified"`` payloads
  computed or re-verified by the platform enter policy inputs (filling ``findings_count`` etc.).
- ``review_tally`` requires an independent review context (never the producer's own context).
- ``plan_diff_match`` is deterministically ``verified`` only when ``PLAN.md`` declares a
  structured list of planned files; otherwise it degrades to ``declared``.
- Review policy path is declared (default ``REVIEW.md``), never hardcoded to one harness.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Assurance = Literal["verified", "declared"]
DEFAULT_REVIEW_POLICY = "REVIEW.md"


class EvidencePayloadError(Exception):
    """Invalid or missing typed evidence artifact."""


class _TypedPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class IntentDocPayload(_TypedPayload):
    kind: Literal["intent_doc"] = "intent_doc"
    path: str
    sha256: str
    title: str
    goals: list[str] = Field(default_factory=list)
    assurance: Assurance = "verified"


class SpecDocPayload(_TypedPayload):
    kind: Literal["spec_doc"] = "spec_doc"
    path: str
    sha256: str
    title: str
    acceptance_criteria: list[str] = Field(default_factory=list)
    flagged_concerns: list[str] = Field(default_factory=list)
    assurance: Assurance = "verified"


class PlanDocPayload(_TypedPayload):
    kind: Literal["plan_doc"] = "plan_doc"
    path: str
    sha256: str
    title: str
    planned_files: list[str] = Field(default_factory=list)
    assurance: Assurance = "verified"


class PlanDiffMatchPayload(_TypedPayload):
    kind: Literal["plan_diff_match"] = "plan_diff_match"
    planned_files: list[str] = Field(default_factory=list)
    actual_files: list[str] = Field(default_factory=list)
    unplanned_files: list[str] = Field(default_factory=list)
    missing_files: list[str] = Field(default_factory=list)
    matched: bool
    assurance: Assurance


class ReviewPassCounts(_TypedPayload):
    bugs: int = Field(default=0, ge=0)
    security: int = Field(default=0, ge=0)
    compliance: int = Field(default=0, ge=0)


class ReviewTallyPayload(_TypedPayload):
    kind: Literal["review_tally"] = "review_tally"
    important_count: int = Field(ge=0)
    nit_count: int = Field(ge=0)
    by_pass: ReviewPassCounts = Field(default_factory=ReviewPassCounts)
    review_policy_path: str = DEFAULT_REVIEW_POLICY
    independent_context: bool = True
    assurance: Assurance = "verified"


class EvalPassRatePayload(_TypedPayload):
    kind: Literal["eval_pass_rate"] = "eval_pass_rate"
    total: int = Field(ge=0)
    passed: int = Field(ge=0)
    failed: int = Field(ge=0)
    pass_rate: float = Field(ge=0.0, le=1.0)
    baseline_pass_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    delta: float | None = None
    cost_usd: float = Field(default=0.0, ge=0.0)
    duration_seconds: float = Field(default=0.0, ge=0.0)
    assurance: Assurance = "verified"


TypedEvidence = (
    IntentDocPayload
    | SpecDocPayload
    | PlanDocPayload
    | PlanDiffMatchPayload
    | ReviewTallyPayload
    | EvalPassRatePayload
)

_PAYLOAD_MODELS: dict[str, type[_TypedPayload]] = {
    "intent_doc": IntentDocPayload,
    "spec_doc": SpecDocPayload,
    "plan_doc": PlanDocPayload,
    "plan_diff_match": PlanDiffMatchPayload,
    "review_tally": ReviewTallyPayload,
    "eval_pass_rate": EvalPassRatePayload,
}


def validate_evidence_payload(evidence_type: str, data: Mapping[str, Any]) -> _TypedPayload:
    """Validate a typed evidence payload against its strict Pydantic schema."""
    model = _PAYLOAD_MODELS.get(evidence_type)
    if model is None:
        raise EvidencePayloadError(f"unknown typed evidence '{evidence_type}'")
    return model.model_validate(dict(data))


# --- Markdown extractors (deterministic, platform-side) -----------------------------------------


def _safe_read(workdir: Path, rel_path: str) -> tuple[str, str]:
    root = workdir.resolve()
    target = (root / rel_path).resolve()
    if not target.is_relative_to(root):
        raise EvidencePayloadError(f"evidence path '{rel_path}' escapes workdir")
    if not target.is_file():
        raise EvidencePayloadError(f"evidence file '{rel_path}' not found")
    raw = target.read_bytes()
    return raw.decode("utf-8"), hashlib.sha256(raw).hexdigest()


def _extract_title(text: str, fallback: str) -> str:
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("# "):
            return s[2:].strip()
    return fallback


def _section_bullets(text: str, heading_keywords: tuple[str, ...]) -> list[str]:
    """Return bullet items under any Markdown H2/H3 heading matching ``heading_keywords``."""
    out: list[str] = []
    active = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            title = stripped.lstrip("#").strip().lower()
            active = any(kw in title for kw in heading_keywords)
            continue
        if active and stripped.startswith(("-", "*")):
            item = stripped[1:].strip()
            if item.startswith(("[ ] ", "[x] ", "[X] ")):
                item = item[4:].strip()
            if item:
                out.append(item)
    return out


_PATH_TOKEN = re.compile(r"`([^`\s]+)`")


def _extract_file_item(bullet: str) -> str:
    m = _PATH_TOKEN.search(bullet)
    token = m.group(1) if m else bullet.split()[0]
    return token.strip().strip(",").lstrip("./")


def verify_intent_doc(workdir: Path, rel_path: str = "INTENT.md") -> IntentDocPayload:
    text, digest = _safe_read(workdir, rel_path)
    return IntentDocPayload(
        path=rel_path,
        sha256=digest,
        title=_extract_title(text, rel_path),
        goals=_section_bullets(text, ("goal", "objectif", "why", "pourquoi")),
        assurance="verified",
    )


def verify_spec_doc(workdir: Path, rel_path: str = "SPEC.md") -> SpecDocPayload:
    text, digest = _safe_read(workdir, rel_path)
    return SpecDocPayload(
        path=rel_path,
        sha256=digest,
        title=_extract_title(text, rel_path),
        acceptance_criteria=_section_bullets(text, ("acceptance", "critère", "criteria")),
        flagged_concerns=_section_bullets(text, ("concern", "risk", "risque", "caveat", "warning")),
        assurance="verified",
    )


def verify_plan_doc(workdir: Path, rel_path: str = "PLAN.md") -> PlanDocPayload:
    text, digest = _safe_read(workdir, rel_path)
    raw_items = _section_bullets(text, ("files", "fichiers", "modified", "modifié"))
    files = sorted({_extract_file_item(item) for item in raw_items if item})
    return PlanDocPayload(
        path=rel_path,
        sha256=digest,
        title=_extract_title(text, rel_path),
        planned_files=files,
        assurance="verified",
    )


def verify_plan_diff_match(
    plan: PlanDocPayload, actual_changed_files: Sequence[str]
) -> PlanDiffMatchPayload:
    """P2: deterministically verified only when ``plan.planned_files`` is structured & non-empty."""
    actual = sorted({p.lstrip("./") for p in actual_changed_files if p.strip()})
    planned = sorted({p.lstrip("./") for p in plan.planned_files if p.strip()})
    if not planned:
        return PlanDiffMatchPayload(
            planned_files=[],
            actual_files=actual,
            unplanned_files=actual,
            missing_files=[],
            matched=False,
            assurance="declared",
        )
    planned_set, actual_set = set(planned), set(actual)
    unplanned = sorted(actual_set - planned_set)
    missing = sorted(planned_set - actual_set)
    return PlanDiffMatchPayload(
        planned_files=planned,
        actual_files=actual,
        unplanned_files=unplanned,
        missing_files=missing,
        matched=not unplanned and not missing,
        assurance="verified",
    )


def tally_review_findings(
    findings: Sequence[Mapping[str, Any]],
    *,
    review_policy_path: str = DEFAULT_REVIEW_POLICY,
    independent_context: bool = True,
) -> ReviewTallyPayload:
    """Recompute review counts on the platform from raw structured findings (D21, D23, D24).

    A review run without an independent context is downgraded to ``declared`` and never feeds
    verified policy inputs.
    """
    important = 0
    nits = 0
    passes = {"bugs": 0, "security": 0, "compliance": 0}
    for f in findings:
        sev = str(f.get("severity", "nit")).strip().lower()
        category = str(f.get("pass") or f.get("category") or "bugs").strip().lower()
        if sev in ("important", "high", "critical", "error", "blocker"):
            important += 1
        else:
            nits += 1
        if category in passes:
            passes[category] += 1
    return ReviewTallyPayload(
        important_count=important,
        nit_count=nits,
        by_pass=ReviewPassCounts(**passes),
        review_policy_path=review_policy_path or DEFAULT_REVIEW_POLICY,
        independent_context=independent_context,
        assurance="verified" if independent_context else "declared",
    )


def policy_inputs_from_evidence(payloads: Sequence[TypedEvidence]) -> dict[str, Any]:
    """Project verified typed evidence into Rego policy inputs (D23: declared never enters)."""
    out: dict[str, Any] = {}
    for p in payloads:
        if p.assurance != "verified":
            continue
        if isinstance(p, ReviewTallyPayload):
            out["findings_count"] = p.important_count + p.nit_count
            out["important_count"] = p.important_count
            out["nit_count"] = p.nit_count
            out["sast_high_count"] = p.by_pass.security
            out["review_by_pass"] = p.by_pass.model_dump()
        elif isinstance(p, EvalPassRatePayload):
            out["eval_pass_rate"] = p.pass_rate
            out["eval_total"] = p.total
            out["eval_failed"] = p.failed
            if p.delta is not None:
                out["eval_delta"] = p.delta
        elif isinstance(p, PlanDiffMatchPayload):
            out["plan_diff_matched"] = p.matched
            out["unplanned_files_count"] = len(p.unplanned_files)
        elif isinstance(p, SpecDocPayload):
            out["flagged_concerns_count"] = len(p.flagged_concerns)
            out["acceptance_criteria_count"] = len(p.acceptance_criteria)
    return out
