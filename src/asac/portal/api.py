"""JSON API ``/api/v1`` used by the SPA. Same sessions, CSRF and engine checks as the pages.

Errors are RFC 9457 ``application/problem+json``. Lists use opaque cursors. The OpenAPI
document is served at ``/api/v1/openapi.json`` and feeds the generated TypeScript client.
"""

from __future__ import annotations

import base64
import binascii
import csv
import io
import json
import os
import re
import secrets
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal

import yaml
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from asac.adapters.sdd_memory_sqlite import (
    MemoryProposal,
    MemoryScope,
    MemoryStatus,
    SpecMessage,
    SpecQuestion,
    SpecSession,
    SqliteSddMemoryStore,
)
from asac.clock import parse_ts
from asac.engine.apply import Forbidden, decide_gate
from asac.engine.pipeline_edit import (
    DraftConflict,
    has_errors,
    propose,
    refresh,
    unified_diff,
    validate_text,
)
from asac.engine.plan import build_plan, topo_order
from asac.engine.products import (
    Initiative,
    Product,
    ProductError,
    ProductRepo,
    SqliteProductStore,
    check_merge_allowed,
    compute_waves,
    export_product_yaml,
)
from asac.engine.request import RequestError, RunRequestData, from_text
from asac.engine.run_state import RunState
from asac.engine.runtime import recorded_workspace
from asac.engine.sdd_griller import GrillMode, SpecGriller
from asac.governance.floor import (
    GateMode,
    GovernanceError,
    OrgFloor,
    ProjectGateProfile,
    effective_mode,
    validate_project_profile,
)
from asac.governance.gates import is_service_actor
from asac.loader.load import load_manifest
from asac.model import Manifest
from asac.portal.decision import (
    MAX_PREVIEW_BYTES,
    agent_output_for_step,
    changed_files,
    checks_from_audit,
    read_commit_file,
    started_at,
    urgency,
)
from asac.portal.overview import figures_for, unavailable
from asac.ports.admin import PROJECT_ROLES, AdminStore, Mapping
from asac.ports.artifacts import ArtifactError, ArtifactStore
from asac.ports.drafts import Draft, DraftStore
from asac.ports.forge import Forge, ForgeError, Unsupported
from asac.ports.forge import NotFound as ForgeNotFound
from asac.ports.projects import PROJECT_ID, Directory, Project, ProjectError, ProjectRegistry
from asac.ports.state import GateError, NotFound, StateError, StateStore
from asac.ports.tracker import Tracker, TrackerError
from asac.ports.vars import VarsError, VarsStore
from asac.ports.wiki import Wiki, WikiError
from asac.templates.render import TEMPLATE_CATALOG, TEMPLATES, render_template

PROBLEM = "application/problem+json"
ORG_AUDIT_ROLES = frozenset({"auditor", "manager"})
VARS_WRITERS = frozenset({"owner", "admin"})
PIPELINE_EDITORS = frozenset({"owner", "developer", "product_owner", "admin"})
RUN_STARTERS = PIPELINE_EDITORS
PIPELINE_FILE = "asac.yaml"


# --- schemas ----------------------------------------------------------------------------


class Problem(BaseModel):
    type: str = "about:blank"
    title: str
    status: int
    detail: str | None = None


class Persona(BaseModel):
    id: str
    name: str
    roles: list[str]


class LoginOptions(BaseModel):
    mode: Literal["oidc", "dev"]
    personas: list[Persona] = []
    organization: str | None = None


class Me(BaseModel):
    sub: str
    name: str
    roles: list[str]
    csrf: str
    organization: str


class ProjectOut(BaseModel):
    id: str
    name: str
    team: str | None
    repo: str | None
    roles: list[str]
    active_runs: int
    problem_runs: int
    pending_gates: int
    my_pending_gates: int
    error: bool = False
    forge_kind: str | None = None
    forge_repo: str | None = None
    tracker_kind: str | None = None
    cost_usd: float = 0.0
    cost_unknown_runs: int = 0


class DailyCostOut(BaseModel):
    date: str
    cost_usd: float
    runs: int


class ProjectCostOut(BaseModel):
    project_id: str
    name: str
    team: str | None
    cost_usd: float
    tokens: int
    runs: int
    cost_unknown_runs: int
    unavailable: bool = False


class WorkflowCostOut(BaseModel):
    pipeline: str
    runs: int
    cost_usd: float
    avg_cost_usd: float | None
    cost_unknown_runs: int


class CostsOut(BaseModel):
    assurance: Literal["declared", "verified"]
    window: str
    total_cost_usd: float
    total_tokens: int
    total_runs: int
    completed_runs: int
    failed_runs: int
    active_runs: int
    avg_cost_per_run: float | None
    cost_unknown_runs: int
    by_day: list[DailyCostOut]
    by_project: list[ProjectCostOut]
    by_workflow: list[WorkflowCostOut]


class ConnectionSummaryOut(BaseModel):
    kind: Literal["forge", "tracker", "wiki"]
    provider: str | None = None
    target: str | None = None
    url: str | None = None
    probe_key: str | None = None
    secret_ref: str | None = None
    configured: bool = False


class AgentConfigOut(BaseModel):
    name: str
    harness: str
    skill: str
    tools: list[str] = []


class VaultRefOut(BaseModel):
    key: str
    reference: str


class ProjectConfigOut(BaseModel):
    id: str
    name: str
    team: str | None
    repo: str | None
    manifest_path: str
    roles: list[str]
    can_edit_vars: bool
    can_edit_access: bool
    can_edit_pipeline: bool
    connections: list[ConnectionSummaryOut]
    pipelines: list[str]
    agents: list[AgentConfigOut]
    budgets: dict[str, Any] = {}
    vault_refs: list[VaultRefOut] = []
    bootstrap_completed: bool = False


class IntegrationSummaryOut(BaseModel):
    project_id: str
    project_name: str
    kind: Literal["forge", "tracker", "wiki"]
    provider: str | None = None
    target: str | None = None
    url: str | None = None
    configured: bool = False


class WorkspaceAgentOut(BaseModel):
    project_id: str
    project_name: str
    agent: str
    harness: str
    skill: str
    tools: list[str] = []


class WorkspaceVaultRefOut(BaseModel):
    project_id: str
    project_name: str
    key: str
    reference: str


class WorkspaceSummaryOut(BaseModel):
    is_admin: bool
    organization: str
    org_roles: list[str]
    projects_count: int
    integrations: list[IntegrationSummaryOut]
    agents: list[WorkspaceAgentOut]
    vault_refs: list[WorkspaceVaultRefOut]


class TemplateOut(BaseModel):
    id: str
    name: str
    description: str
    pipelines: list[str]
    source: str = "builtin"


class SkillCatalogOut(BaseModel):
    ref: str
    name: str
    kind: str = "skill"
    version: str = "builtin"
    source: str = "builtin"
    description: str = ""
    digest: str | None = None
    verified: bool = True


class RoutingRuleIO(BaseModel):
    step: str = Field(..., min_length=1, max_length=64)
    provider: str = Field(..., min_length=1, max_length=64)
    model: str = Field(..., min_length=1, max_length=128)
    base_url: str | None = Field(default=None, max_length=256)
    max_cost_usd: float | None = Field(default=None, ge=0.0)


class ProjectRoutingIO(BaseModel):
    project_id: str = ""
    critic_distinct: Literal["none", "provider", "model"] = "none"
    llm_proxy_url: str | None = None
    rules: list[RoutingRuleIO] = []


class OnboardIn(BaseModel):
    mode: Literal["create", "import"] = "create"
    id: str = Field(pattern=PROJECT_ID.pattern)
    name: str = Field(min_length=1, max_length=120)
    target_dir: str = Field(default="", max_length=500)
    template: str = "feature"
    execution_mode: Literal["auto", "delegate", "assist"] = "auto"
    team: str | None = Field(default=None, max_length=120)
    repo: str | None = Field(default=None, max_length=500)
    access: list[str] = []


class OnboardOut(BaseModel):
    project: ProjectAdminOut
    status: Literal["active", "imported"]
    files_created: list[str] = []


class MemoryProposalIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=4000)
    scope: MemoryScope = "project"
    category: str = Field(default="convention", max_length=60)
    source_run_id: str | None = None
    source_step: str | None = None
    source_sha: str | None = None
    review_due_at: str | None = None


class MemoryProposalOut(BaseModel):
    memory_id: str
    project_id: str
    scope: MemoryScope
    category: str
    title: str
    body: str
    source_run_id: str | None = None
    source_step: str | None = None
    source_sha: str | None = None
    status: MemoryStatus
    decided_by: str | None = None
    decided_at: str | None = None
    review_due_at: str | None = None
    created_at: str


class SpecCreateIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    request: str = Field(min_length=1, max_length=10000)
    source_ref: str | None = None
    spec_level: int = Field(default=3, ge=1, le=3)
    active_skills: list[str] = ["grill-me", "write-a-prd", "vertical-slice"]


class SpecMessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=10000)
    spec_md: str | None = None
    intent_md: str | None = None
    plan_md: str | None = None


class SpecResolveIn(BaseModel):
    decision: str = Field(min_length=1, max_length=2000)
    continue_grill: bool = False


class SpecEscalateIn(BaseModel):
    target_role: str = Field(default="tech_lead", min_length=1, max_length=60)
    continue_grill: bool = False


class SpecGrillIn(BaseModel):
    mode: GrillMode = "grill"


class SpecDocumentsIn(BaseModel):
    intent_md: str | None = Field(default=None, max_length=65536)
    spec_md: str | None = Field(default=None, max_length=65536)
    plan_md: str | None = Field(default=None, max_length=65536)


class SpecLaunchIn(BaseModel):
    pipeline: str = Field(min_length=1, max_length=80)
    run_id: str | None = None


class SpecMessageOut(BaseModel):
    seq: int
    author: str
    role: str
    content: str
    at: str


class SpecQuestionOut(BaseModel):
    question_id: str
    code: str
    title: str
    body: str
    owner_role: str
    recommendation: str
    status: Literal["open", "escalated", "resolved"]
    decision: str | None = None
    decided_by: str | None = None
    decided_at: str | None = None
    message_seq: int | None = None
    escalated_by: str | None = None


class SpecSessionOut(BaseModel):
    spec_id: str
    project_id: str
    source_ref: str | None = None
    title: str
    spec_level: int
    active_skills: list[str]
    status: Literal["grilling", "needs_dev", "ready", "in_run", "archived"]
    spec_sha256: str | None = None
    intent_md: str
    spec_md: str
    plan_md: str
    run_id: str | None = None
    cost_usd: float = 0.0
    created_by: str
    created_at: str
    updated_at: str


class SpecDetailOut(BaseModel):
    session: SpecSessionOut
    messages: list[SpecMessageOut]
    questions: list[SpecQuestionOut]


class SpecLaunchOut(BaseModel):
    spec: SpecSessionOut
    run_id: str
    pipeline: str


class ProductRepoIO(BaseModel):
    project_id: str
    publishes: list[str] = []
    consumes: list[str] = []
    merge_after: list[str] = []


class ProductIn(BaseModel):
    id: str = Field(pattern=PROJECT_ID.pattern)
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)
    repos: list[ProductRepoIO] = []
    source_mode: Literal["portal", "gitops"] = "portal"


class ProductOut(BaseModel):
    id: str
    name: str
    description: str
    repos: list[ProductRepoIO]
    waves: dict[str, int]
    source_mode: Literal["portal", "gitops"]
    created_at: str


class InitiativeIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    request: str = Field(min_length=1, max_length=10000)
    contract: str = ""


class InitiativeChildOut(BaseModel):
    project_id: str
    run_id: str
    wave: int
    status: str
    pr_url: str | None = None
    merged_sha: str | None = None
    contract_digest_used: str
    can_merge: bool = True
    merge_blockers: list[str] = []


class InitiativeOut(BaseModel):
    initiative_id: str
    product_id: str
    title: str
    request_sha256: str
    contract_digest: str
    status: str
    created_by: str
    created_at: str
    children: list[InitiativeChildOut]


class RecordMergeIn(BaseModel):
    merged_sha: str = Field(min_length=7, max_length=64)
    pr_url: str | None = None


class TakeoverBundleOut(BaseModel):
    run_id: str
    project_id: str
    pipeline: str
    branch: str | None = None
    base_sha: str | None = None
    step_id: str | None = None
    request_title: str = ""
    cli_command: str


class RemoteSubmitIn(BaseModel):
    commit_sha: str = Field(min_length=7, max_length=64)
    step_id: str | None = None
    note: str = Field(default="", max_length=500)


class RemoteSubmitOut(BaseModel):
    run_id: str
    project_id: str
    commit_sha: str
    verification_status: Literal["queued_for_worker_p8"] = "queued_for_worker_p8"


class ProjectFiguresOut(BaseModel):
    """One project's figures. Every number is declared: it comes from the project's own runs."""

    project_id: str
    name: str
    team: str | None
    runs: int
    active: int
    completed: int
    problems: int
    pending_gates: int
    cost_usd: float
    tokens: int
    cost_unknown_runs: int
    integrity_violations: int
    sandbox_denials: int
    hooks_passed: int
    hooks_failed: int
    check_pass_rate: float | None
    unavailable: bool


class OverviewOut(BaseModel):
    """The organisation view. ``assurance`` says how much a number can be trusted."""

    assurance: Literal["declared", "verified"]
    projects: list[ProjectFiguresOut]
    totals: dict[str, float]


class RunOut(BaseModel):
    run_id: str
    pipeline: str
    status: str
    created_at: str
    steps: list[StepOut]


class StepOut(BaseModel):
    id: str
    status: str


class RunPage(BaseModel):
    items: list[RunOut]
    next_cursor: str | None


class EvidenceOut(BaseModel):
    evidence_id: str
    produced_by: str
    approved_by: str | None
    bootstrapped: bool
    at: str


class GateOut(BaseModel):
    gate_id: str
    run_id: str
    step_id: str
    type: str
    role: str | None
    status: str
    requested_at: str
    timeout_at: str | None
    decided_by: str | None
    decided_at: str | None
    comment: str | None
    can_decide: bool
    subject: str | None = None
    action_digest: str | None = None
    expires_at: str | None = None


class CheckOut(BaseModel):
    kind: str  # "hook"
    name: str
    moment: str  # "pre_tool" | "post_step"; empty for an audit that did not record it
    passed: bool
    output: str


class ChangedFileOut(BaseModel):
    path: str
    change: str  # added | modified | deleted | renamed
    mounted: bool = False  # mounted by ASAC for the tool, not written by the agent


class PendingDecision(GateOut):
    kind: Literal["gate", "spec_escalation"] = "gate"
    project_id: str
    project_name: str
    pipeline: str = ""
    run_started_at: str | None = None
    cost_usd: float = 0.0
    urgency: str = "none"  # late | soon | none
    seconds_left: int | None = None  # until the gate is due; negative when late
    checks: list[CheckOut] = []
    files: list[ChangedFileOut] = []  # what the approved commit changed
    agent_output: str | None = None  # latest readable agent report/output for this step
    spec_id: str | None = None
    spec_title: str | None = None
    question_id: str | None = None
    question_code: str | None = None
    question_title: str | None = None
    escalated_by: str | None = None


#: audit actions that mean something went wrong or needs a person (the Errors page)
PROBLEM_ACTIONS = frozenset({
    "gate.denied", "gate.expired", "gate.stale", "cr.merge_conflict", "hook.failed",
    "runner.unavailable", "step.failed", "step.blocked", "step.escalated", "step.retry",
    "run.killed",
})  # fmt: skip


class AuditOut(BaseModel):
    seq: int
    at: str
    run_id: str | None
    step_id: str | None
    actor: str
    action: str
    detail: str


class AuditPage(BaseModel):
    items: list[AuditOut]
    next_cursor: str | None


class TriggerOut(BaseModel):
    provider: str  # jira | github | gitlab
    event: str
    key: str
    label: str  # "PAY-139 in Jira"
    url: str | None  # None when the project has no tracker configured
    title: str | None
    status: str | None


class PageOut(BaseModel):
    id: str
    title: str
    url: str


class ArtifactOut(BaseModel):
    step_id: str
    name: str
    size: int
    sha256: str
    at: str


class DeliverableContentOut(BaseModel):
    name: str
    content: str
    size: int
    truncated: bool = False
    binary: bool = False


class RunFileOut(BaseModel):
    step_id: str
    commit_sha: str
    path: str
    change: str
    mounted: bool = False


class SpendOut(BaseModel):
    tokens: int
    cost_usd: float


class RequestOut(BaseModel):
    source: str
    key: str
    sha256: str
    author: str = ""
    url: str | None = None
    title: str = ""


class ChangeRequestOut(BaseModel):
    id: str
    url: str
    source_branch: str
    target_branch: str
    head_sha: str
    merged: bool = False
    merged_sha: str | None = None


class RunDetail(BaseModel):
    run: RunOut
    artifacts: list[ArtifactOut] = []
    files: list[RunFileOut] = []
    step_outputs: dict[str, str] = {}
    spend: SpendOut = SpendOut(tokens=0, cost_usd=0.0)
    trigger: TriggerOut | None = None
    request: RequestOut | None = None
    change_request: ChangeRequestOut | None = None
    branch: str | None = None
    delivery_note: str | None = None
    can_deliver: bool = False
    evidence: list[EvidenceOut]
    gates: list[GateOut]
    audit: list[AuditOut]


class Decision(BaseModel):
    decision: Literal["approve", "reject"]
    comment: str = Field("", max_length=500)
    action_digest: str | None = Field(default=None, max_length=128)


class OrgFloorIO(BaseModel):
    tenant_id: str = Field(default="default", min_length=1, max_length=64)
    mandatory_gates: list[str] = Field(default_factory=lambda: ["pr_merge"], max_length=50)
    sensitive_paths: list[str] = Field(
        default_factory=lambda: ["deploy/", "auth/", "policy/", "**/migrations/**"],
        max_length=100,
    )
    max_auto_diff_lines: int = Field(default=400, ge=0, le=100000)
    four_eyes_default: bool = False
    approval_ttl_seconds: int = Field(default=86400, ge=60, le=30 * 86400)


