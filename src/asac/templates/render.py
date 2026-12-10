"""Shared Golden Path template rendering for CLI (``asac init``) and Web Portal (Parcours D)."""

from __future__ import annotations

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

TEMPLATES: tuple[str, ...] = ("minimal", "feature", "bugfix-tdd")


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
