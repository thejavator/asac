"""Shared Golden Path template rendering for CLI (``asac init``) and Web Portal (Parcours D)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

_STARTER = """asac:
  spec: "0.4"
  workspace: {name}

variables: {{}}
providers: {{}}
capabilities: {{}}
evidenceTypes: {{}}
skills: {{}}
agents: {{}}
pipelines: {{}}
"""

TEMPLATES: tuple[str, ...] = ("minimal", "feature", "bugfix-tdd", "bootstrap", "sdd-feature")


@dataclass(frozen=True)
class TemplateInfo:
    id: str
    name: str
    description: str
    pipelines: tuple[str, ...]
    source: str = "builtin"


TEMPLATE_CATALOG: tuple[TemplateInfo, ...] = (
    TemplateInfo(
        id="feature",
        name="Feature Delivery",
        description="Spec, implementation with tests, and human sign-off gates.",
        pipelines=("feature",),
    ),
    TemplateInfo(
        id="bugfix-tdd",
        name="Bugfix TDD",
        description="Reproduce failing test first, implement fix, and verify.",
        pipelines=("bugfix-tdd",),
    ),
    TemplateInfo(
        id="bootstrap",
        name="Day-0 Architecture & Bootstrap (Day-0 → Day-N)",
        description=(
            "Includes Day-0 bootstrap (ADR + scaffolding + review) plus Day-N feature (SDD) "
            "and bugfix-tdd pipelines ready to run."
        ),
        pipelines=("bootstrap", "feature", "bugfix-tdd"),
    ),
    TemplateInfo(
        id="sdd-feature",
        name="SDD Feature (Grill-Me + TDD Contract)",
        description=(
            "Composable SDD skills (grill-me, write-a-prd, vertical-slice, tdd-contract) "
            "with locked test contract."
        ),
        pipelines=("sdd-feature",),
    ),
    TemplateInfo(
        id="minimal",
        name="Minimal Skeleton",
        description="Blank valid ASAC 0.4 manifest ready for custom pipelines.",
        pipelines=(),
    ),
)


def render_template(template: str, workspace: str) -> dict[str, str]:
    """Return relative path -> rendered text for a shipped Golden Path template."""
    if template not in TEMPLATES:
        raise ValueError(f"unknown template '{template}' ({', '.join(TEMPLATES)})")
    if template == "minimal":
        return {"asac.yaml": _STARTER.format(name=workspace)}
    root = Path(__file__).resolve().parent / template
    return {
        str(f.relative_to(root)): f.read_text(encoding="utf-8").replace("__NAME__", workspace)
        for f in sorted(root.rglob("*"))
        if f.is_file() and f.name != ".DS_Store"
    }