class ProjectProfileIO(BaseModel):
    modes: dict[str, GateMode] = Field(default_factory=dict)
    four_eyes: bool = False
    max_auto_diff_lines: int | None = Field(default=None, ge=0, le=100000)
    extra_sensitive_paths: list[str] = Field(default_factory=list, max_length=100)


class EffectiveGateOut(BaseModel):
    transition: str
    mode: GateMode
    reasons: list[str]
    four_eyes: bool


class ProjectGovernanceOut(BaseModel):
    floor: OrgFloorIO
    profile: ProjectProfileIO
    effective: list[EffectiveGateOut]


class DecisionResult(BaseModel):
    gate: GateOut
    resumed: str


class PipelineStepOut(BaseModel):
    id: str
    agent: str | None
    depends_on: list[str]
    gate_role: str | None
    requires: list[str]
    produces: list[str]


class PlanStepOut(BaseModel):
    id: str
    level: int
    agent: str
    mode: str
    gate: str | None
    estimated_tokens: int


class PlanOut(BaseModel):
    pipeline: str
    steps: list[PlanStepOut]
    estimated_tokens: int
    budget_tokens: int | None
    over_budget: bool


class StartRun(BaseModel):
    pipeline: str = Field(max_length=100)
    request: str | None = Field(default=None, max_length=20000)


class StartedRun(BaseModel):
    run_id: str


class PipelineOut(BaseModel):
    name: str
    steps: list[PipelineStepOut]


class VariableOut(BaseModel):
    key: str
    value: str
    secret: bool


class VariableIn(BaseModel):
    value: str = Field(max_length=2000)


class UserOut(BaseModel):
    subject: str
    name: str
    claims: list[str]
    last_login: str


class MappingIn(BaseModel):
    claim: str = Field(min_length=1, max_length=200)
    role: Literal["owner", "product_owner", "qa", "developer", "reader"]


class MappingOut(BaseModel):
    claim: str
    role: str


class ProjectIn(BaseModel):
    id: str = Field(pattern=PROJECT_ID.pattern)
    name: str = Field(min_length=1, max_length=120)
    manifest: str = Field(min_length=1, max_length=500)
    team: str | None = Field(default=None, max_length=120)
    repo: str | None = Field(default=None, max_length=500)
    access: list[str] = Field(default_factory=list, max_length=50)


class ProjectUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    manifest: str = Field(min_length=1, max_length=500)
    team: str | None = Field(default=None, max_length=120)
    repo: str | None = Field(default=None, max_length=500)
    access: list[str] = Field(default_factory=list, max_length=50)


class ProjectAdminOut(BaseModel):
    id: str
    name: str
    manifest: str
    team: str | None
    repo: str | None
    access: list[str]
    archived: bool


