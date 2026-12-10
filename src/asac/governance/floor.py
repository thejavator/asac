"""Organisation governance floor, project gate profile and context escalation (invariant G11).

``effective strictness = max(org_floor, project_profile, run_context)``

A project can tighten a gate (e.g. ``auto`` -> ``approval_required`` -> ``disabled``, lower diff
ceiling, extra sensitive paths) but can never weaken the organisation floor.
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from typing import Any, Literal, cast

GateMode = Literal["auto", "approval_required", "disabled"]
GATE_MODES: frozenset[str] = frozenset({"auto", "approval_required", "disabled"})
_RANK: dict[GateMode, int] = {"auto": 0, "approval_required": 1, "disabled": 2}

DEFAULT_MANDATORY_GATES: frozenset[str] = frozenset({"pr_merge"})
DEFAULT_SENSITIVE_PATHS: tuple[str, ...] = ("deploy/", "auth/", "policy/", "**/migrations/**")
DEFAULT_MAX_AUTO_DIFF_LINES = 400
DEFAULT_APPROVAL_TTL_SECONDS = 24 * 3600


class GovernanceError(Exception):
    """Invalid floor or profile, or an attempt to weaken the organisation floor."""


def stricter(a: GateMode, b: GateMode) -> GateMode:
    return a if _RANK[a] >= _RANK[b] else b


@dataclass(frozen=True)
class OrgFloor:
    """Organisation-level non-relaxable governance floor (scoped by ``tenant_id``)."""

    tenant_id: str = "default"
    mandatory_gates: frozenset[str] = DEFAULT_MANDATORY_GATES
    sensitive_paths: tuple[str, ...] = DEFAULT_SENSITIVE_PATHS
    max_auto_diff_lines: int = DEFAULT_MAX_AUTO_DIFF_LINES
    four_eyes_default: bool = False
    approval_ttl_seconds: int = DEFAULT_APPROVAL_TTL_SECONDS

    def to_dict(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "mandatory_gates": sorted(self.mandatory_gates),
            "sensitive_paths": list(self.sensitive_paths),
            "max_auto_diff_lines": self.max_auto_diff_lines,
            "four_eyes_default": self.four_eyes_default,
            "approval_ttl_seconds": self.approval_ttl_seconds,
        }

    @staticmethod
    def from_dict(data: dict[str, Any]) -> OrgFloor:
        mandatory = frozenset(
            str(x).strip() for x in (data.get("mandatory_gates") or []) if str(x).strip()
        )
        sensitive = tuple(
            str(x).strip() for x in (data.get("sensitive_paths") or []) if str(x).strip()
        )
        max_lines = int(data.get("max_auto_diff_lines", DEFAULT_MAX_AUTO_DIFF_LINES))
        ttl = int(data.get("approval_ttl_seconds", DEFAULT_APPROVAL_TTL_SECONDS))
        if max_lines < 0:
            raise GovernanceError("max_auto_diff_lines must be >= 0")
        if ttl < 60:
            raise GovernanceError("approval_ttl_seconds must be >= 60")
        return OrgFloor(
            tenant_id=str(data.get("tenant_id", "default")).strip() or "default",
            mandatory_gates=mandatory,
            sensitive_paths=sensitive,
            max_auto_diff_lines=max_lines,
            four_eyes_default=bool(data.get("four_eyes_default", False)),
            approval_ttl_seconds=ttl,
        )


@dataclass(frozen=True)
class ProjectGateProfile:
    """Per-project gate preferences. Can only tighten the organisation floor (G11)."""

    modes: dict[str, GateMode] = field(default_factory=dict)
    four_eyes: bool = False
    max_auto_diff_lines: int | None = None
    extra_sensitive_paths: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "modes": dict(self.modes),
            "four_eyes": self.four_eyes,
            "max_auto_diff_lines": self.max_auto_diff_lines,
            "extra_sensitive_paths": list(self.extra_sensitive_paths),
        }

    @staticmethod
    def from_dict(data: dict[str, Any]) -> ProjectGateProfile:
        raw_modes = data.get("modes") or {}
        if not isinstance(raw_modes, dict):
            raise GovernanceError("modes must be a mapping of transition -> mode")
        modes: dict[str, GateMode] = {}
        for k, v in raw_modes.items():
            s = str(v)
            if s not in GATE_MODES:
                raise GovernanceError(f"invalid gate mode {s!r} for '{k}'")
            modes[str(k)] = cast(GateMode, s)
        raw_max = data.get("max_auto_diff_lines")
        max_lines = int(raw_max) if raw_max is not None else None
        if max_lines is not None and max_lines < 0:
            raise GovernanceError("max_auto_diff_lines must be >= 0")
        extra = tuple(
            str(x).strip() for x in (data.get("extra_sensitive_paths") or []) if str(x).strip()
        )
        return ProjectGateProfile(
            modes=modes,
            four_eyes=bool(data.get("four_eyes", False)),
            max_auto_diff_lines=max_lines,
            extra_sensitive_paths=extra,
        )


@dataclass(frozen=True)
class RunContext:
    """Observed run diff properties used for context-driven escalation."""

    changed_paths: tuple[str, ...] = ()
    diff_lines: int = 0


@dataclass(frozen=True)
class EffectiveGate:
    """Computed gate strictness and human-readable reasons explaining every escalation."""

    transition: str
    mode: GateMode
    reasons: tuple[str, ...]
    four_eyes: bool


def matches_sensitive_path(path: str, pattern: str) -> bool:
    """Match a repository-relative path against a directory prefix or glob pattern."""
    norm_path = path.lstrip("./").replace("\\", "/")
    norm_pat = pattern.lstrip("./").replace("\\", "/")
    if not norm_pat:
        return False
    if norm_pat.endswith("/"):
        return norm_path.startswith(norm_pat) or f"/{norm_pat}" in f"/{norm_path}"
    if fnmatch.fnmatch(norm_path, norm_pat):
        return True
    if norm_pat.startswith("**/"):
        tail = norm_pat[3:]
        return fnmatch.fnmatch(norm_path, tail) or any(
            fnmatch.fnmatch("/".join(norm_path.split("/")[i:]), tail)
            for i in range(len(norm_path.split("/")))
        )
    return False


def validate_project_profile(floor: OrgFloor, profile: ProjectGateProfile) -> list[str]:
    """Return violations when a project profile attempts to relax the organisation floor (G11)."""
    violations: list[str] = []
    for transition, mode in profile.modes.items():
        if transition in floor.mandatory_gates and mode == "auto":
            violations.append(
                f"transition '{transition}' is mandatory in the organisation floor "
                "and cannot be set to 'auto'"
            )
    if (
        profile.max_auto_diff_lines is not None
        and profile.max_auto_diff_lines > floor.max_auto_diff_lines
    ):
        violations.append(
            f"max_auto_diff_lines ({profile.max_auto_diff_lines}) exceeds "
            f"the organisation floor ({floor.max_auto_diff_lines})"
        )
    if floor.four_eyes_default and not profile.four_eyes:
        # Four-eyes enforced at org level is always active; setting false does not relax it,
        # which is surfaced as effective four_eyes=True rather than blocking unrelated edits.
        pass
    return violations


def effective_mode(
    transition: str,
    floor: OrgFloor,
    profile: ProjectGateProfile | None = None,
    context: RunContext | None = None,
) -> EffectiveGate:
    """Compute ``max(org_floor, project_profile, run_context)`` with explicit reasons."""
    reasons: list[str] = []
    mode: GateMode = "auto"

    if transition in floor.mandatory_gates:
        mode = stricter(mode, "approval_required")
        reasons.append(f"org floor mandatory gate: {transition}")

    if profile is not None and transition in profile.modes:
        proj_mode = profile.modes[transition]
        if _RANK[proj_mode] > _RANK[mode]:
            mode = proj_mode
            reasons.append(f"project profile sets '{transition}' to {proj_mode}")
        elif _RANK[proj_mode] < _RANK[mode]:
            reasons.append(f"project profile requested {proj_mode}, overridden by org floor")

    all_sensitive = floor.sensitive_paths + (
        profile.extra_sensitive_paths if profile is not None else ()
    )
    diff_ceiling = floor.max_auto_diff_lines
    if profile is not None and profile.max_auto_diff_lines is not None:
        diff_ceiling = min(diff_ceiling, profile.max_auto_diff_lines)

    if context is not None and mode == "auto":
        for path in context.changed_paths:
            for pat in all_sensitive:
                if matches_sensitive_path(path, pat):
                    mode = stricter(mode, "approval_required")
                    reasons.append(f"sensitive path '{path}' matched '{pat}'")
                    break
            if mode != "auto":
                break
        if context.diff_lines > diff_ceiling:
            mode = stricter(mode, "approval_required")
            reasons.append(f"diff size {context.diff_lines} lines exceeds ceiling {diff_ceiling}")

    four_eyes = floor.four_eyes_default or (profile.four_eyes if profile is not None else False)
    if not reasons:
        reasons.append("allowed by org floor and project profile")
    return EffectiveGate(
        transition=transition, mode=mode, reasons=tuple(reasons), four_eyes=four_eyes
    )