class OrganizationIO(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    org_roles: list[str] = Field(default_factory=list, max_length=50)


class AdminEventOut(BaseModel):
    seq: int
    at: str
    actor: str
    action: str
    detail: str


class ProbeIn(BaseModel):
    key: str


class ProbeOut(BaseModel):
    ok: bool
    detail: str


RunOut.model_rebuild()


class FindingOut(BaseModel):
    severity: str
    code: str
    path: str
    message: str


class SourceOut(BaseModel):
    path: str
    content: str
    commit: str
    branch: str


class ValidateIn(BaseModel):
    content: str = Field(max_length=262144)


class ValidateOut(BaseModel):
    ok: bool
    findings: list[FindingOut]
    pipelines: list[PipelineOut] = []


class DraftOut(BaseModel):
    id: str
    status: str
    path: str
    base_sha: str
    content: str
    author: str
    created_at: str
    updated_at: str
    branch: str | None = None
    change_request_url: str | None = None
    diff: str


class ConflictOut(BaseModel):
    title: str
    status: int
    detail: str
    diff: str
    current_sha: str


# --- dependencies from the portal ------------------------------------------------------


@dataclass
class ApiDeps:
    """What the API borrows from the portal app: one auth model, not two."""

    scope: Callable[[Request, str], tuple[dict[str, Any], Project, Directory, set[str]]]
    session: Callable[[Request], tuple[str, dict[str, Any]]]
    directory: Callable[[], Directory]
    registry: ProjectRegistry
    visible: Callable[[Project, Directory, set[str]], bool]
    roles_in: Callable[[Project, Directory, set[str]], set[str]]
    open_store: Callable[[Project], AbstractContextManager[StateStore]]
    resume: Callable[[StateStore, Project, str], str]
    #: create a run through the engine (worktree, audit):
    #: (store, project, pipeline, run id, who, request)
    create: Callable[[StateStore, Project, str, str, str, RunRequestData | None], None]
    logout: Callable[[str], None]
    decision_allowed: Callable[[str], bool]
    now: Callable[[], str]
    vars_store: Callable[[Project], VarsStore]
    probe: Callable[[str], tuple[bool, str]]
    admin: AdminStore
    drafts: DraftStore
    forge: Callable[[Project], Forge | None]
    tracker: Callable[[Project], Tracker | None]
    wiki: Callable[[Project], Wiki | None]
    artifacts: Callable[[Project], ArtifactStore]
    login_options: Callable[[], LoginOptions]
    #: runs a job without blocking the request (a thread in the portal, inline in tests)
    spawn: Callable[[Callable[[], None]], None] = lambda fn: fn()
    sdd_memory: SqliteSddMemoryStore | None = None
    products: SqliteProductStore | None = None
    spec_griller: SpecGriller | None = None
    enqueue_runs: bool = False


def _problem(status: int, title: str, detail: str | None = None) -> JSONResponse:
    body = Problem(title=title, status=status, detail=detail).model_dump(exclude_none=True)
    return JSONResponse(body, status_code=status, media_type=PROBLEM)


def outline(manifest: Manifest) -> list[PipelineOut]:
    out: list[PipelineOut] = []
    for name, pipe in manifest.pipelines.items():
        steps = []
        for sid in topo_order(pipe.steps):
            s = pipe.steps[sid]
            steps.append(
                PipelineStepOut(
                    id=sid,
                    agent=s.agent,
                    depends_on=list(s.dependsOn),
                    gate_role=s.gate.role if s.gate is not None else None,
                    requires=list(s.requiresEvidence),
                    produces=list(s.producesEvidence),
                )
            )
        out.append(PipelineOut(name=name, steps=steps))
    return out


def encode_cursor(value: int) -> str:
    return base64.urlsafe_b64encode(str(value).encode()).decode().rstrip("=")


def decode_cursor(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        value = int(raw)
    except (ValueError, binascii.Error):
        raise HTTPException(400, "invalid cursor") from None
    if value < 0:
        raise HTTPException(400, "invalid cursor")
    return value


def create_api(deps: ApiDeps) -> FastAPI:
    api = FastAPI(
        title="ASAC portal API",
        version="1",
        docs_url=None,
        redoc_url=None,
        openapi_url="/openapi.json",
    )

    @api.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
        if exc.status_code == 303:  # the page flow redirects to /login; an API says 401
            return _problem(401, "Authentication required")
        titles = {
            400: "Bad request",
            401: "Authentication required",
            403: "Forbidden",
            404: "Not found",
            409: "Conflict",
            429: "Too many requests",
            503: "Service unavailable",
        }
        return _problem(exc.status_code, titles.get(exc.status_code, "Error"), str(exc.detail))

    @api.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        fields = ", ".join(".".join(str(p) for p in e["loc"]) for e in exc.errors())
        return _problem(422, "Invalid request", f"check: {fields}")

    @api.exception_handler(Exception)
    async def unexpected(_: Request, __: Exception) -> JSONResponse:
        return _problem(500, "Internal error")  # never leak the exception text

    def user_roles(data: dict[str, Any]) -> set[str]:
        return set(data["user"]["roles"])

    def _delivery_flags(project: Project) -> tuple[bool, bool]:
        plain_vars, _ = _project_vars(project)
        has_forge = bool(plain_vars.get("forge_kind") and plain_vars.get("forge_repo"))
        deliver_flag = str(plain_vars.get("deliver", "")).strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        ) or str(os.environ.get("ASAC_DELIVER", "")).strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
        return has_forge, deliver_flag

    def run_out(
        store: StateStore,
        run_id: str,
        manifest_order: list[str] | None = None,
        *,
        expect_merge: bool = False,
    ) -> RunOut:
        rec = store.get_run(run_id)
        steps = store.list_steps(run_id)
        order = list(manifest_order) if manifest_order else list(steps)
        if (
            expect_merge
            and rec.status != "completed"
            and "__merge" not in order
            and "__merge" not in steps
        ):
            order.append("__merge")
        ids = order + [s for s in steps if s not in order]
        return RunOut(
            run_id=rec.run_id,
            pipeline=rec.pipeline,
            status=rec.status,
            created_at=rec.created_at,
            steps=[StepOut(id=s, status=steps.get(s, "pending")) for s in ids],
        )

    def gate_out(g: Any, roles: set[str]) -> GateOut:
        return GateOut(
            gate_id=g.gate_id,
            run_id=g.run_id,
            step_id=g.step_id,
            type=g.type,
            role=g.role,
            status=g.status,
            requested_at=g.requested_at,
            timeout_at=g.timeout_at,
            decided_by=g.decided_by,
            decided_at=g.decided_at,
            comment=g.comment,
            can_decide=g.status == "pending" and (not g.role or g.role in roles),
            subject=g.subject,
            action_digest=g.action_digest,
            expires_at=g.expires_at,
        )

    def audit_out(a: Any) -> AuditOut:
        return AuditOut(
            seq=a.seq, at=a.at, run_id=a.run_id, step_id=a.step_id,
            actor=a.actor, action=a.action, detail=a.detail,
        )  # fmt: skip

    @api.get("/login-options", response_model=LoginOptions, operation_id="getLoginOptions")
    def login_options() -> LoginOptions:
        """Public: what the sign-in screen offers. No session, no secrets."""
        return deps.login_options()

    @api.get("/me", response_model=Me, operation_id="getMe")
    def me(request: Request) -> Me:
        _, data = deps.session(request)
        d = deps.directory()
        u = data["user"]
        return Me(
            sub=u["sub"], name=u["name"], roles=sorted(u["roles"]), csrf=data["csrf"],
            organization=d.organization,
        )  # fmt: skip

    def _project_vars(project: Project) -> tuple[dict[str, str], list[VaultRefOut]]:
        """Plain string values and vault references for a project (never raises)."""
        plain: dict[str, str] = {}
        vaults: list[VaultRefOut] = []
        try:
            items = deps.vars_store(project).list()
        except Exception:
            return plain, vaults
        for v in items:
            if v.secret:
                vaults.append(VaultRefOut(key=v.key, reference=v.value))
            else:
                plain[v.key] = v.value
        return plain, vaults

    def _project_connections(
        project: Project, plain: dict[str, str], vaults: list[VaultRefOut]
    ) -> list[ConnectionSummaryOut]:
        vault_map = {v.key: v.reference for v in vaults}
        forge_kind = plain.get("forge_kind") or None
        forge_repo = plain.get("forge_repo") or project.repo or None
        forge_url = plain.get("forge_api") or (
            f"https://github.com/{forge_repo}"
            if forge_kind == "github" and forge_repo
            else f"https://gitlab.com/{forge_repo}"
            if forge_kind == "gitlab" and forge_repo
            else project.repo
        )
        forge_conn = ConnectionSummaryOut(
            kind="forge",
            provider=forge_kind,
            target=forge_repo,
            url=forge_url,
            probe_key="forge_api" if plain.get("forge_api") else None,
            secret_ref=vault_map.get("forge_token"),
            configured=bool(forge_kind and forge_repo),
        )
        tracker_kind = plain.get("tracker_kind") or None
        tracker_target = plain.get("tracker_project") or plain.get("tracker_url") or None
        tracker_url = plain.get("tracker_url") or (
            f"https://github.com/{tracker_target}/issues"
            if tracker_kind == "github" and tracker_target
            else f"https://gitlab.com/{tracker_target}/-/issues"
            if tracker_kind == "gitlab" and tracker_target
            else None
        )
        tracker_conn = ConnectionSummaryOut(
            kind="tracker",
            provider=tracker_kind,
            target=tracker_target,
            url=tracker_url,
            probe_key="tracker_url" if plain.get("tracker_url") else None,
            secret_ref=vault_map.get("tracker_token"),
            configured=bool(tracker_kind and (tracker_target or tracker_url)),
        )
        wiki_kind = plain.get("wiki_kind") or None
        wiki_target = plain.get("wiki_space") or plain.get("wiki_project") or None
        wiki_url = plain.get("wiki_url") or None
        wiki_conn = ConnectionSummaryOut(
            kind="wiki",
            provider=wiki_kind,
            target=wiki_target,
            url=wiki_url,
            probe_key="wiki_url" if plain.get("wiki_url") else None,
            secret_ref=vault_map.get("wiki_token"),
            configured=bool(wiki_kind and (wiki_target or wiki_url)),
        )
        return [forge_conn, tracker_conn, wiki_conn]

    @api.get("/projects", response_model=list[ProjectOut], operation_id="listProjects")
    def projects(request: Request) -> list[ProjectOut]:
        _, data = deps.session(request)
        d = deps.directory()
        claims = user_roles(data)
        out: list[ProjectOut] = []
        for p in d.projects:
            if not deps.visible(p, d, claims):
                continue
            roles = deps.roles_in(p, d, claims)
            plain, _ = _project_vars(p)
            base: dict[str, Any] = {
                "id": p.id,
                "name": p.name,
                "team": p.team,
                "repo": p.repo,
                "roles": sorted(roles),
                "forge_kind": plain.get("forge_kind") or None,
                "forge_repo": plain.get("forge_repo") or None,
                "tracker_kind": plain.get("tracker_kind") or None,
            }
            try:
                with deps.open_store(p) as store:
                    runs = store.list_runs()
                    waiting = store.list_gates("pending")
                    cost_usd = 0.0
                    unknown = 0
                    for r in runs:
                        sp = RunState(store.audit(r.run_id)).spend
                        cost_usd += sp.cost_usd
                        unknown += 1 if sp.cost_unknown else 0
            except Exception:  # one broken project must not hide the others
                out.append(ProjectOut(**base, active_runs=0, problem_runs=0, pending_gates=0,
                                      my_pending_gates=0, error=True))  # fmt: skip
                continue
            out.append(
                ProjectOut(
                    **base,
                    active_runs=sum(r.status in ("running", "gate_waiting") for r in runs),
                    problem_runs=sum(r.status in ("blocked", "failed", "killed") for r in runs),
                    pending_gates=len(waiting),
                    my_pending_gates=sum(1 for g in waiting if not g.role or g.role in roles),
                    cost_usd=round(cost_usd, 4),
                    cost_unknown_runs=unknown,
                )
            )
        return out

    @api.get(
        "/projects/{pid}/config",
        response_model=ProjectConfigOut,
        operation_id="getProjectConfig",
    )
    def project_config(request: Request, pid: str) -> ProjectConfigOut:
        data, project, _, roles = deps.scope(request, pid)
        claims = user_roles(data)
        is_admin = "admin" in claims
        plain, vaults = _project_vars(project)
        pipelines: list[str] = []
        agents: list[AgentConfigOut] = []
        budgets: dict[str, Any] = {}
        try:
            manifest = load_manifest(project.manifest)
            pipelines = list(manifest.pipelines)
            agents = [
                AgentConfigOut(
                    name=name,
                    harness=ag.harness,
                    skill=", ".join(ag.skill_list()),
                    tools=list(ag.tools),
                )
                for name, ag in manifest.agents.items()
            ]
            if manifest.budgets is not None:
                budgets = manifest.budgets.model_dump(exclude_none=True)
        except Exception:
            pass
        bootstrap_completed = False
        with suppress(Exception), deps.open_store(project) as store:
            bootstrap_completed = any(
                r.pipeline == "bootstrap" and r.status == "completed" for r in store.list_runs()
            )
        return ProjectConfigOut(
            id=project.id,
            name=project.name,
            team=project.team,
            repo=project.repo,
            manifest_path=str(project.manifest),
            roles=sorted(roles),
            can_edit_vars=bool(roles & VARS_WRITERS or is_admin),
            can_edit_access=bool("owner" in roles or is_admin),
            can_edit_pipeline=bool(roles & PIPELINE_EDITORS or is_admin),
            connections=_project_connections(project, plain, vaults),
            pipelines=pipelines,
            agents=agents,
            budgets=budgets,
            vault_refs=vaults,
            bootstrap_completed=bootstrap_completed,
        )

    @api.get("/costs", response_model=CostsOut, operation_id="getCosts")
    def costs(
        request: Request,
        window: Literal["7d", "30d", "90d", "all"] = Query("30d"),
    ) -> CostsOut:
        """FinOps aggregates across visible projects; unmeasured runs are never counted as $0."""
        _, data = deps.session(request)
        d = deps.directory()
        claims = user_roles(data)
        window_days = {"7d": 7, "30d": 30, "90d": 90, "all": None}[window]
        cutoff = None
        if window_days is not None:
            with suppress(ValueError):
                cutoff = parse_ts(deps.now()) - timedelta(days=window_days)

        total_cost = 0.0
        total_tokens = 0
        total_runs = completed_runs = failed_runs = active_runs = 0
        unknown_runs = 0
        measured_runs = 0
        daily: dict[str, list[float | int]] = {}
        workflows: dict[str, dict[str, Any]] = {}
        by_project: list[ProjectCostOut] = []

        for p in d.projects:
            if not deps.visible(p, d, claims):
                continue
            try:
                with deps.open_store(p) as store:
                    runs = store.list_runs()
                    p_cost = 0.0
                    p_tokens = 0
                    p_runs = 0
                    p_unknown = 0
                    for r in runs:
                        if cutoff is not None:
                            try:
                                if parse_ts(r.created_at) < cutoff:
                                    continue
                            except ValueError:
                                pass
                        sp = RunState(store.audit(r.run_id)).spend
                        p_runs += 1
                        p_cost += sp.cost_usd
                        p_tokens += sp.tokens
                        total_runs += 1
                        total_cost += sp.cost_usd
                        total_tokens += sp.tokens
                        if r.status == "completed":
                            completed_runs += 1
                        elif r.status in ("blocked", "failed", "killed"):
                            failed_runs += 1
                        elif r.status in ("running", "gate_waiting"):
                            active_runs += 1
                        if sp.cost_unknown:
                            p_unknown += 1
                            unknown_runs += 1
                        else:
                            measured_runs += 1
                        day = r.created_at[:10] if len(r.created_at) >= 10 else "unknown"
                        entry = daily.setdefault(day, [0.0, 0])
                        entry[0] = float(entry[0]) + sp.cost_usd
                        entry[1] = int(entry[1]) + 1
                        wf = workflows.setdefault(
                            r.pipeline,
                            {"runs": 0, "cost": 0.0, "unknown": 0, "measured": 0},
                        )
                        wf["runs"] += 1
                        wf["cost"] += sp.cost_usd
                        if sp.cost_unknown:
                            wf["unknown"] += 1
                        else:
                            wf["measured"] += 1
                by_project.append(
                    ProjectCostOut(
                        project_id=p.id,
                        name=p.name,
                        team=p.team,
                        cost_usd=round(p_cost, 4),
                        tokens=p_tokens,
                        runs=p_runs,
                        cost_unknown_runs=p_unknown,
                        unavailable=False,
                    )
                )
            except Exception:
                by_project.append(
                    ProjectCostOut(
                        project_id=p.id,
                        name=p.name,
                        team=p.team,
                        cost_usd=0.0,
                        tokens=0,
                        runs=0,
                        cost_unknown_runs=0,
                        unavailable=True,
                    )
                )

        by_project.sort(key=lambda item: (-item.cost_usd, item.name))
        by_day = [
            DailyCostOut(date=day, cost_usd=round(float(vals[0]), 4), runs=int(vals[1]))
            for day, vals in sorted(daily.items())
        ]
        by_workflow = [
            WorkflowCostOut(
                pipeline=name,
                runs=wf["runs"],
                cost_usd=round(float(wf["cost"]), 4),
                avg_cost_usd=(
                    round(float(wf["cost"]) / wf["measured"], 4) if wf["measured"] > 0 else None
                ),
                cost_unknown_runs=wf["unknown"],
            )
            for name, wf in sorted(workflows.items(), key=lambda kv: (-kv[1]["cost"], kv[0]))
        ]
        avg_cost = round(total_cost / measured_runs, 4) if measured_runs > 0 else None
        return CostsOut(
            assurance="declared",
            window=window,
            total_cost_usd=round(total_cost, 4),
            total_tokens=total_tokens,
            total_runs=total_runs,
            completed_runs=completed_runs,
            failed_runs=failed_runs,
            active_runs=active_runs,
            avg_cost_per_run=avg_cost,
            cost_unknown_runs=unknown_runs,
            by_day=by_day,
            by_project=by_project,
            by_workflow=by_workflow,
        )

    @api.get(
        "/workspace/summary",
        response_model=WorkspaceSummaryOut,
        operation_id="getWorkspaceSummary",
    )
    def workspace_summary(request: Request) -> WorkspaceSummaryOut:
        """Read-only workspace settings summary scoped to visible projects (all signed-in users)."""
        _, data = deps.session(request)
        d = deps.directory()
        claims = user_roles(data)
        integrations: list[IntegrationSummaryOut] = []
        agents: list[WorkspaceAgentOut] = []
        vault_refs: list[WorkspaceVaultRefOut] = []
        visible_count = 0
        for p in d.projects:
            if not deps.visible(p, d, claims):
                continue
            visible_count += 1
            plain, vaults = _project_vars(p)
            for conn in _project_connections(p, plain, vaults):
                integrations.append(
                    IntegrationSummaryOut(
                        project_id=p.id,
                        project_name=p.name,
                        kind=conn.kind,
                        provider=conn.provider,
                        target=conn.target,
                        url=conn.url,
                        configured=conn.configured,
                    )
                )
            for v in vaults:
                vault_refs.append(
                    WorkspaceVaultRefOut(
                        project_id=p.id, project_name=p.name, key=v.key, reference=v.reference
                    )
                )
            try:
                manifest = load_manifest(p.manifest)
                for ag_name, ag in manifest.agents.items():
                    agents.append(
                        WorkspaceAgentOut(
                            project_id=p.id,
                            project_name=p.name,
                            agent=ag_name,
                            harness=ag.harness,
                            skill=", ".join(ag.skill_list()),
                            tools=list(ag.tools),
                        )
                    )
            except Exception:
                pass
        return WorkspaceSummaryOut(
            is_admin="admin" in claims,
            organization=d.organization,
            org_roles=sorted(d.org_roles),
            projects_count=visible_count,
            integrations=integrations,
            agents=agents,
            vault_refs=vault_refs,
        )

    @api.get("/overview", response_model=OverviewOut, operation_id="getOverview")
    def overview(request: Request) -> OverviewOut:
        """Every project the person can see, summed. All figures are declared (see the design)."""
        _, data = deps.session(request)
        d = deps.directory()
        claims = user_roles(data)
        rows: list[ProjectFiguresOut] = []
        for p in d.projects:
            if not deps.visible(p, d, claims):
                continue
            try:
                with deps.open_store(p) as store:
                    runs = store.list_runs()
                    pending = len(store.list_gates("pending"))
                    audits = [(r.run_id, store.audit(r.run_id)) for r in runs]
                fig = figures_for(p.id, p.name, p.team, runs, audits, pending)
            except Exception:  # one broken project must not hide the others
                fig = unavailable(p.id, p.name, p.team)
            rows.append(ProjectFiguresOut(**fig.__dict__, check_pass_rate=fig.check_pass_rate))
        keys = ("runs", "active", "problems", "pending_gates", "cost_usd", "tokens",
                "integrity_violations", "sandbox_denials")  # fmt: skip
        totals = {k: round(sum(getattr(r, k) for r in rows if not r.unavailable), 4) for k in keys}
        return OverviewOut(assurance="declared", projects=rows, totals=totals)

    def files_of(p: Project, g: Any, rows: list[Any]) -> list[Any]:
        """Files of the approved commit, read in the run's own worktree (never the main one)."""
        if not g.subject:
            return []
        try:
            with deps.open_store(p) as store:
                work = recorded_workspace(store, g.run_id)
        except Exception:
            return []
        return changed_files(work, g.subject, p.manifest.parent) if work is not None else []

    def _state_root(project: Project) -> Path | None:
        base = getattr(deps.artifacts(project), "base", None)
        return base.parent if isinstance(base, Path) else None

    def decision_item(p: Project, g: Any, base: GateOut) -> PendingDecision:
        """A pending gate with what the person needs: urgency, cost, commit and checks."""
        try:
            with deps.open_store(p) as store:
                rows = store.audit(g.run_id)
                pipeline = store.get_run(g.run_id).pipeline
        except Exception:  # a run that cannot be read still shows its gate
            rows, pipeline = [], ""
        level, left = urgency(g.timeout_at, deps.now())
        return PendingDecision(
            **base.model_dump(),
            project_id=p.id,
            project_name=p.name,
            pipeline=pipeline,
            run_started_at=started_at(rows),
            cost_usd=spend_of(rows).cost_usd,
            urgency=level,
            seconds_left=left,
            checks=[CheckOut(**c.__dict__) for c in checks_from_audit(rows, g.step_id)],
            files=[ChangedFileOut(**f.__dict__) for f in files_of(p, g, rows)],
            agent_output=agent_output_for_step(rows, g.step_id, _state_root(p)),
        )

    @api.get("/decisions", response_model=list[PendingDecision], operation_id="listDecisions")
    def decisions(
        request: Request, project: str | None = None, mine: bool = False
    ) -> list[PendingDecision]:
        """Pending run gates and escalated SDD questions of visible projects, oldest first.

        ``mine`` keeps only items the signed-in user's roles allow them to decide.
        """
        _, data = deps.session(request)
        d = deps.directory()
        claims = user_roles(data)
        out: list[PendingDecision] = []
        visible_projects: dict[str, tuple[Project, set[str]]] = {}
        for p in d.projects:
            if (project and p.id != project) or not deps.visible(p, d, claims):
                continue
            roles = deps.roles_in(p, d, claims)
            visible_projects[p.id] = (p, roles)
            try:
                with deps.open_store(p) as store:
                    waiting = store.list_gates("pending")
            except Exception:  # one broken project must not hide the others
                continue
            for g in waiting:
                base = gate_out(g, roles)
                if mine and not base.can_decide:
                    continue
                out.append(decision_item(p, g, base))
        if deps.sdd_memory is not None and visible_projects:
            for esc in deps.sdd_memory.list_escalated_questions(set(visible_projects)):
                p, roles = visible_projects[esc.project_id]
                q = esc.question
                can_decide = bool((roles | claims) & {q.owner_role, "admin", "owner"})
                if mine and not can_decide:
                    continue
                out.append(
                    PendingDecision(
                        kind="spec_escalation",
                        gate_id=f"spec_{q.question_id}",
                        run_id=q.spec_id,
                        step_id=q.code,
                        type="sdd_escalation",
                        role=q.owner_role,
                        status="pending",
                        requested_at=esc.updated_at,
                        timeout_at=None,
                        decided_by=None,
                        decided_at=None,
                        comment=q.body,
                        can_decide=can_decide,
                        project_id=p.id,
                        project_name=p.name,
                        pipeline="sdd",
                        urgency="none",
                        spec_id=q.spec_id,
                        spec_title=esc.spec_title,
                        question_id=q.question_id,
                        question_code=q.code,
                        question_title=q.title,
                        escalated_by=q.escalated_by,
                    )
                )
        return sorted(out, key=lambda x: x.requested_at)

    @api.get("/projects/{pid}/runs", response_model=RunPage, operation_id="listRuns")
    def runs(
        request: Request,
        pid: str,
        status: str = "",
        pipeline: str = "",
        q: str = Query("", max_length=100),
        cursor: str | None = None,
        limit: int = Query(25, ge=1, le=100),
    ) -> RunPage:
        _, project, _, _ = deps.scope(request, pid)
        offset = decode_cursor(cursor)
        manifest = load_manifest(project.manifest)
        needle = q.strip().lower()
        with deps.open_store(project) as store:
            ordered = sorted(store.list_runs(), key=lambda r: r.created_at, reverse=True)
            shown = [
                r for r in ordered
                if (not status or r.status == status)
                and (not pipeline or r.pipeline == pipeline)
                and (not needle or needle in r.run_id.lower() or needle in r.pipeline.lower())
            ]  # fmt: skip
            window = shown[offset : offset + limit]
            has_forge, deliver_flag = _delivery_flags(project)
            expect_merge = has_forge and deliver_flag
            items = []
            for r in window:
                pipe = manifest.pipelines.get(r.pipeline)
                items.append(
                    run_out(
                        store,
                        r.run_id,
                        topo_order(pipe.steps) if pipe else None,
                        expect_merge=expect_merge,
                    )
                )
        more = offset + limit < len(shown)
        return RunPage(items=items, next_cursor=encode_cursor(offset + limit) if more else None)

    def trigger_out(project: Project, audit: list[Any]) -> TriggerOut | None:
        """Where the run came from, from the daemon's ``run.triggered`` audit entry. The link
        needs no network call; title and status are best effort and never fail the page."""
        for a in audit:
            if a.action != "run.triggered":
                continue
            provider, _, rest = str(a.detail).partition(":")
            key, _, event = rest.partition(":")
            tracker: Tracker | None = None
            with suppress(TrackerError):
                tracker = deps.tracker(project)
            if tracker is not None and tracker.provider != provider:
                tracker = None  # the project's tracker is not where this event came from
            label = f"{key} in {tracker.name if tracker else provider.capitalize()}"
            url = title = status = None
            if tracker is not None and tracker.valid_key(key):
                url = tracker.issue_url(key)
                try:
                    issue = tracker.get_issue(key)
                    title, status = issue.title, issue.status
                except TrackerError:
                    pass
            return TriggerOut(
                provider=provider, event=event, key=key, label=label,
                url=url, title=title, status=status,
            )  # fmt: skip
        return None

    def artifacts_of(project: Project, run_id: str) -> list[ArtifactOut]:
        try:
            items = deps.artifacts(project).list(run_id)
        except ArtifactError:
            return []
        return [
            ArtifactOut(step_id=a.step_id, name=a.name, size=a.size, sha256=a.sha256, at=a.at)
            for a in items
        ]

    def spend_of(rows: list[Any]) -> SpendOut:
        spend = RunState(rows).spend  # the one reading of the audit, shared with the engine
        return SpendOut(tokens=spend.tokens, cost_usd=round(spend.cost_usd, 4))

    def _preview_bytes(name: str, data: bytes) -> DeliverableContentOut:
        size = len(data)
        truncated = size > MAX_PREVIEW_BYTES
        sample = data[:MAX_PREVIEW_BYTES]
        if b"\x00" in sample:
            return DeliverableContentOut(
                name=name, content="", size=size, truncated=truncated, binary=True
            )
        try:
            text = sample.decode("utf-8")
        except UnicodeDecodeError:
            return DeliverableContentOut(
                name=name, content="", size=size, truncated=truncated, binary=True
            )
        return DeliverableContentOut(
            name=name, content=text, size=size, truncated=truncated, binary=False
        )

    def _run_commits(audit_rows: list[Any], gates: list[Any]) -> list[tuple[str, str]]:
        """Ordered ``(step_id, commit_sha)`` pairs recorded for a run (deduplicated)."""
        seen: set[tuple[str, str]] = set()
        out: list[tuple[str, str]] = []
        for a in audit_rows:
            if a.action == "step.committed" and a.step_id:
                sha = str(a.detail).strip().split()[0] if a.detail else ""
                if len(sha) == 40 and (a.step_id, sha) not in seen:
                    seen.add((a.step_id, sha))
                    out.append((a.step_id, sha))
        for g in gates:
            if g.subject and len(g.subject) == 40 and (g.step_id, g.subject) not in seen:
                seen.add((g.step_id, g.subject))
                out.append((g.step_id, g.subject))
        return out

    def run_files_of(
        project: Project,
        store: StateStore,
        run_id: str,
        audit_rows: list[Any],
        gates: list[Any],
    ) -> list[RunFileOut]:
        work = recorded_workspace(store, run_id)
        if work is None or not work.is_dir():
            return []
        root = project.manifest.parent
        files: list[RunFileOut] = []
        for step_id, sha in _run_commits(audit_rows, gates):
            for cf in changed_files(work, sha, root):
                files.append(
                    RunFileOut(
                        step_id=step_id,
                        commit_sha=sha,
                        path=cf.path,
                        change=cf.change,
                        mounted=cf.mounted,
                    )
                )
        return files

    @api.get(
        "/projects/{pid}/runs/{run_id}/artifacts/{name}",
        operation_id="downloadArtifact",
        response_class=Response,
        responses={200: {"content": {"application/octet-stream": {}}}},
    )
    def download_artifact(request: Request, pid: str, run_id: str, name: str) -> Response:
        _, project, _, _ = deps.scope(request, pid)
        try:
            data = deps.artifacts(project).read(run_id, name)
        except ArtifactError:
            raise HTTPException(404, "unknown artifact") from None
        return Response(
            data,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="{name}"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    @api.get(
        "/projects/{pid}/runs/{run_id}/artifacts/{name}/content",
        response_model=DeliverableContentOut,
        operation_id="readArtifactContent",
    )
    def read_artifact_content(
        request: Request, pid: str, run_id: str, name: str
    ) -> DeliverableContentOut:
        _, project, _, _ = deps.scope(request, pid)
        try:
            data = deps.artifacts(project).read(run_id, name)
        except ArtifactError:
            raise HTTPException(404, "unknown artifact") from None
        return _preview_bytes(name, data)

    @api.get(
        "/projects/{pid}/runs/{run_id}/files/content",
        response_model=DeliverableContentOut,
        operation_id="readRunFileContent",
    )
    def read_run_file_content(
        request: Request,
        pid: str,
        run_id: str,
        sha: str = Query(..., min_length=40, max_length=40),
        path: str = Query(..., min_length=1, max_length=500),
    ) -> DeliverableContentOut:
        _, project, _, _ = deps.scope(request, pid)
        with deps.open_store(project) as store:
            try:
                store.get_run(run_id)
            except NotFound:
                raise HTTPException(404, "unknown run") from None
            audit_rows = store.audit(run_id)
            run_gates = [g for g in store.list_gates() if g.run_id == run_id]
            allowed_shas = {c_sha for _, c_sha in _run_commits(audit_rows, run_gates)}
            if sha not in allowed_shas:
                raise HTTPException(404, "commit does not belong to this run")
            work = recorded_workspace(store, run_id)
        raw = read_commit_file(work, sha, path, root=project.manifest.parent)
        if raw is None:
            raise HTTPException(404, "file not found in commit")
        return _preview_bytes(path, raw)

    @api.get("/projects/{pid}/runs/{run_id}", response_model=RunDetail, operation_id="getRun")
    def run_detail(request: Request, pid: str, run_id: str) -> RunDetail:
        _, project, _, roles = deps.scope(request, pid)
        manifest = load_manifest(project.manifest)
        with deps.open_store(project) as store:
            try:
                rec = store.get_run(run_id)
            except NotFound:
                raise HTTPException(404, "unknown run") from None
            pipe = manifest.pipelines.get(rec.pipeline)
            audit_rows = store.audit(run_id)
            run_gates = [g for g in store.list_gates() if g.run_id == run_id]
            run_state = RunState(audit_rows)
            rec_req = run_state.request
            rec_cr = run_state.change_request
            sroot = _state_root(project)
            step_ids = topo_order(pipe.steps) if pipe else list(store.list_steps(run_id))
            step_outputs: dict[str, str] = {}
            for sid in step_ids:
                out_txt = agent_output_for_step(audit_rows, sid, sroot)
                if out_txt:
                    step_outputs[sid] = out_txt
            has_forge, deliver_flag = _delivery_flags(project)
            run_out_obj = run_out(
                store,
                run_id,
                topo_order(pipe.steps) if pipe else None,
                expect_merge=has_forge and deliver_flag,
            )
            delivery_note: str | None = None
            skipped = next(
                (a.detail for a in reversed(audit_rows) if a.action == "delivery.skipped"),
                None,
            )
            can_deliver = (
                run_out_obj.status == "completed"
                and rec_cr is None
                and bool(run_state.branch)
                and has_forge
                and deliver_flag
            )
            if skipped:
                delivery_note = f"Delivery skipped: {skipped}"
            elif run_out_obj.status == "completed" and rec_cr is None:
                if not has_forge:
                    delivery_note = (
                        "Run kept on local git branch only. Set forge_kind, forge_repo, "
                        "forge_token (${vault.forge_token}) and deliver=true in Project "
                        "Variables to auto-push and open a PR/MR."
                    )
                elif not deliver_flag:
                    delivery_note = (
                        "Run kept on local git branch because deliver is disabled. "
                        "Set deliver=true in Project Variables (or ASAC_DELIVER=1) to push."
                    )
                elif can_deliver:
                    delivery_note = (
                        "Forge delivery is now configured. Push the run branch and open a "
                        "PR/MR without re-running any agent steps."
                    )
            return RunDetail(
                artifacts=artifacts_of(project, run_id),
                files=run_files_of(project, store, run_id, audit_rows, run_gates),
                step_outputs=step_outputs,
                spend=spend_of(audit_rows),
                run=run_out_obj,
                trigger=trigger_out(project, audit_rows),
                branch=run_state.branch,
                delivery_note=delivery_note,
                can_deliver=can_deliver,
                request=(
                    RequestOut(
                        source=rec_req.source,
                        key=rec_req.key,
                        sha256=rec_req.sha256,
                        author=rec_req.author,
                        url=rec_req.url,
                        title=rec_req.title,
                    )
                    if rec_req is not None
                    else None
                ),
                change_request=(
                    ChangeRequestOut(
                        id=rec_cr.cr_id,
                        url=rec_cr.url,
                        source_branch=rec_cr.source_branch,
                        target_branch=rec_cr.target_branch,
                        head_sha=rec_cr.head_sha,
                        merged=rec_cr.merged,
                        merged_sha=rec_cr.merged_sha,
                    )
                    if rec_cr is not None
                    else None
                ),
                evidence=[
                    EvidenceOut(
                        evidence_id=e.evidence_id,
                        produced_by=e.produced_by,
                        approved_by=e.approved_by,
                        bootstrapped=e.bootstrapped,
                        at=e.at,
                    )
                    for e in store.list_evidence(run_id)
                ],
                gates=[gate_out(g, roles) for g in run_gates],
                audit=[audit_out(a) for a in audit_rows],
            )

    @api.get("/projects/{pid}/gates", response_model=list[GateOut], operation_id="listGates")
    def gates(request: Request, pid: str, status: str = "") -> list[GateOut]:
        _, project, _, roles = deps.scope(request, pid)
        with deps.open_store(project) as store:
            items = store.list_gates()
        ordered = sorted(items, key=lambda g: (g.status != "pending", g.requested_at))
        return [gate_out(g, roles) for g in ordered if not status or g.status == status]

    @api.post(
        "/projects/{pid}/gates/{gate_id}/decision",
        response_model=DecisionResult,
        operation_id="decideGate",
    )
    def decide(
        request: Request,
        pid: str,
        gate_id: str,
        body: Decision,
        x_csrf_token: str = Header(""),
        authorization: str | None = Header(default=None),
    ) -> DecisionResult:
        # G12: a bearer service token can never decide a human gate (refused & audited).
        if authorization and authorization.lower().startswith("bearer "):
            d = deps.directory()
            project_match = next((p for p in d.projects if p.id == pid), None)
            if project_match is not None:
                with deps.open_store(project_match) as store:
                    try:
                        run_id: str | None = store.get_gate(gate_id).run_id
                    except NotFound:
                        run_id = None
                    store.append_audit(
                        run_id,
                        "service:bearer",
                        "gate.denied",
                        deps.now(),
                        detail=f"{gate_id}: service accounts cannot decide human gates (G12)",
                    )
            raise HTTPException(403, "service accounts cannot decide human gates (G12)")
        data, project, _, roles = deps.scope(request, pid)
        if not secrets.compare_digest(str(data.get("csrf", "")), x_csrf_token):
            raise HTTPException(403, "invalid CSRF token")
        user = data["user"]
        if not deps.decision_allowed(str(user["sub"])):
            raise HTTPException(429, "too many decisions")
        who = f"{user['name']} ({user['sub']})"
        actor_type = str(user.get("actor_type", "human"))
        status: Literal["approved", "rejected"] = (
            "approved" if body.decision == "approve" else "rejected"
        )
        floor = deps.admin.get_org_floor()
        profile = deps.admin.get_project_profile(project.id)
        with deps.open_store(project) as store:
            if is_service_actor(who, roles, actor_type=actor_type):
                try:
                    run_id = store.get_gate(gate_id).run_id
                except NotFound:
                    run_id = None
                store.append_audit(
                    run_id,
                    who,
                    "gate.denied",
                    deps.now(),
                    detail=f"{gate_id}: service accounts cannot decide human gates (G12)",
                )
                raise HTTPException(403, "service accounts cannot decide human gates (G12)")
            run_initiator: str | None = None
            four_eyes = floor.four_eyes_default or profile.four_eyes
            try:
                existing_gate = store.get_gate(gate_id)
                transition = (
                    "pr_merge" if existing_gate.step_id == "__merge" else existing_gate.step_id
                )
                four_eyes = effective_mode(transition, floor, profile).four_eyes
                run_initiator = next(
                    (
                        a.actor
                        for a in store.audit(existing_gate.run_id)
                        if a.action == "run.created"
                    ),
                    None,
                )
            except NotFound:
                pass
            try:
                gate = decide_gate(
                    store,
                    gate_id,
                    status,
                    who,
                    roles,
                    body.comment or None,
                    actor="portal",
                    actor_type=actor_type,
                    run_initiator=run_initiator,
                    four_eyes=four_eyes,
                    expected_digest=body.action_digest,
                )
            except Forbidden as exc:
                try:
                    run_id = store.get_gate(gate_id).run_id
                except NotFound:
                    run_id = None
                store.append_audit(
                    run_id, who, "gate.denied", deps.now(),
                    detail=f"{gate_id}: {exc}; roles={','.join(sorted(roles))}",
                )  # fmt: skip
                raise HTTPException(403, str(exc)) from None
            except NotFound:
                raise HTTPException(404, "unknown gate") from None
            except (GateError, StateError) as exc:
                raise HTTPException(409, str(exc)) from None
            resumed = deps.resume(store, project, gate.run_id)
            return DecisionResult(gate=gate_out(gate, roles), resumed=resumed)

    @api.post("/logout", status_code=204, operation_id="logout")
    def logout(request: Request, x_csrf_token: str = Header("")) -> Response:
        sid, data = deps.session(request)
        if not secrets.compare_digest(str(data.get("csrf", "")), x_csrf_token):
            raise HTTPException(403, "invalid CSRF token")
        deps.logout(sid)
        resp = Response(status_code=204)
        resp.delete_cookie("asac_session", path="/")
        return resp

    @api.get("/projects/{pid}/audit.csv", operation_id="exportAudit")
    def audit_csv(request: Request, pid: str) -> Response:
        data, project, d, roles = deps.scope(request, pid)
        if not ({"auditor", "manager"} & roles or d.org_roles & set(data["user"]["roles"])):
            raise HTTPException(403, "export requires the auditor or manager role")
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(["seq", "at", "run_id", "step_id", "actor", "action", "detail"])
        with deps.open_store(project) as store:
            for a in store.audit(None):
                w.writerow(
                    [a.seq, a.at, a.run_id or "", a.step_id or "", a.actor, a.action, a.detail]
                )
        return Response(
            buf.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{pid}-audit.csv"'},
        )

    @api.get("/projects/{pid}/audit", response_model=AuditPage, operation_id="listAudit")
    def audit(
        request: Request,
        pid: str,
        cursor: str | None = None,
        limit: int = Query(50, ge=1, le=200),
        problems: bool = False,
    ) -> AuditPage:
        _, project, _, _ = deps.scope(request, pid)
        offset = decode_cursor(cursor)
        with deps.open_store(project) as store:
            records = list(reversed(store.audit(None)))
        if problems:
            records = [a for a in records if a.action in PROBLEM_ACTIONS]
        window = records[offset : offset + limit]
        more = offset + limit < len(records)
        return AuditPage(
            items=[audit_out(a) for a in window],
            next_cursor=encode_cursor(offset + limit) if more else None,
        )

    @api.get(
        "/projects/{pid}/pipelines", response_model=list[PipelineOut], operation_id="listPipelines"
    )
    def pipelines(request: Request, pid: str) -> list[PipelineOut]:
        _, project, _, _ = deps.scope(request, pid)
        return outline(load_manifest(project.manifest))

    @api.get(
        "/projects/{pid}/pipelines/{name}/plan", response_model=PlanOut, operation_id="planPipeline"
    )
    def plan_pipeline(request: Request, pid: str, name: str) -> PlanOut:
        _, project, _, _ = deps.scope(request, pid)
        manifest = load_manifest(project.manifest)
        if name not in manifest.pipelines:
            raise HTTPException(404, "unknown pipeline")
        p = build_plan(manifest, name)
        return PlanOut(
            pipeline=p.pipeline,
            steps=[
                PlanStepOut(
                    id=x.id, level=x.level, agent=x.agent, mode=x.mode, gate=x.gate,
                    estimated_tokens=x.estimated_tokens,
                )
                for x in p.steps
            ],
            estimated_tokens=p.estimated_tokens,
            budget_tokens=p.budget_tokens,
            over_budget=p.over_budget,
        )  # fmt: skip

    def run_guard(request: Request, pid: str, csrf: str) -> tuple[Project, str]:
        data, project, _, roles = deps.scope(request, pid)
        if not secrets.compare_digest(str(data.get("csrf", "")), csrf):
            raise HTTPException(403, "invalid CSRF token")
        if not (roles & RUN_STARTERS or "admin" in user_roles(data)):
            raise HTTPException(
                403, "starting or stopping a run requires developer, owner or admin"
            )
        u = data["user"]
        return project, f"{u['name']} ({u['sub']})"

    @api.post(
        "/projects/{pid}/runs",
        response_model=StartedRun,
        status_code=202,
        operation_id="startRun",
    )
    def start_run(
        request: Request, pid: str, body: StartRun, x_csrf_token: str = Header("")
    ) -> StartedRun:
        project, who = run_guard(request, pid, x_csrf_token)
        manifest = load_manifest(project.manifest)
        if body.pipeline not in manifest.pipelines:
            raise HTTPException(404, "unknown pipeline")
        if build_plan(manifest, body.pipeline).over_budget:
            raise HTTPException(409, "the estimated cost is over the run budget")
        req_data: RunRequestData | None = None
        if body.request is not None and body.request.strip():
            try:
                req_data = from_text(body.request, source="web", author=who)
            except RequestError as exc:
                raise HTTPException(422, str(exc)) from None
        with deps.open_store(project) as store:
            taken = {r.run_id for r in store.list_runs()}
            n = len(taken) + 1
            while f"run_{body.pipeline}_{n:04d}" in taken:
                n += 1
            run_id = f"run_{body.pipeline}_{n:04d}"
            # Through the engine, like `asac apply`: it creates the run's worktree. Creating the
            # row by hand left the agent working in the main checkout, unisolated.
            try:
                deps.create(store, project, body.pipeline, run_id, who, req_data)
            except StateError as exc:
                raise HTTPException(409, str(exc)) from None

        def job() -> None:
            with deps.open_store(project) as s:
                deps.resume(s, project, run_id)

        deps.spawn(job)
        return StartedRun(run_id=run_id)

    @api.post("/projects/{pid}/runs/{run_id}/stop", status_code=204, operation_id="stopRun")
    def stop_run(request: Request, pid: str, run_id: str, x_csrf_token: str = Header("")) -> None:
        project, who = run_guard(request, pid, x_csrf_token)
        with deps.open_store(project) as store:
            try:
                rec = store.get_run(run_id)
            except NotFound:
                raise HTTPException(404, "unknown run") from None
            if rec.status in ("completed", "killed"):
                raise HTTPException(409, f"run is already {rec.status}")
            store.set_run_status(run_id, "killed")
            store.append_audit(
                run_id, who, "run.killed", deps.now(), detail="stopped from the portal"
            )

    @api.post(
        "/projects/{pid}/runs/{run_id}/resume",
        response_model=StartedRun,
        status_code=202,
        operation_id="resumeRun",
    )
    def resume_run(
        request: Request, pid: str, run_id: str, x_csrf_token: str = Header("")
    ) -> StartedRun:
        """Resume a failed or blocked run from the portal, preserving completed steps & gates."""
        project, who = run_guard(request, pid, x_csrf_token)
        with deps.open_store(project) as store:
            try:
                rec = store.get_run(run_id)
            except NotFound:
                raise HTTPException(404, "unknown run") from None
            if rec.status in ("completed", "killed", "running"):
                raise HTTPException(409, f"run is already {rec.status}")
            store.append_audit(
                run_id, who, "run.resumed", deps.now(), detail="resumed from the portal"
            )

        def job() -> None:
            with deps.open_store(project) as s:
                deps.resume(s, project, run_id)

        deps.spawn(job)
        return StartedRun(run_id=run_id)

    @api.post(
        "/projects/{pid}/runs/{run_id}/deliver",
        response_model=StartedRun,
        status_code=202,
        operation_id="deliverRun",
    )
    def deliver_run(
        request: Request, pid: str, run_id: str, x_csrf_token: str = Header("")
    ) -> StartedRun:
        """Push a completed run's local branch and open a PR/MR without re-running steps."""
        project, who = run_guard(request, pid, x_csrf_token)
        has_forge, deliver_flag = _delivery_flags(project)
        if not (has_forge and deliver_flag):
            raise HTTPException(
                422,
                "configure forge_kind, forge_repo, forge_token and deliver=true before delivering",
            )
        with deps.open_store(project) as store:
            try:
                rec = store.get_run(run_id)
            except NotFound:
                raise HTTPException(404, "unknown run") from None
            if rec.status != "completed":
                raise HTTPException(409, f"deliver requires a completed run, got {rec.status}")
            state = RunState(store.audit(run_id))
            if state.change_request is not None:
                raise HTTPException(
                    409, f"change request #{state.change_request.cr_id} already open"
                )
            if not state.branch:
                raise HTTPException(409, "run has no isolated git branch to push")
            store.set_run_status(run_id, "running")
            store.append_audit(
                run_id,
                who,
                "run.delivery_requested",
                deps.now(),
                detail=f"branch={state.branch}",
            )

        def job() -> None:
            with deps.open_store(project) as s:
                deps.resume(s, project, run_id)

        deps.spawn(job)
        return StartedRun(run_id=run_id)

    def vars_guard(request: Request, pid: str, write: bool, csrf: str = "") -> Project:
        data, project, _, roles = deps.scope(request, pid)
        if write:
            if not secrets.compare_digest(str(data.get("csrf", "")), csrf):
                raise HTTPException(403, "invalid CSRF token")
            if not (roles & VARS_WRITERS or "admin" in user_roles(data)):
                raise HTTPException(403, "changing variables requires the owner or admin role")
        return project

    @api.get(
        "/projects/{pid}/variables", response_model=list[VariableOut], operation_id="listVariables"
    )
    def list_variables(request: Request, pid: str) -> list[VariableOut]:
        project = vars_guard(request, pid, write=False)
        try:
            items = deps.vars_store(project).list()
        except VarsError as exc:
            raise HTTPException(409, str(exc)) from None
        return [VariableOut(key=v.key, value=v.value, secret=v.secret) for v in items]

    @api.put(
        "/projects/{pid}/variables/{key}", response_model=VariableOut, operation_id="setVariable"
    )
    def set_variable(
        request: Request, pid: str, key: str, body: VariableIn, x_csrf_token: str = Header("")
    ) -> VariableOut:
        project = vars_guard(request, pid, write=True, csrf=x_csrf_token)
        try:
            v = deps.vars_store(project).set(key, body.value)
        except VarsError as exc:
            raise HTTPException(422, str(exc)) from None
        with deps.open_store(project) as store:
            user = deps.session(request)[1]["user"]
            store.append_audit(
                None, f"{user['name']} ({user['sub']})", "variable.set", deps.now(), detail=key
            )
        return VariableOut(key=v.key, value=v.value, secret=v.secret)

    @api.delete("/projects/{pid}/variables/{key}", status_code=204, operation_id="deleteVariable")
    def delete_variable(
        request: Request, pid: str, key: str, x_csrf_token: str = Header("")
    ) -> None:
        project = vars_guard(request, pid, write=True, csrf=x_csrf_token)
        try:
            deps.vars_store(project).delete(key)
        except VarsError as exc:
            raise HTTPException(404, str(exc)) from None
        with deps.open_store(project) as store:
            user = deps.session(request)[1]["user"]
            store.append_audit(
                None, f"{user['name']} ({user['sub']})", "variable.deleted", deps.now(), detail=key
            )

    @api.post(
        "/projects/{pid}/connections/test", response_model=ProbeOut, operation_id="testConnection"
    )
    def test_connection(
        request: Request, pid: str, body: ProbeIn, x_csrf_token: str = Header("")
    ) -> ProbeOut:
        project = vars_guard(request, pid, write=True, csrf=x_csrf_token)
        found = {v.key: v for v in deps.vars_store(project).list()}
        var = found.get(body.key)
        if var is None or var.secret:
            raise HTTPException(404, "no URL variable with that key")
        ok, detail = deps.probe(var.value)
        return ProbeOut(ok=ok, detail=detail)

    @api.get("/projects/{pid}/wiki/pages", response_model=list[PageOut], operation_id="searchWiki")
    def search_wiki(
        request: Request, pid: str, q: str = Query("", max_length=100)
    ) -> list[PageOut]:
        _, project, _, _ = deps.scope(request, pid)
        try:
            wiki = deps.wiki(project)
            if wiki is None:
                raise HTTPException(409, "no wiki is configured for this project (see Variables)")
            return [PageOut(id=p.id, title=p.title, url=p.url) for p in wiki.search(q, 10)]
        except WikiError as exc:
            raise HTTPException(502, str(exc)) from None

    # --- administration: org admin, or project owner for that project's mappings -------------

    def who_of(request: Request) -> str:
        u = deps.session(request)[1]["user"]
        return f"{u['name']} ({u['sub']})"

    def require_admin(request: Request) -> None:
        _, data = deps.session(request)
        if "admin" not in user_roles(data):
            raise HTTPException(403, "requires the organisation admin role")

    def mapping_guard(request: Request, pid: str, csrf: str | None) -> Project:
        data, project, _, roles = deps.scope(request, pid)
        if csrf is not None and not secrets.compare_digest(str(data.get("csrf", "")), csrf):
            raise HTTPException(403, "invalid CSRF token")
        if not ("owner" in roles or "admin" in user_roles(data)):
            raise HTTPException(403, "requires the project owner or organisation admin role")
        return project

    @api.get("/admin/users", response_model=list[UserOut], operation_id="listUsers")
    def list_users(request: Request) -> list[UserOut]:
        require_admin(request)
        return [
            UserOut(subject=u.subject, name=u.name, claims=list(u.claims), last_login=u.last_login)
            for u in deps.admin.list_users()
        ]

    @api.get("/admin/events", response_model=list[AdminEventOut], operation_id="listAdminEvents")
    def admin_events(request: Request) -> list[AdminEventOut]:
        require_admin(request)
        return [
            AdminEventOut(seq=e.seq, at=e.at, actor=e.actor, action=e.action, detail=e.detail)
            for e in deps.admin.events()
        ]

    # --- G0 governance: organisation floor and project gate profile (G11) -------------------

    def _floor_out(floor: OrgFloor) -> OrgFloorIO:
        return OrgFloorIO(
            tenant_id=floor.tenant_id,
            mandatory_gates=sorted(floor.mandatory_gates),
            sensitive_paths=list(floor.sensitive_paths),
            max_auto_diff_lines=floor.max_auto_diff_lines,
            four_eyes_default=floor.four_eyes_default,
            approval_ttl_seconds=floor.approval_ttl_seconds,
        )

    def _profile_out(profile: ProjectGateProfile) -> ProjectProfileIO:
        return ProjectProfileIO(
            modes=dict(profile.modes),
            four_eyes=profile.four_eyes,
            max_auto_diff_lines=profile.max_auto_diff_lines,
            extra_sensitive_paths=list(profile.extra_sensitive_paths),
        )

    def _governance_out(floor: OrgFloor, profile: ProjectGateProfile) -> ProjectGovernanceOut:
        transitions = sorted({"spec", "pr_merge", *floor.mandatory_gates, *profile.modes})
        effs = [
            EffectiveGateOut(
                transition=e.transition,
                mode=e.mode,
                reasons=list(e.reasons),
                four_eyes=e.four_eyes,
            )
            for e in (effective_mode(t, floor, profile) for t in transitions)
        ]
        return ProjectGovernanceOut(
            floor=_floor_out(floor),
            profile=_profile_out(profile),
            effective=effs,
        )

    @api.get("/governance/floor", response_model=OrgFloorIO, operation_id="getOrgFloor")
    def get_org_floor(request: Request) -> OrgFloorIO:
        deps.session(request)
        return _floor_out(deps.admin.get_org_floor())

    @api.put("/governance/floor", response_model=OrgFloorIO, operation_id="updateOrgFloor")
    def update_org_floor(
        request: Request, body: OrgFloorIO, x_csrf_token: str = Header("")
    ) -> OrgFloorIO:
        admin_csrf(request, x_csrf_token)
        try:
            floor = OrgFloor.from_dict(body.model_dump())
        except GovernanceError as exc:
            raise HTTPException(422, str(exc)) from None
        deps.admin.set_org_floor(floor)
        deps.admin.append_event(
            who_of(request),
            "org_floor.updated",
            deps.now(),
            f"mandatory={','.join(sorted(floor.mandatory_gates))} "
            f"max_diff={floor.max_auto_diff_lines} four_eyes={floor.four_eyes_default}",
        )
        return _floor_out(floor)

    @api.get(
        "/projects/{pid}/governance",
        response_model=ProjectGovernanceOut,
        operation_id="getProjectGovernance",
    )
    def get_project_governance(request: Request, pid: str) -> ProjectGovernanceOut:
        _, project, _, _ = deps.scope(request, pid)
        return _governance_out(
            deps.admin.get_org_floor(), deps.admin.get_project_profile(project.id)
        )

    @api.put(
        "/projects/{pid}/governance",
        response_model=ProjectGovernanceOut,
        operation_id="updateProjectGovernance",
    )
    def update_project_governance(
        request: Request, pid: str, body: ProjectProfileIO, x_csrf_token: str = Header("")
    ) -> ProjectGovernanceOut:
        project = mapping_guard(request, pid, x_csrf_token)
        floor = deps.admin.get_org_floor()
        try:
            profile = ProjectGateProfile.from_dict(body.model_dump())
        except GovernanceError as exc:
            raise HTTPException(422, str(exc)) from None
        violations = validate_project_profile(floor, profile)
        if violations:
            raise HTTPException(422, "; ".join(violations))
        deps.admin.set_project_profile(project.id, profile)
        deps.admin.append_event(
            who_of(request),
            "project_governance.updated",
            deps.now(),
            f"project={project.id} four_eyes={profile.four_eyes}",
        )
        return _governance_out(floor, profile)

    def admin_csrf(request: Request, csrf: str) -> None:
        require_admin(request)
        data = deps.session(request)[1]
        if not secrets.compare_digest(str(data.get("csrf", "")), csrf):
            raise HTTPException(403, "invalid CSRF token")

    def project_out(p: Project) -> ProjectAdminOut:
        return ProjectAdminOut(
            id=p.id, name=p.name, manifest=str(p.manifest), team=p.team, repo=p.repo,
            access=sorted(p.access), archived=p.archived,
        )  # fmt: skip

    def manifest_path(raw: str) -> Path:
        path = Path(raw).expanduser()
        if not path.is_absolute() or path.suffix not in (".yaml", ".yml"):
            raise HTTPException(422, "manifest must be an absolute path to a YAML file")
        if not path.is_file():
            raise HTTPException(422, f"manifest not found: {path}")
        return path.resolve()

    @api.get(
        "/admin/projects", response_model=list[ProjectAdminOut], operation_id="listAdminProjects"
    )
    def admin_projects(request: Request) -> list[ProjectAdminOut]:
        require_admin(request)
        return [project_out(p) for p in deps.registry.load(include_archived=True).projects]

    @api.post(
        "/admin/projects", response_model=ProjectAdminOut, status_code=201,
        operation_id="createProject",
    )  # fmt: skip
    def create_project(
        request: Request, body: ProjectIn, x_csrf_token: str = Header("")
    ) -> ProjectAdminOut:
        admin_csrf(request, x_csrf_token)
        project = Project(
            id=body.id, name=body.name, manifest=manifest_path(body.manifest), team=body.team,
            repo=body.repo, access=frozenset(body.access),
        )  # fmt: skip
        try:
            deps.registry.create(project)
        except ProjectError as exc:
            raise HTTPException(409, str(exc)) from None
        deps.admin.append_event(who_of(request), "project.created", deps.now(), project.id)
        return project_out(project)

    @api.put("/admin/projects/{pid}", response_model=ProjectAdminOut, operation_id="updateProject")
    def update_project(
        request: Request, pid: str, body: ProjectUpdate, x_csrf_token: str = Header("")
    ) -> ProjectAdminOut:
        admin_csrf(request, x_csrf_token)
        project = Project(
            id=pid, name=body.name, manifest=manifest_path(body.manifest), team=body.team,
            repo=body.repo, access=frozenset(body.access),
        )  # fmt: skip
        try:
            deps.registry.update(project)
        except ProjectError as exc:
            raise HTTPException(404, str(exc)) from None
        deps.admin.append_event(who_of(request), "project.updated", deps.now(), pid)
        return project_out(project)

    @api.get("/registry/templates", response_model=list[TemplateOut], operation_id="listTemplates")
    def list_templates(request: Request) -> list[TemplateOut]:
        """List Golden Path templates available for Day-0 onboarding."""
        deps.session(request)
        return [
            TemplateOut(
                id=t.id,
                name=t.name,
                description=t.description,
                pipelines=list(t.pipelines),
                source=t.source,
            )
            for t in TEMPLATE_CATALOG
        ]

    @api.post(
        "/projects/onboard",
        response_model=OnboardOut,
        status_code=201,
        operation_id="onboardProject",
    )
    def onboard_project(
        request: Request, body: OnboardIn, x_csrf_token: str = Header("")
    ) -> OnboardOut:
        """Day-0 onboarding: create a project from a Golden Path or import an existing repo."""
        admin_csrf(request, x_csrf_token)
        if body.template not in TEMPLATES:
            raise HTTPException(
                422, f"unknown template '{body.template}' (available: {', '.join(TEMPLATES)})"
            )
        state_root = os.environ.get("ASAC_STATE_DIR", "").strip()
        managed_root = (Path(state_root) / "projects") if state_root else (Path.cwd() / "projects")
        raw_target = body.target_dir.strip()
        if not raw_target:
            if body.mode == "import":
                raise HTTPException(422, "target_dir is required when importing an existing repo")
            target = (managed_root / body.id).resolve()
        else:
            target = Path(raw_target).expanduser()
            if not target.is_absolute():
                raise HTTPException(422, "target_dir must be an absolute path")
        manifest_file = target / "asac.yaml"
        files_created: list[str] = []

        def _write_error(exc: OSError) -> HTTPException:
            hint = f"{managed_root}/{body.id}"
            return HTTPException(
                422,
                f"cannot write to '{target}': {exc.strerror or exc}. "
                f"Leave target_dir empty or use a writable shared path such as '{hint}'.",
            )

        effective_exec_mode = (
            ("delegate" if deps.enqueue_runs else "assist")
            if body.execution_mode == "auto"
            else body.execution_mode
        )

        def _apply_delegate_mode(manifest_text: str) -> str:
            if effective_exec_mode != "delegate":
                return manifest_text
            raw = yaml.safe_load(manifest_text)
            if not isinstance(raw, dict):
                return manifest_text
            pipes = raw.get("pipelines")
            if isinstance(pipes, dict):
                for pipe in pipes.values():
                    steps = pipe.get("steps") if isinstance(pipe, dict) else None
                    if not isinstance(steps, dict):
                        continue
                    for step in steps.values():
                        if isinstance(step, dict) and step.get("mode", "assist") == "assist":
                            step["mode"] = "delegate"
                            step.setdefault("execution", {"runner": "docker", "fallback": "assist"})
            return str(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True))

        def _parse_forge_from_repo(raw_repo: str | None) -> dict[str, str] | None:
            cleaned = (raw_repo or "").strip()
            if not cleaned:
                return None
            # Handle SSH syntax: git@github.com:owner/repo.git
            ssh_m = re.match(r"^git@([^:/]+):(.+?)(?:\.git)?/?$", cleaned)
            if ssh_m:
                host, path = ssh_m.group(1).lower(), ssh_m.group(2).strip("/")
                remote_url = f"https://{host}/{path}.git"
            else:
                url = cleaned if "://" in cleaned else f"https://{cleaned}"
                from urllib.parse import urlparse

                parsed = urlparse(url)
                host = (parsed.hostname or "").lower()
                path = parsed.path.strip("/")
                if path.endswith(".git"):
                    path = path[:-4]
                remote_url = f"https://{host}/{path}.git" if host and path else cleaned
            if not host or "/" not in path:
                return None
            if "github" in host:
                out: dict[str, str] = {
                    "forge_kind": "github",
                    "forge_repo": path,
                    "remote_url": remote_url,
                }
                if host != "github.com":
                    out["forge_api"] = f"https://{host}/api/v3"
                return out
            if "gitlab" in host:
                out = {
                    "forge_kind": "gitlab",
                    "forge_repo": path,
                    "remote_url": remote_url,
                }
                if host != "gitlab.com":
                    out["forge_api"] = f"https://{host}/api/v4"
                return out
            return None

        forge_cfg = _parse_forge_from_repo(body.repo)

        def _ensure_vars_file(vars_file: Path) -> None:
            existing: dict[str, Any] = {}
            if vars_file.is_file():
                with suppress(Exception):
                    loaded = yaml.safe_load(vars_file.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        existing = dict(loaded)
            existing.setdefault("tool", "claude-code")
            if forge_cfg is not None:
                existing.setdefault("deliver", True)
                existing.setdefault("forge_kind", forge_cfg["forge_kind"])
                existing.setdefault("forge_repo", forge_cfg["forge_repo"])
                existing.setdefault("forge_token", "${vault.forge_token}")
                if "forge_api" in forge_cfg:
                    existing.setdefault("forge_api", forge_cfg["forge_api"])
            vars_file.write_text(
                yaml.safe_dump(existing, sort_keys=False, allow_unicode=True),
                encoding="utf-8",
            )

        if body.mode == "create":
            if manifest_file.exists():
                raise HTTPException(409, f"asac.yaml already exists in {target}")
            try:
                target.mkdir(parents=True, exist_ok=True)
                rendered = render_template(body.template, body.name)
                for rel, content in rendered.items():
                    if rel == "asac.yaml":
                        content = _apply_delegate_mode(content)
                    dest = target / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_text(content, encoding="utf-8")
                    if rel.endswith(".sh"):
                        dest.chmod(dest.stat().st_mode | 0o111)
                    files_created.append(rel)
                gitignore = target / ".gitignore"
                if not gitignore.exists():
                    gitignore.write_text(".asac-state/\nasac.vars.yaml\n", encoding="utf-8")
                    files_created.append(".gitignore")
                _ensure_vars_file(target / "asac.vars.yaml")
            except OSError as exc:
                raise _write_error(exc) from None
            if not (target / ".git").exists():
                git_env = {
                    **os.environ,
                    "GIT_AUTHOR_NAME": "ASAC Portal",
                    "GIT_AUTHOR_EMAIL": "asac@local",
                    "GIT_COMMITTER_NAME": "ASAC Portal",
                    "GIT_COMMITTER_EMAIL": "asac@local",
                }
                with suppress(OSError, subprocess.SubprocessError):
                    subprocess.run(  # noqa: S603, S607 - fixed git argv, no shell
                        ["git", "init", "-b", "main"],
                        cwd=target,
                        check=True,
                        capture_output=True,
                        env=git_env,
                    )
                    if forge_cfg is not None:
                        subprocess.run(  # noqa: S603, S607
                            ["git", "remote", "add", "origin", forge_cfg["remote_url"]],
                            cwd=target,
                            check=False,
                            capture_output=True,
                            env=git_env,
                        )
                    subprocess.run(  # noqa: S603, S607
                        ["git", "add", "-A"],
                        cwd=target,
                        check=True,
                        capture_output=True,
                        env=git_env,
                    )
                    subprocess.run(  # noqa: S603, S607
                        ["git", "commit", "-m", f"chore: bootstrap {body.id} ({body.template})"],
                        cwd=target,
                        check=True,
                        capture_output=True,
                        env=git_env,
                    )
        else:
            if not target.is_dir():
                raise HTTPException(422, f"target_dir does not exist: {target}")
            if not manifest_file.is_file():
                try:
                    rendered = render_template(body.template, body.name)
                    for rel, content in rendered.items():
                        if rel == "asac.yaml":
                            content = _apply_delegate_mode(content)
                        dest = target / rel
                        if not dest.exists():
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            dest.write_text(content, encoding="utf-8")
                            if rel.endswith(".sh"):
                                dest.chmod(dest.stat().st_mode | 0o111)
                            files_created.append(rel)
                except OSError as exc:
                    raise _write_error(exc) from None
            if forge_cfg is not None:
                with suppress(OSError):
                    _ensure_vars_file(target / "asac.vars.yaml")

        try:
            load_manifest(manifest_file)
        except Exception as exc:
            raise HTTPException(422, f"invalid manifest: {exc}") from None

        project = Project(
            id=body.id,
            name=body.name,
            manifest=manifest_file.resolve(),
            team=body.team,
            repo=body.repo,
            access=frozenset(body.access),
        )
        try:
            deps.registry.create(project)
        except ProjectError as exc:
            raise HTTPException(409, str(exc)) from None
        action = "project.onboarded" if body.mode == "create" else "project.imported"
        deps.admin.append_event(
            who_of(request),
            action,
            deps.now(),
            f"{project.id} template={body.template} files={len(files_created)}",
        )
        return OnboardOut(
            project=project_out(project),
            status="active" if body.mode == "create" else "imported",
            files_created=sorted(files_created),
        )

    # --- L9 Governed Memory & SDD Spec Studio (Phase 2 bis) ---------------------------------

    MEMORY_APPROVERS = frozenset({"tech_lead", "owner", "admin"})
    SPEC_CONTRIBUTORS = frozenset({"product_owner", "developer", "tech_lead", "owner", "admin"})

    def _sdd_store() -> SqliteSddMemoryStore:
        if deps.sdd_memory is None:
            raise HTTPException(503, "SDD & Memory store is not configured")
        return deps.sdd_memory

    def _mem_out(m: MemoryProposal) -> MemoryProposalOut:
        return MemoryProposalOut(**m.__dict__)

    def _spec_out(s: SpecSession) -> SpecSessionOut:
        return SpecSessionOut(
            spec_id=s.spec_id,
            project_id=s.project_id,
            source_ref=s.source_ref,
            title=s.title,
            spec_level=s.spec_level,
            active_skills=list(s.active_skills),
            status=s.status,
            spec_sha256=s.spec_sha256,
            intent_md=s.intent_md,
            spec_md=s.spec_md,
            plan_md=s.plan_md,
            run_id=s.run_id,
            cost_usd=s.cost_usd,
            created_by=s.created_by,
            created_at=s.created_at,
            updated_at=s.updated_at,
        )

    def _spec_detail_out(
        s: SpecSession, msgs: list[SpecMessage], qs: list[SpecQuestion]
    ) -> SpecDetailOut:
        return SpecDetailOut(
            session=_spec_out(s),
            messages=[
                SpecMessageOut(seq=m.seq, author=m.author, role=m.role, content=m.content, at=m.at)
                for m in msgs
            ],
            questions=[
                SpecQuestionOut(
                    question_id=q.question_id,
                    code=q.code,
                    title=q.title,
                    body=q.body,
                    owner_role=q.owner_role,
                    recommendation=q.recommendation,
                    status=q.status,
                    decision=q.decision,
                    decided_by=q.decided_by,
                    decided_at=q.decided_at,
                    message_seq=q.message_seq,
                    escalated_by=q.escalated_by,
                )
                for q in qs
            ],
        )

    def _require_csrf(data: dict[str, Any], csrf: str) -> None:
        if not secrets.compare_digest(str(data.get("csrf", "")), csrf):
            raise HTTPException(403, "invalid CSRF token")

    @api.get("/memory", response_model=list[MemoryProposalOut], operation_id="listOrgMemory")
    def list_org_memory(
        request: Request, status: MemoryStatus | None = None
    ) -> list[MemoryProposalOut]:
        _, data = deps.session(request)
        d = deps.directory()
        claims = user_roles(data)
        visible_ids = {p.id for p in d.projects if deps.visible(p, d, claims)}
        items = _sdd_store().list_memory(status=status)
        return [_mem_out(m) for m in items if m.scope == "org" or m.project_id in visible_ids]

    @api.get(
        "/projects/{pid}/memory",
        response_model=list[MemoryProposalOut],
        operation_id="listProjectMemory",
    )
    def list_project_memory(
        request: Request, pid: str, status: MemoryStatus | None = None
    ) -> list[MemoryProposalOut]:
        _, project, _, _ = deps.scope(request, pid)
        return [_mem_out(m) for m in _sdd_store().list_memory(project_id=project.id, status=status)]

    @api.post(
        "/projects/{pid}/memory",
        response_model=MemoryProposalOut,
        status_code=201,
        operation_id="proposeMemory",
    )
    def propose_memory(
        request: Request,
        pid: str,
        body: MemoryProposalIn,
        x_csrf_token: str = Header(""),
    ) -> MemoryProposalOut:
        data, project, _, roles = deps.scope(request, pid)
        _require_csrf(data, x_csrf_token)
        claims = user_roles(data)
        if not ((roles | claims) & SPEC_CONTRIBUTORS):
            raise HTTPException(403, "proposing memory notes requires a contributor role")
        if body.scope == "org" and "admin" not in claims:
            raise HTTPException(403, "org-scoped memory notes require admin role")
        item = _sdd_store().propose_memory(
            project_id=project.id,
            title=body.title,
            body=body.body,
            at=deps.now(),
            scope=body.scope,
            category=body.category,
            source_run_id=body.source_run_id,
            source_step=body.source_step,
            source_sha=body.source_sha,
            review_due_at=body.review_due_at,
        )
        deps.admin.append_event(
            who_of(request), "memory.proposed", deps.now(), f"{project.id}: {item.memory_id}"
        )
        return _mem_out(item)

    def _decide_memory_item(
        request: Request,
        memory_id: str,
        decision: Literal["approved", "dismissed"],
        csrf: str,
    ) -> MemoryProposalOut:
        _, data = deps.session(request)
        _require_csrf(data, csrf)
        claims = user_roles(data)
        store = _sdd_store()
        existing = store.get_memory(memory_id)
        if existing is None:
            raise HTTPException(404, "unknown memory proposal")
        d = deps.directory()
        proj = next((p for p in d.projects if p.id == existing.project_id), None)
        proj_roles = deps.roles_in(proj, d, claims) if proj is not None else set()
        if not ((proj_roles | claims) & MEMORY_APPROVERS):
            raise HTTPException(403, "deciding memory proposals requires tech_lead, owner or admin")
        who = who_of(request)
        updated = store.decide_memory(memory_id, decision, who, deps.now())
        assert updated is not None
        deps.admin.append_event(
            who, f"memory.{decision}", deps.now(), f"{existing.project_id}: {memory_id}"
        )
        return _mem_out(updated)

    @api.post(
        "/memory/{memory_id}/approve",
        response_model=MemoryProposalOut,
        operation_id="approveMemory",
    )
    def approve_memory(
        request: Request, memory_id: str, x_csrf_token: str = Header("")
    ) -> MemoryProposalOut:
        return _decide_memory_item(request, memory_id, "approved", x_csrf_token)

    @api.post(
        "/memory/{memory_id}/dismiss",
        response_model=MemoryProposalOut,
        operation_id="dismissMemory",
    )
    def dismiss_memory(
        request: Request, memory_id: str, x_csrf_token: str = Header("")
    ) -> MemoryProposalOut:
        return _decide_memory_item(request, memory_id, "dismissed", x_csrf_token)

    @api.get(
        "/projects/{pid}/specs",
        response_model=list[SpecSessionOut],
        operation_id="listSpecs",
    )
    def list_specs(request: Request, pid: str) -> list[SpecSessionOut]:
        _, project, _, _ = deps.scope(request, pid)
        return [_spec_out(s) for s in _sdd_store().list_specs(project.id)]

    def _run_grill_turn(
        project: Project,
        spec_id: str,
        user_message: str,
        *,
        who: str,
        is_initial: bool,
        grill_mode: GrillMode = "grill",
        resolver_roles: frozenset[str] = frozenset(),
    ) -> None:
        if deps.spec_griller is None:
            return
        detail = _sdd_store().get_spec(spec_id)
        if detail is None:
            return
        session, messages, questions = detail
        manifest = load_manifest(project.manifest)
        vars_values: dict[str, Any] = {}
        vars_path = project.manifest.parent / "asac.vars.yaml"
        if vars_path.is_file():
            with suppress(Exception):
                from asac.loader.load import load_vars

                vars_values = dict(load_vars(vars_path).values)
        approved_memory = _sdd_store().list_memory(project_id=project.id, status="approved")
        turn = deps.spec_griller.run_turn(
            project_root=project.manifest.parent,
            manifest=manifest,
            vars_values=vars_values,
            session=session,
            messages=messages,
            questions=questions,
            approved_memory=approved_memory,
            user_message=user_message,
            is_initial=is_initial,
            grill_mode=grill_mode,
        )
        author = f"SDD Analyst (readonly · {turn.provider})"
        _sdd_store().apply_grill_turn(
            spec_id,
            author=author,
            reply=turn.reply,
            questions=tuple(
                (q.code, q.title, q.body, q.owner_role, q.recommendation) for q in turn.questions
            ),
            at=deps.now(),
            intent_md=turn.intent_md,
            spec_md=turn.spec_md,
            plan_md=turn.plan_md,
            cost_usd=turn.cost_usd,
            resolved_questions=tuple((r.code, r.decision) for r in turn.resolved_questions),
            resolved_by=who if not is_initial else None,
            resolver_roles=resolver_roles,
        )
        deps.admin.append_event(
            who,
            "spec.grilled",
            deps.now(),
            f"{project.id}: {spec_id} mode={turn.mode} grill_mode={grill_mode} "
            f"provider={turn.provider} tokens={turn.tokens} cost_usd={turn.cost_usd:.6f}",
        )

    @api.post(
        "/projects/{pid}/specs",
        response_model=SpecDetailOut,
        status_code=201,
        operation_id="createSpec",
    )
    def create_spec(
        request: Request, pid: str, body: SpecCreateIn, x_csrf_token: str = Header("")
    ) -> SpecDetailOut:
        data, project, _, roles = deps.scope(request, pid)
        _require_csrf(data, x_csrf_token)
        if not ((roles | user_roles(data)) & SPEC_CONTRIBUTORS):
            raise HTTPException(
                403, "creating an SDD session requires product_owner, developer, or admin"
            )
        who = who_of(request)
        session = _sdd_store().create_spec(
            project_id=project.id,
            title=body.title,
            request_text=body.request,
            created_by=who,
            at=deps.now(),
            source_ref=body.source_ref,
            spec_level=body.spec_level,
            active_skills=tuple(body.active_skills or ["grill-me"]),
            seed_defaults=(deps.spec_griller is None),
        )
        deps.admin.append_event(who, "spec.created", deps.now(), f"{project.id}: {session.spec_id}")
        _run_grill_turn(project, session.spec_id, body.request, who=who, is_initial=True)
        detail = _sdd_store().get_spec(session.spec_id)
        assert detail is not None
        return _spec_detail_out(*detail)

    @api.get(
        "/projects/{pid}/specs/{spec_id}",
        response_model=SpecDetailOut,
        operation_id="getSpec",
    )
    def get_spec(request: Request, pid: str, spec_id: str) -> SpecDetailOut:
        _, project, _, _ = deps.scope(request, pid)
        detail = _sdd_store().get_spec(spec_id)
        if detail is None or detail[0].project_id != project.id:
            raise HTTPException(404, "unknown spec session")
        return _spec_detail_out(*detail)

    @api.post(
        "/projects/{pid}/specs/{spec_id}/messages",
        response_model=SpecDetailOut,
        operation_id="postSpecMessage",
    )
    def post_spec_message(
        request: Request,
        pid: str,
        spec_id: str,
        body: SpecMessageIn,
        x_csrf_token: str = Header(""),
    ) -> SpecDetailOut:
        data, project, _, roles = deps.scope(request, pid)
        _require_csrf(data, x_csrf_token)
        if not ((roles | user_roles(data)) & SPEC_CONTRIBUTORS):
            raise HTTPException(403, "read-only role cannot post messages in Spec Studio")
        detail = _sdd_store().get_spec(spec_id)
        if detail is None or detail[0].project_id != project.id:
            raise HTTPException(404, "unknown spec session")
        who = who_of(request)
        _sdd_store().add_spec_message(
            spec_id,
            author=who,
            role="dev" if ("tech_lead" in roles or "developer" in roles) else "user",
            content=body.content,
            at=deps.now(),
            spec_md=body.spec_md,
            intent_md=body.intent_md,
            plan_md=body.plan_md,
        )
        if (
            deps.spec_griller is not None
            and body.content.strip()
            and body.spec_md is None
            and body.intent_md is None
            and body.plan_md is None
        ):
            _run_grill_turn(
                project,
                spec_id,
                body.content,
                who=who,
                is_initial=False,
                resolver_roles=frozenset(roles | user_roles(data)),
            )
        refreshed = _sdd_store().get_spec(spec_id)
        assert refreshed is not None
        return _spec_detail_out(*refreshed)

    @api.post(
        "/projects/{pid}/specs/{spec_id}/grill",
        response_model=SpecDetailOut,
        operation_id="regrillSpec",
    )
    def regrill_spec(
        request: Request,
        pid: str,
        spec_id: str,
        body: SpecGrillIn | None = None,
        x_csrf_token: str = Header(""),
    ) -> SpecDetailOut:
        """Run an on-demand readonly AI grill-me or Red-team challenge round (D5)."""
        data, project, _, roles = deps.scope(request, pid)
        _require_csrf(data, x_csrf_token)
        if not ((roles | user_roles(data)) & SPEC_CONTRIBUTORS):
            raise HTTPException(403, "read-only role cannot trigger AI grilling in Spec Studio")
        detail = _sdd_store().get_spec(spec_id)
        if detail is None or detail[0].project_id != project.id:
            raise HTTPException(404, "unknown spec session")
        mode: GrillMode = body.mode if body is not None else "grill"
        prompt_msg = (
            "Challenge this specification as devil's advocate: hunt for hidden edge cases, "
            "validation/security gaps, or conflicts with existing repository code."
            if mode == "challenge"
            else "Review all resolved decisions, open questions, approved memory, and repo code; "
            "surface any remaining ambiguity or update INTENT.md, SPEC.md, and PLAN.md."
        )
        _run_grill_turn(
            project,
            spec_id,
            prompt_msg,
            who=who_of(request),
            is_initial=False,
            grill_mode=mode,
            resolver_roles=frozenset(roles | user_roles(data)),
        )
        refreshed = _sdd_store().get_spec(spec_id)
        assert refreshed is not None
        return _spec_detail_out(*refreshed)

    @api.put(
        "/projects/{pid}/specs/{spec_id}/documents",
        response_model=SpecDetailOut,
        operation_id="updateSpecDocuments",
    )
    def update_spec_documents(
        request: Request,
        pid: str,
        spec_id: str,
        body: SpecDocumentsIn,
        x_csrf_token: str = Header(""),
    ) -> SpecDetailOut:
        """Directly edit INTENT.md / SPEC.md / PLAN.md and recompute spec_sha256 if ready (D5)."""
        data, project, _, roles = deps.scope(request, pid)
        _require_csrf(data, x_csrf_token)
        if not ((roles | user_roles(data)) & SPEC_CONTRIBUTORS):
            raise HTTPException(403, "read-only role cannot edit SDD documents")
        detail = _sdd_store().get_spec(spec_id)
        if detail is None or detail[0].project_id != project.id:
            raise HTTPException(404, "unknown spec session")
        who = who_of(request)
        try:
            updated = _sdd_store().update_documents(
                spec_id,
                by=who,
                at=deps.now(),
                intent_md=body.intent_md,
                spec_md=body.spec_md,
                plan_md=body.plan_md,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        if updated is None:
            raise HTTPException(404, "unknown spec session")
        deps.admin.append_event(who, "spec.document_edited", deps.now(), f"{project.id}: {spec_id}")
        refreshed = _sdd_store().get_spec(spec_id)
        assert refreshed is not None
        return _spec_detail_out(*refreshed)

    @api.post(
        "/projects/{pid}/specs/{spec_id}/questions/{qid}/resolve",
        response_model=SpecDetailOut,
        operation_id="resolveSpecQuestion",
    )
    def resolve_spec_question(
        request: Request,
        pid: str,
        spec_id: str,
        qid: str,
        body: SpecResolveIn,
        x_csrf_token: str = Header(""),
    ) -> SpecDetailOut:
        data, project, _, roles = deps.scope(request, pid)
        _require_csrf(data, x_csrf_token)
        eff_roles = roles | user_roles(data)
        if not (eff_roles & SPEC_CONTRIBUTORS):
            raise HTTPException(403, "read-only role cannot resolve SDD questions")
        detail = _sdd_store().get_spec(spec_id)
        if detail is None or detail[0].project_id != project.id:
            raise HTTPException(404, "unknown spec session")
        existing_q = _sdd_store().get_question(spec_id, qid)
        if existing_q is None:
            raise HTTPException(404, "unknown question")
        if existing_q.status == "escalated" and not (
            eff_roles & {existing_q.owner_role, "admin", "owner"}
        ):
            raise HTTPException(
                403, f"question {existing_q.code} is escalated to {existing_q.owner_role}"
            )
        who = who_of(request)
        updated = _sdd_store().resolve_question(spec_id, qid, body.decision, who, deps.now())
        if updated is None:
            raise HTTPException(404, "unknown question")
        deps.admin.append_event(
            who, "spec.question_resolved", deps.now(), f"{project.id}: {spec_id}/{qid}"
        )
        if body.continue_grill and deps.spec_griller is not None:
            _run_grill_turn(
                project,
                spec_id,
                f"Decision recorded for {existing_q.code}: {body.decision}. "
                "Ask the next single unresolved question if any remains, or confirm completion.",
                who=who,
                is_initial=False,
                resolver_roles=frozenset(eff_roles),
            )
        refreshed = _sdd_store().get_spec(spec_id)
        assert refreshed is not None
        return _spec_detail_out(*refreshed)

    @api.post(
        "/projects/{pid}/specs/{spec_id}/questions/{qid}/reopen",
        response_model=SpecDetailOut,
        operation_id="reopenSpecQuestion",
    )
    def reopen_spec_question(
        request: Request,
        pid: str,
        spec_id: str,
        qid: str,
        x_csrf_token: str = Header(""),
    ) -> SpecDetailOut:
        """Reopen a resolved question for challenge and invalidate spec_sha256 (D5)."""
        data, project, _, roles = deps.scope(request, pid)
        _require_csrf(data, x_csrf_token)
        if not ((roles | user_roles(data)) & SPEC_CONTRIBUTORS):
            raise HTTPException(403, "read-only role cannot reopen SDD questions")
        detail = _sdd_store().get_spec(spec_id)
        if detail is None or detail[0].project_id != project.id:
            raise HTTPException(404, "unknown spec session")
        who = who_of(request)
        try:
            updated = _sdd_store().reopen_question(spec_id, qid, who, deps.now())
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        if updated is None:
            raise HTTPException(404, "unknown question")
        deps.admin.append_event(
            who, "spec.question_reopened", deps.now(), f"{project.id}: {spec_id}/{qid}"
        )
        refreshed = _sdd_store().get_spec(spec_id)
        assert refreshed is not None
        return _spec_detail_out(*refreshed)

    @api.post(
        "/projects/{pid}/specs/{spec_id}/questions/{qid}/escalate",
        response_model=SpecDetailOut,
        operation_id="escalateSpecQuestion",
    )
    def escalate_spec_question(
        request: Request,
        pid: str,
        spec_id: str,
        qid: str,
        body: SpecEscalateIn,
        x_csrf_token: str = Header(""),
    ) -> SpecDetailOut:
        data, project, _, roles = deps.scope(request, pid)
        _require_csrf(data, x_csrf_token)
        eff_roles = roles | user_roles(data)
        if not (eff_roles & SPEC_CONTRIBUTORS):
            raise HTTPException(403, "read-only role cannot escalate SDD questions")
        detail = _sdd_store().get_spec(spec_id)
        if detail is None or detail[0].project_id != project.id:
            raise HTTPException(404, "unknown spec session")
        existing_q = _sdd_store().get_question(spec_id, qid)
        if existing_q is None:
            raise HTTPException(404, "unknown question")
        who = who_of(request)
        updated = _sdd_store().escalate_question(spec_id, qid, body.target_role, who, deps.now())
        if updated is None:
            raise HTTPException(404, "unknown question")
        deps.admin.append_event(
            who,
            "spec.question_escalated",
            deps.now(),
            f"{project.id}: {spec_id}/{qid} -> {body.target_role}",
        )
        if body.continue_grill and deps.spec_griller is not None:
            _run_grill_turn(
                project,
                spec_id,
                f"{existing_q.code} has been escalated asynchronously to {body.target_role}. "
                "Skip that branch for now and ask the next single independent question if any.",
                who=who,
                is_initial=False,
                resolver_roles=frozenset(eff_roles),
            )
        refreshed = _sdd_store().get_spec(spec_id)
        assert refreshed is not None
        return _spec_detail_out(*refreshed)

    @api.post(
        "/projects/{pid}/specs/{spec_id}/launch-run",
        response_model=SpecLaunchOut,
        status_code=201,
        operation_id="launchSpecRun",
    )
    def launch_spec_run(
        request: Request,
        pid: str,
        spec_id: str,
        body: SpecLaunchIn,
        x_csrf_token: str = Header(""),
    ) -> SpecLaunchOut:
        data, project, _, roles = deps.scope(request, pid)
        _require_csrf(data, x_csrf_token)
        claims = user_roles(data)
        if not ((roles | claims) & RUN_STARTERS):
            raise HTTPException(
                403, "starting a run requires developer, product_owner, owner or admin"
            )
        who = who_of(request)
        if is_service_actor(who):
            raise HTTPException(403, "service accounts cannot launch runs from Spec Studio")
        detail = _sdd_store().get_spec(spec_id)
        if detail is None or detail[0].project_id != project.id:
            raise HTTPException(404, "unknown spec session")
        spec = detail[0]
        if spec.status != "ready":
            raise HTTPException(
                422, f"spec session must be 'ready' before launching a run (is '{spec.status}')"
            )
        manifest = load_manifest(project.manifest)
        if body.pipeline not in manifest.pipelines:
            raise HTTPException(422, f"unknown pipeline '{body.pipeline}'")
        rid = body.run_id or f"run_{body.pipeline}_{spec.spec_id}"
        combined = f"{spec.spec_md}\n\n---\n\n{spec.plan_md}"
        req_data = from_text(combined, source="web", author=who)
        with deps.open_store(project) as store:
            try:
                deps.create(store, project, body.pipeline, rid, who, req_data)
            except StateError as exc:
                raise HTTPException(409, str(exc)) from None

        def _job() -> None:
            with deps.open_store(project) as s:
                deps.resume(s, project, rid)

        deps.spawn(_job)
        launched = _sdd_store().mark_spec_launched(spec_id, rid, deps.now())
        assert launched is not None
        deps.admin.append_event(
            who, "spec.launched_run", deps.now(), f"{project.id}: {spec_id} -> {rid}"
        )
        return SpecLaunchOut(spec=_spec_out(launched), run_id=rid, pipeline=body.pipeline)

    # --- L5 Multi-repo Products & Initiatives (Phase 3) -------------------------------------

    def _prod_store() -> SqliteProductStore:
        if deps.products is None:
            raise HTTPException(503, "Products store is not configured")
        return deps.products

    def _prod_out(p: Product) -> ProductOut:
        return ProductOut(
            id=p.id,
            name=p.name,
            description=p.description,
            repos=[
                ProductRepoIO(
                    project_id=r.project_id,
                    publishes=list(r.publishes),
                    consumes=list(r.consumes),
                    merge_after=list(r.merge_after),
                )
                for r in p.repos
            ],
            waves=compute_waves(p.repos),
            source_mode=p.source_mode,
            created_at=p.created_at,
        )

    def _init_out(p: Product, init: Initiative) -> InitiativeOut:
        children: list[InitiativeChildOut] = []
        for c in init.children:
            ok, blockers = check_merge_allowed(p, init, c.project_id)
            children.append(
                InitiativeChildOut(
                    project_id=c.project_id,
                    run_id=c.run_id,
                    wave=c.wave,
                    status=c.status,
                    pr_url=c.pr_url,
                    merged_sha=c.merged_sha,
                    contract_digest_used=c.contract_digest_used,
                    can_merge=ok and c.status != "merged",
                    merge_blockers=blockers,
                )
            )
        return InitiativeOut(
            initiative_id=init.initiative_id,
            product_id=init.product_id,
            title=init.title,
            request_sha256=init.request_sha256,
            contract_digest=init.contract_digest,
            status=init.status,
            created_by=init.created_by,
            created_at=init.created_at,
            children=children,
        )

    @api.get("/products", response_model=list[ProductOut], operation_id="listProducts")
    def list_products(request: Request) -> list[ProductOut]:
        deps.session(request)
        return [_prod_out(p) for p in _prod_store().list_products()]

    @api.post("/products", response_model=ProductOut, status_code=201, operation_id="createProduct")
    def create_product(
        request: Request, body: ProductIn, x_csrf_token: str = Header("")
    ) -> ProductOut:
        admin_csrf(request, x_csrf_token)
        repos = tuple(
            ProductRepo(
                project_id=r.project_id,
                publishes=tuple(r.publishes),
                consumes=tuple(r.consumes),
                merge_after=tuple(r.merge_after),
            )
            for r in body.repos
        )
        try:
            created = _prod_store().create_product(
                Product(
                    id=body.id,
                    name=body.name,
                    description=body.description,
                    repos=repos,
                    source_mode=body.source_mode,
                ),
                deps.now(),
            )
        except ProductError as exc:
            raise HTTPException(422, str(exc)) from None
        deps.admin.append_event(who_of(request), "product.created", deps.now(), created.id)
        return _prod_out(created)

    @api.get("/products/{product_id}", response_model=ProductOut, operation_id="getProduct")
    def get_product(request: Request, product_id: str) -> ProductOut:
        deps.session(request)
        p = _prod_store().get_product(product_id)
        if p is None:
            raise HTTPException(404, "unknown product")
        return _prod_out(p)

    @api.get("/products/{product_id}/export.yaml", operation_id="exportProductYaml")
    def export_product(request: Request, product_id: str) -> Response:
        deps.session(request)
        p = _prod_store().get_product(product_id)
        if p is None:
            raise HTTPException(404, "unknown product")
        return Response(export_product_yaml(p), media_type="text/yaml; charset=utf-8")

    @api.get(
        "/products/{product_id}/initiatives",
        response_model=list[InitiativeOut],
        operation_id="listInitiatives",
    )
    def list_initiatives(request: Request, product_id: str) -> list[InitiativeOut]:
        deps.session(request)
        p = _prod_store().get_product(product_id)
        if p is None:
            raise HTTPException(404, "unknown product")
        return [_init_out(p, i) for i in _prod_store().list_initiatives(product_id)]

    @api.post(
        "/products/{product_id}/initiatives",
        response_model=InitiativeOut,
        status_code=201,
        operation_id="createInitiative",
    )
    def create_initiative(
        request: Request,
        product_id: str,
        body: InitiativeIn,
        x_csrf_token: str = Header(""),
    ) -> InitiativeOut:
        _, data = deps.session(request)
        _require_csrf(data, x_csrf_token)
        claims = user_roles(data)
        if not (claims & RUN_STARTERS):
            raise HTTPException(
                403, "creating an initiative requires developer, product_owner, or admin"
            )
        p = _prod_store().get_product(product_id)
        if p is None:
            raise HTTPException(404, "unknown product")
        who = who_of(request)
        try:
            init = _prod_store().create_initiative(
                product_id=product_id,
                title=body.title,
                request_text=body.request,
                created_by=who,
                at=deps.now(),
                contract_text=body.contract,
            )
        except ProductError as exc:
            raise HTTPException(422, str(exc)) from None
        deps.admin.append_event(
            who, "initiative.created", deps.now(), f"{product_id}: {init.initiative_id}"
        )
        return _init_out(p, init)

    @api.post(
        "/products/{product_id}/initiatives/{init_id}/reconcile",
        response_model=InitiativeOut,
        operation_id="reconcileInitiative",
    )
    def reconcile_initiative(
        request: Request, product_id: str, init_id: str, x_csrf_token: str = Header("")
    ) -> InitiativeOut:
        _, data = deps.session(request)
        _require_csrf(data, x_csrf_token)
        p = _prod_store().get_product(product_id)
        if p is None:
            raise HTTPException(404, "unknown product")
        try:
            updated = _prod_store().reconcile(init_id)
        except ProductError as exc:
            raise HTTPException(404, str(exc)) from None
        deps.admin.append_event(who_of(request), "initiative.reconciled", deps.now(), init_id)
        return _init_out(p, updated)

    @api.post(
        "/products/{product_id}/initiatives/{init_id}/children/{project_id}/record-merge",
        response_model=InitiativeOut,
        operation_id="recordChildMerge",
    )
    def record_child_merge(
        request: Request,
        product_id: str,
        init_id: str,
        project_id: str,
        body: RecordMergeIn,
        x_csrf_token: str = Header(""),
    ) -> InitiativeOut:
        _, data = deps.session(request)
        _require_csrf(data, x_csrf_token)
        p = _prod_store().get_product(product_id)
        if p is None:
            raise HTTPException(404, "unknown product")
        try:
            updated = _prod_store().record_child_merge(
                init_id, project_id, body.merged_sha, body.pr_url
            )
        except ProductError as exc:
            raise HTTPException(409, str(exc)) from None
        deps.admin.append_event(
            who_of(request),
            "initiative.child_merged",
            deps.now(),
            f"{init_id}/{project_id} sha={body.merged_sha[:12]}",
        )
        return _init_out(p, updated)

    # --- Web <-> CLI Escape Hatches under R1 (Phase 4) --------------------------------------

    @api.post(
        "/projects/{pid}/runs/{run_id}/takeover",
        response_model=TakeoverBundleOut,
        operation_id="takeoverRun",
    )
    def takeover_run(
        request: Request, pid: str, run_id: str, x_csrf_token: str = Header("")
    ) -> TakeoverBundleOut:
        """Hand a portal run over to the developer's local CLI (outbound pull under R1)."""
        data, project, _, roles = deps.scope(request, pid)
        _require_csrf(data, x_csrf_token)
        if not ((roles | user_roles(data)) & RUN_STARTERS):
            raise HTTPException(403, "taking over a run requires developer, owner or admin")
        who = who_of(request)
        with deps.open_store(project) as store:
            try:
                rec = store.get_run(run_id)
            except NotFound:
                raise HTTPException(404, "unknown run") from None
            rows = store.audit(run_id)
            rs = RunState(rows)
            steps = store.list_steps(run_id)
            active_step = next(
                (sid for sid, st in steps.items() if st not in ("completed", "pending")),
                next(iter(steps), None),
            )
            store.append_audit(
                run_id,
                who,
                "run.handoff_local",
                deps.now(),
                step_id=active_step,
                detail=f"branch={rs.branch or '-'} base={rs.base_sha or '-'}",
            )
        cli_cmd = f"asac checkout {run_id} --project {project.id}"
        return TakeoverBundleOut(
            run_id=run_id,
            project_id=project.id,
            pipeline=rec.pipeline,
            branch=rs.branch,
            base_sha=rs.base_sha,
            step_id=active_step,
            request_title=rs.request.title if rs.request else "",
            cli_command=cli_cmd,
        )

    @api.post(
        "/projects/{pid}/runs/{run_id}/submit",
        response_model=RemoteSubmitOut,
        operation_id="remoteSubmitRun",
    )
    def remote_submit_run(
        request: Request,
        pid: str,
        run_id: str,
        body: RemoteSubmitIn,
        x_csrf_token: str = Header(""),
    ) -> RemoteSubmitOut:
        """Accept a commit pushed from a workstation and trigger mandatory worker P8 replay."""
        data, project, _, roles = deps.scope(request, pid)
        _require_csrf(data, x_csrf_token)
        if not ((roles | user_roles(data)) & RUN_STARTERS):
            raise HTTPException(403, "submitting a run requires developer, owner or admin")
        who = who_of(request)
        with deps.open_store(project) as store:
            try:
                store.get_run(run_id)
            except NotFound:
                raise HTTPException(404, "unknown run") from None
            store.append_audit(
                run_id,
                who,
                "step.submitted_remote",
                deps.now(),
                step_id=body.step_id,
                detail=f"sha={body.commit_sha} assurance=declared note={body.note}".strip(),
            )

        def _verify_and_resume() -> None:
            with deps.open_store(project) as s:
                deps.resume(s, project, run_id)

        deps.spawn(_verify_and_resume)
        return RemoteSubmitOut(
            run_id=run_id,
            project_id=project.id,
            commit_sha=body.commit_sha,
            verification_status="queued_for_worker_p8",
        )

    @api.post("/admin/projects/{pid}/archive", status_code=204, operation_id="archiveProject")
    def archive_project(request: Request, pid: str, x_csrf_token: str = Header("")) -> None:
        _set_archived(request, pid, x_csrf_token, True)

    @api.post("/admin/projects/{pid}/restore", status_code=204, operation_id="restoreProject")
    def restore_project(request: Request, pid: str, x_csrf_token: str = Header("")) -> None:
        _set_archived(request, pid, x_csrf_token, False)

    def _set_archived(request: Request, pid: str, csrf: str, archived: bool) -> None:
        admin_csrf(request, csrf)
        try:
            deps.registry.set_archived(pid, archived)
        except ProjectError as exc:
            raise HTTPException(404, str(exc)) from None
        deps.admin.append_event(
            who_of(request), "project.archived" if archived else "project.restored",
            deps.now(), pid,
        )  # fmt: skip

    @api.put("/admin/organization", response_model=OrganizationIO, operation_id="setOrganization")
    def set_organization(
        request: Request, body: OrganizationIO, x_csrf_token: str = Header("")
    ) -> OrganizationIO:
        admin_csrf(request, x_csrf_token)
        deps.registry.set_organization(body.name, frozenset(body.org_roles))
        deps.admin.append_event(
            who_of(request), "organization.updated", deps.now(),
            f"{body.name}; org_roles={','.join(sorted(body.org_roles))}",
        )  # fmt: skip
        return body

    @api.get("/admin/organization", response_model=OrganizationIO, operation_id="getOrganization")
    def get_organization(request: Request) -> OrganizationIO:
        require_admin(request)
        d = deps.registry.load()
        return OrganizationIO(name=d.organization, org_roles=sorted(d.org_roles))

    @api.get(
        "/projects/{pid}/mappings", response_model=list[MappingOut], operation_id="listMappings"
    )
    def list_mappings(request: Request, pid: str) -> list[MappingOut]:
        mapping_guard(request, pid, None)
        return [MappingOut(claim=m.claim, role=m.role) for m in deps.admin.list_mappings(pid)]

    @api.post(
        "/projects/{pid}/mappings",
        response_model=MappingOut,
        status_code=201,
        operation_id="addMapping",
    )
    def add_mapping(
        request: Request, pid: str, body: MappingIn, x_csrf_token: str = Header("")
    ) -> MappingOut:
        mapping_guard(request, pid, x_csrf_token)
        assert body.role in PROJECT_ROLES
        if not deps.admin.add_mapping(Mapping(body.claim, pid, body.role)):
            raise HTTPException(409, "that mapping already exists")
        deps.admin.append_event(
            who_of(request), "mapping.added", deps.now(), f"{pid}: {body.claim} -> {body.role}"
        )
        return MappingOut(claim=body.claim, role=body.role)

    @api.delete(
        "/projects/{pid}/mappings/{claim}/{role}", status_code=204, operation_id="removeMapping"
    )
    def remove_mapping(
        request: Request, pid: str, claim: str, role: str, x_csrf_token: str = Header("")
    ) -> None:
        mapping_guard(request, pid, x_csrf_token)
        if not deps.admin.remove_mapping(Mapping(claim, pid, role)):
            raise HTTPException(404, "no such mapping")
        deps.admin.append_event(
            who_of(request), "mapping.removed", deps.now(), f"{pid}: {claim} -> {role}"
        )

    # --- pipeline editor: drafts live in the portal, git is written only by "propose" ---------

    def editor_guard(
        request: Request, pid: str, csrf: str | None
    ) -> tuple[Project, Forge, set[str]]:
        data, project, _, roles = deps.scope(request, pid)
        if csrf is not None and not secrets.compare_digest(str(data.get("csrf", "")), csrf):
            raise HTTPException(403, "invalid CSRF token")
        if csrf is not None and not (roles & PIPELINE_EDITORS or "admin" in user_roles(data)):
            raise HTTPException(403, "editing the pipeline requires developer, owner or admin")
        forge = deps.forge(project)
        if forge is None:
            raise HTTPException(409, "no forge is configured for this project (see Variables)")
        return project, forge, roles

    def forge_call[T](fn: Callable[[], T]) -> T:
        try:
            return fn()
        except ForgeNotFound as exc:
            raise HTTPException(404, str(exc)) from None
        except Unsupported as exc:
            raise HTTPException(409, str(exc)) from None
        except ForgeError as exc:
            raise HTTPException(502, str(exc)) from None

    def draft_out(d: Draft) -> DraftOut:
        return DraftOut(
            id=d.id, status=d.status, path=d.path, base_sha=d.base_sha, content=d.content,
            author=d.author_name, created_at=d.created_at, updated_at=d.updated_at,
            branch=d.branch, change_request_url=d.cr_url,
            diff=unified_diff(d.base_content, d.content, d.path),
        )  # fmt: skip

    def load_draft(project: Project, draft_id: str) -> Draft:
        d = deps.drafts.get(project.id, draft_id)
        if d is None:
            raise HTTPException(404, "no such draft")
        return d

    @api.get(
        "/projects/{pid}/pipeline/source",
        response_model=SourceOut,
        operation_id="getPipelineSource",
    )
    def pipeline_source(request: Request, pid: str) -> SourceOut:
        _, forge, _ = editor_guard(request, pid, None)
        branch = forge_call(forge.default_branch)
        f = forge_call(lambda: forge.read_file(PIPELINE_FILE, branch))
        return SourceOut(path=f.path, content=f.content, commit=f.commit, branch=branch)

    @api.post(
        "/projects/{pid}/pipeline/validate",
        response_model=ValidateOut,
        operation_id="validatePipeline",
    )
    def validate_pipeline(request: Request, pid: str, body: ValidateIn) -> ValidateOut:
        project = deps.scope(request, pid)[1]
        found = validate_text(body.content, project.manifest.parent)
        pipes: list[PipelineOut] = []
        try:  # the graph follows the text as long as the structure parses
            data = yaml.safe_load(body.content)
            pipes = outline(Manifest.model_validate(data))
        except Exception:  # noqa: BLE001 - findings already say what is wrong
            pass
        return ValidateOut(
            ok=not has_errors(found),
            findings=[FindingOut(**vars(f)) for f in found],
            pipelines=pipes,
        )

    @api.get(
        "/projects/{pid}/pipeline/drafts", response_model=list[DraftOut], operation_id="listDrafts"
    )
    def list_drafts(request: Request, pid: str) -> list[DraftOut]:
        project = deps.scope(request, pid)[1]
        return [draft_out(d) for d in deps.drafts.list(project.id)]

    @api.post(
        "/projects/{pid}/pipeline/drafts",
        response_model=DraftOut,
        status_code=201,
        operation_id="createDraft",
    )
    def create_draft(
        request: Request, pid: str, body: ValidateIn, x_csrf_token: str = Header("")
    ) -> DraftOut:
        project, forge, _ = editor_guard(request, pid, x_csrf_token)
        base = forge_call(lambda: forge.read_file(PIPELINE_FILE))
        user = deps.session(request)[1]["user"]
        now = deps.now()
        d = Draft(
            id=secrets.token_hex(4), project_id=project.id, path=base.path, base_sha=base.commit,
            base_content=base.content, content=body.content, status="draft",
            author_sub=user["sub"], author_name=user["name"],
            author_email=f"{user['sub']}@users.noreply.asac", created_at=now, updated_at=now,
        )  # fmt: skip
        deps.drafts.create(d)
        deps.admin.append_event(who_of(request), "pipeline.draft_created", now, f"{pid}: {d.id}")
        return draft_out(d)

    @api.get(
        "/projects/{pid}/pipeline/drafts/{draft_id}",
        response_model=DraftOut,
        operation_id="getDraft",
    )
    def get_draft(request: Request, pid: str, draft_id: str) -> DraftOut:
        project = deps.scope(request, pid)[1]
        d = load_draft(project, draft_id)
        forge = deps.forge(project)
        if forge is not None and d.status == "proposed":
            d = forge_call(lambda: refresh(d, forge, deps.drafts, deps.now()))
        return draft_out(d)

    @api.put(
        "/projects/{pid}/pipeline/drafts/{draft_id}",
        response_model=DraftOut,
        operation_id="saveDraft",
    )
    def save_draft(
        request: Request, pid: str, draft_id: str, body: ValidateIn, x_csrf_token: str = Header("")
    ) -> DraftOut:
        project, _, _ = editor_guard(request, pid, x_csrf_token)
        d = load_draft(project, draft_id)
        sub = deps.session(request)[1]["user"]["sub"]
        if d.author_sub != sub:
            raise HTTPException(403, "only the author can change a draft")
        if d.status != "draft":
            raise HTTPException(409, f"draft is already {d.status}")
        from dataclasses import replace

        d = replace(d, content=body.content, updated_at=deps.now())
        deps.drafts.update(d)
        return draft_out(d)

    @api.post(
        "/projects/{pid}/pipeline/drafts/{draft_id}/propose",
        response_model=DraftOut,
        responses={409: {"model": ConflictOut}},
        operation_id="proposeDraft",
    )
    def propose_draft(
        request: Request, pid: str, draft_id: str, x_csrf_token: str = Header("")
    ) -> Any:
        project, forge, _ = editor_guard(request, pid, x_csrf_token)
        d = load_draft(project, draft_id)
        sub = deps.session(request)[1]["user"]["sub"]
        if d.author_sub != sub:
            raise HTTPException(403, "only the author can propose a draft")
        try:
            target = forge_call(forge.default_branch)
            done = forge_call(
                lambda: propose(d, forge, deps.drafts, project.manifest.parent, target, deps.now())
            )
        except DraftConflict as exc:
            return JSONResponse(
                {
                    "title": "Conflict",
                    "status": 409,
                    "detail": str(exc),
                    "diff": exc.diff,
                    "current_sha": exc.current_sha,
                },
                status_code=409,
                media_type=PROBLEM,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        deps.admin.append_event(
            who_of(request), "pipeline.proposed", deps.now(), f"{pid}: {done.id} -> {done.cr_url}"
        )
        return draft_out(done)

    # --- P1.7 OCI & Built-in Skills Catalog (L8) -------------------------------------------

    @api.get(
        "/registry/skills",
        response_model=list[SkillCatalogOut],
        operation_id="listSkillsCatalog",
    )
    def list_skills_catalog(
        request: Request, q: str = Query("", max_length=120)
    ) -> list[SkillCatalogOut]:
        """List available built-in Golden Path skills and external OCI/FS registry skills (L8)."""
        deps.session(request)
        needle = q.strip().lower()
        items: list[SkillCatalogOut] = []
        seen: set[str] = set()

        # 1. External OCI registry if configured via ASAC_OCI_REGISTRY_URL
        oci_url = os.environ.get("ASAC_OCI_REGISTRY_URL", "").strip()
        if oci_url:
            with suppress(Exception):
                from asac.adapters.registry_oci import OciRegistry

                cache = Path(os.environ.get("ASAC_STATE_DIR", "/tmp")) / "oci-cache"
                reg = OciRegistry(
                    base_url=oci_url,
                    cache_dir=cache,
                    namespace=os.environ.get("ASAC_OCI_NAMESPACE", "asac"),
                    token=os.environ.get("ASAC_OCI_TOKEN") or None,
                )
                for e in reg.list_entries(needle):
                    if e.ref in seen:
                        continue
                    seen.add(e.ref)
                    items.append(
                        SkillCatalogOut(
                            ref=e.ref,
                            name=e.name,
                            kind=e.kind,
                            version=e.version,
                            source=f"oci:{oci_url}",
                            description=e.description,
                            digest=e.digest,
                            verified=bool(e.signature or e.digest),
                        )
                    )

        # 2. Local filesystem registry if ASAC_REGISTRY_DIR is configured
        fs_dir = os.environ.get("ASAC_REGISTRY_DIR", "").strip()
        if fs_dir and Path(fs_dir).is_dir():
            with suppress(Exception):
                from asac.adapters.registry_fs import FilesystemRegistry

                fs_reg = FilesystemRegistry(Path(fs_dir))
                for ref in fs_reg.search(needle):
                    if ref in seen:
                        continue
                    seen.add(ref)
                    items.append(
                        SkillCatalogOut(
                            ref=ref,
                            name=ref.split("/")[-1].split("@")[0],
                            kind="skill",
                            version=ref.split("@")[-1] if "@" in ref else "latest",
                            source="registry:fs",
                            description="Registered organization skill",
                            verified=True,
                        )
                    )

        # 3. Built-in Golden Path skills shipped with ASAC templates
        from asac.templates.render import render_template

        for tpl in TEMPLATE_CATALOG:
            with suppress(Exception):
                for rel, content in render_template(tpl.id, "sample").items():
                    if not rel.startswith(".asac/skills/") or not rel.endswith(".md"):
                        continue
                    sname = Path(rel).stem
                    ref = f"builtin://{tpl.id}/{sname}@1.0.0"
                    if ref in seen:
                        continue
                    first_line = next(
                        (ln.lstrip("# ").strip() for ln in content.splitlines() if ln.strip()),
                        f"Built-in {sname} skill",
                    )
                    hay = f"{ref} {sname} {tpl.id} {first_line}".lower()
                    if needle and needle not in hay:
                        continue
                    seen.add(ref)
                    items.append(
                        SkillCatalogOut(
                            ref=ref,
                            name=sname,
                            kind="skill",
                            version="1.0.0",
                            source=f"builtin:{tpl.id}",
                            description=first_line,
                            verified=True,
                        )
                    )
        return sorted(items, key=lambda x: (x.source.startswith("builtin:"), x.ref))

    # --- P1.5 Multi-Model Routing (L4) & Proxy Configuration -------------------------------

    @api.get(
        "/projects/{pid}/routing",
        response_model=ProjectRoutingIO,
        operation_id="getProjectRouting",
    )
    def get_project_routing(request: Request, pid: str) -> ProjectRoutingIO:
        _, project, _, _ = deps.scope(request, pid)
        vars_path = project.manifest.parent / "asac.vars.yaml"
        raw: dict[str, Any] = {}
        if vars_path.is_file():
            with suppress(Exception):
                loaded = yaml.safe_load(vars_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    raw = loaded
        cd_raw = str(raw.get("critic_distinct") or "none").strip().lower()
        critic_distinct: Literal["none", "provider", "model"] = (
            "provider" if cd_raw == "provider" else "model" if cd_raw == "model" else "none"
        )
        rules: list[RoutingRuleIO] = []
        raw_routing = raw.get("routing")
        if isinstance(raw_routing, dict):
            for step_key, cfg in raw_routing.items():
                if not isinstance(cfg, dict):
                    continue
                prov = str(cfg.get("provider") or "").strip()
                mod = str(cfg.get("model") or "").strip()
                if prov and mod:
                    rules.append(
                        RoutingRuleIO(
                            step=str(step_key),
                            provider=prov,
                            model=mod,
                            base_url=str(cfg["base_url"]).strip() if cfg.get("base_url") else None,
                            max_cost_usd=(
                                float(cfg["max_cost_usd"])
                                if cfg.get("max_cost_usd") is not None
                                else None
                            ),
                        )
                    )
        proxy_val = str(
            raw.get("llm_proxy_url") or os.environ.get("ASAC_LLM_PROXY_URL") or ""
        ).strip()
        return ProjectRoutingIO(
            project_id=project.id,
            critic_distinct=critic_distinct,
            llm_proxy_url=proxy_val or None,
            rules=rules,
        )

    @api.put(
        "/projects/{pid}/routing",
        response_model=ProjectRoutingIO,
        operation_id="putProjectRouting",
    )
    def put_project_routing(
        request: Request,
        pid: str,
        body: ProjectRoutingIO,
        x_csrf_token: str = Header(""),
    ) -> ProjectRoutingIO:
        project = vars_guard(request, pid, write=True, csrf=x_csrf_token)
        vars_path = project.manifest.parent / "asac.vars.yaml"
        existing: dict[str, Any] = {}
        if vars_path.is_file():
            with suppress(Exception):
                loaded = yaml.safe_load(vars_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    existing = dict(loaded)
        if body.critic_distinct == "none":
            existing.pop("critic_distinct", None)
        else:
            existing["critic_distinct"] = body.critic_distinct
        if body.llm_proxy_url and body.llm_proxy_url.strip():
            existing["llm_proxy_url"] = body.llm_proxy_url.strip()
        else:
            existing.pop("llm_proxy_url", None)
        if body.rules:
            routing_map: dict[str, dict[str, Any]] = {}
            for r in body.rules:
                entry: dict[str, Any] = {"provider": r.provider, "model": r.model}
                if r.base_url:
                    entry["base_url"] = r.base_url
                if r.max_cost_usd is not None:
                    entry["max_cost_usd"] = r.max_cost_usd
                routing_map[r.step] = entry
            existing["routing"] = routing_map
        else:
            existing.pop("routing", None)
        try:
            vars_path.write_text(
                yaml.safe_dump(existing, sort_keys=False, allow_unicode=True),
                encoding="utf-8",
            )
        except OSError as exc:
            raise HTTPException(
                422, f"cannot write routing config: {exc.strerror or exc}"
            ) from None
        deps.admin.append_event(
            who_of(request),
            "routing.updated",
            deps.now(),
            f"{pid}: rules={len(body.rules)} critic_distinct={body.critic_distinct}",
        )
        return ProjectRoutingIO(
            project_id=project.id,
            critic_distinct=body.critic_distinct,
            llm_proxy_url=body.llm_proxy_url.strip() if body.llm_proxy_url else None,
            rules=body.rules,
        )

    # --- P2.9 Real-time Server-Sent Events (SSE) for RunDetail & SpecStudio ----------------

    @api.get(
        "/projects/{pid}/runs/{run_id}/events",
        operation_id="streamRunEvents",
    )
    def stream_run_events(
        request: Request,
        pid: str,
        run_id: str,
        max_seconds: float = Query(30.0, ge=0.1, le=120.0),
    ) -> StreamingResponse:
        """Stream live run state updates over SSE (``text/event-stream``)."""
        _, project, _, _ = deps.scope(request, pid)
        manifest = load_manifest(project.manifest)
        has_forge, deliver_flag = _delivery_flags(project)

        def _gen() -> Iterator[str]:
            deadline = time.monotonic() + max_seconds
            last_sig: tuple[Any, ...] | None = None
            while True:
                with deps.open_store(project) as store:
                    try:
                        rec = store.get_run(run_id)
                    except NotFound:
                        yield 'event: error\ndata: {"detail":"unknown run"}\n\n'
                        return
                    pipe = manifest.pipelines.get(rec.pipeline)
                    ro = run_out(
                        store,
                        run_id,
                        topo_order(pipe.steps) if pipe else None,
                        expect_merge=has_forge and deliver_flag,
                    )
                    audit_len = len(store.audit(run_id))
                    pending_gates = sum(
                        1
                        for g in store.list_gates()
                        if g.run_id == run_id and g.status == "pending"
                    )
                sig = (
                    ro.status,
                    tuple((s.id, s.status) for s in ro.steps),
                    pending_gates,
                    audit_len,
                )
                if sig != last_sig:
                    last_sig = sig
                    payload = json.dumps(
                        {
                            "run_id": ro.run_id,
                            "status": ro.status,
                            "steps": [s.model_dump() for s in ro.steps],
                            "pending_gates": pending_gates,
                            "audit_count": audit_len,
                        }
                    )
                    yield f"event: run\ndata: {payload}\n\n"
                else:
                    yield ": keep-alive\n\n"
                if ro.status in ("completed", "killed") or time.monotonic() >= deadline:
                    return
                time.sleep(1.0)

        return StreamingResponse(
            _gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @api.post(
        "/projects/{pid}/specs/{spec_id}/messages/stream",
        operation_id="streamSpecMessage",
    )
    def stream_spec_message(
        request: Request,
        pid: str,
        spec_id: str,
        body: SpecMessageIn,
        x_csrf_token: str = Header(""),
    ) -> StreamingResponse:
        """Post a message in Spec Studio and stream AI grilling progress & chunks via SSE."""
        data, project, _, roles = deps.scope(request, pid)
        _require_csrf(data, x_csrf_token)
        if not ((roles | user_roles(data)) & SPEC_CONTRIBUTORS):
            raise HTTPException(403, "read-only role cannot post messages in Spec Studio")
        detail = _sdd_store().get_spec(spec_id)
        if detail is None or detail[0].project_id != project.id:
            raise HTTPException(404, "unknown spec session")
        who = who_of(request)
        resolver_roles = frozenset(roles | user_roles(data))

        def _gen() -> Iterator[str]:
            yield f"event: status\ndata: {json.dumps({'stage': 'recording_message'})}\n\n"
            _sdd_store().add_spec_message(
                spec_id,
                author=who,
                role="dev" if ("tech_lead" in roles or "developer" in roles) else "user",
                content=body.content,
                at=deps.now(),
                spec_md=body.spec_md,
                intent_md=body.intent_md,
                plan_md=body.plan_md,
            )
            if (
                deps.spec_griller is not None
                and body.content.strip()
                and body.spec_md is None
                and body.intent_md is None
                and body.plan_md is None
            ):
                yield f"event: status\ndata: {json.dumps({'stage': 'grilling_ai'})}\n\n"
                _run_grill_turn(
                    project,
                    spec_id,
                    body.content,
                    who=who,
                    is_initial=False,
                    resolver_roles=resolver_roles,
                )
            refreshed = _sdd_store().get_spec(spec_id)
            assert refreshed is not None
            out = _spec_detail_out(*refreshed)
            # Stream the latest assistant message in progressive chunks for immediate UI feedback.
            latest_ai = next((m.content for m in reversed(out.messages) if m.role == "agent"), "")
            if latest_ai:
                words = latest_ai.split(" ")
                step_size = max(4, len(words) // 10)
                for i in range(0, len(words), step_size):
                    chunk = " ".join(words[i : i + step_size]) + (
                        " " if i + step_size < len(words) else ""
                    )
                    yield f"event: chunk\ndata: {json.dumps({'text': chunk})}\n\n"
            yield f"event: done\ndata: {out.model_dump_json()}\n\n"

        return StreamingResponse(
            _gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return api
