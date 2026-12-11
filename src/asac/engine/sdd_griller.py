"""Live readonly SDD ``grill-me`` engine for Spec Studio.

Executes a readonly analysis turn against the project's repository and L9 approved memory using:
1. The configured CLI harness in readonly ``plan`` mode (e.g. ``claude -p --permission-mode plan``),
2. Direct LLM API call through the L4 ``routing:`` table / ``ModelGateway`` (Anthropic or
   OpenAI-compatible gateway such as LiteLLM, Envoy AI Gateway, DSI gateway, or ``asac-llm-proxy``),
3. Graceful deterministic fallback when running offline, in tests (``harness="fake"``), or when no
   LLM credential/harness is configured.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

import httpx

from asac.adapters.claude_code import parse_claude_report
from asac.adapters.sdd_memory_sqlite import MemoryProposal, SpecMessage, SpecQuestion, SpecSession
from asac.engine.routing import HttpModelGateway, RoutingError, parse_routing_table, resolve_route
from asac.model.manifest import Manifest
from asac.ports.gateway import ModelTarget
from asac.templates.render import render_template

GrillerMode = Literal["live_harness", "live_api", "deterministic_fallback"]
GrillMode = Literal["grill", "challenge"]

_IGNORED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".asac-state",
        ".asac-portal",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".archify",
        "dist",
        "build",
    }
)
_SECRET_FILENAMES = (".env", "secrets", "credentials", "id_rsa", "id_ed25519", ".pem", ".key")
_TEXT_EXTS = frozenset(
    {
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".go",
        ".rs",
        ".java",
        ".kt",
        ".yaml",
        ".yml",
        ".json",
        ".toml",
        ".md",
        ".sql",
        ".sh",
    }
)


@dataclass(frozen=True)
class GrillQuestionDraft:
    code: str
    title: str
    body: str
    owner_role: str
    recommendation: str


@dataclass(frozen=True)
class ResolvedQuestionDraft:
    code: str
    decision: str


@dataclass(frozen=True)
class GrillTurnResult:
    reply: str
    questions: tuple[GrillQuestionDraft, ...] = ()
    resolved_questions: tuple[ResolvedQuestionDraft, ...] = ()
    intent_md: str | None = None
    spec_md: str | None = None
    plan_md: str | None = None
    cost_usd: float = 0.0
    tokens: int = 0
    provider: str = "deterministic"
    mode: GrillerMode = "deterministic_fallback"


class SpecGriller(Protocol):
    def run_turn(
        self,
        *,
        project_root: Path,
        manifest: Manifest,
        vars_values: dict[str, Any],
        session: SpecSession,
        messages: list[SpecMessage],
        questions: list[SpecQuestion],
        approved_memory: list[MemoryProposal],
        user_message: str,
        is_initial: bool = False,
        grill_mode: GrillMode = "grill",
    ) -> GrillTurnResult: ...


def _is_sensitive_path(path: Path) -> bool:
    lower = path.name.lower()
    return any(tok in lower for tok in _SECRET_FILENAMES)


def collect_repo_snapshot(
    project_root: Path,
    *,
    max_files: int = 30,
    max_chars: int = 16_000,
) -> str:
    """Build a bounded, secret-safe readonly snapshot of *project_root* for API-mode grilling."""
    if not project_root.is_dir():
        return "(repository directory unavailable)"
    rel_paths: list[Path] = []
    for root, dirs, files in os.walk(project_root):
        dirs[:] = sorted(d for d in dirs if d not in _IGNORED_DIRS and not d.startswith(".git"))
        for fname in sorted(files):
            full = Path(root) / fname
            if _is_sensitive_path(full):
                continue
            rel_paths.append(full.relative_to(project_root))
            if len(rel_paths) >= 120:
                break
        if len(rel_paths) >= 120:
            break

    lines = ["## Repository file tree", *[f"- {p.as_posix()}" for p in rel_paths]]
    budget = max_chars
    included = 0
    lines.append("\n## Key file excerpts (readonly)")
    for rel in rel_paths:
        if included >= max_files or budget <= 400:
            break
        if rel.suffix.lower() not in _TEXT_EXTS:
            continue
        full = project_root / rel
        try:
            raw = full.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if not raw.strip():
            continue
        snippet = raw[: min(2400, budget)]
        lines.append(f"\n### {rel.as_posix()}\n```\n{snippet}\n```")
        budget -= len(snippet)
        included += 1
    return "\n".join(lines)


def _load_active_skills(project_root: Path, skill_names: tuple[str, ...]) -> str:
    builtin = render_template("sdd-feature", project_root.name or "project")
    blocks: list[str] = []
    for name in skill_names:
        candidates = [
            project_root / ".asac" / "skills" / f"{name}.md",
            project_root / ".claude" / "skills" / name / "SKILL.md",
        ]
        body: str | None = None
        for path in candidates:
            if path.is_file():
                body = path.read_text(encoding="utf-8").strip()
                break
        if body is None:
            builtin_key = f".asac/skills/{name}.md"
            if builtin_key in builtin:
                body = builtin[builtin_key].strip()
        if body:
            blocks.append(f"### Skill: {name}\n{body}")
    return "\n\n".join(blocks) if blocks else "Walk unresolved requirement branches with Q1, Q2..."


def build_grill_prompt(
    *,
    project_root: Path,
    session: SpecSession,
    messages: list[SpecMessage],
    questions: list[SpecQuestion],
    approved_memory: list[MemoryProposal],
    user_message: str,
    include_repo_snapshot: bool,
    grill_mode: GrillMode = "grill",
) -> str:
    """Build the structured readonly SDD ``grill-me`` prompt for the AI analyst."""
    skills_section = _load_active_skills(project_root, session.active_skills)
    memory_lines = (
        [f"- [{m.category}] **{m.title}**: {m.body}" for m in approved_memory]
        if approved_memory
        else ["- (no approved project memory yet)"]
    )
    q_lines = (
        [
            f"- {q.code} [{q.status}, owner={q.owner_role}] {q.title}: {q.body}"
            + (f" -> DECISION: {q.decision}" if q.decision else "")
            for q in questions
        ]
        if questions
        else ["- (no questions recorded yet)"]
    )
    history_lines = [f"- [{m.role}] {m.author}: {m.content}" for m in messages[-12:]]
    next_idx = len(questions) + 1

    parts = [
        "You are the ASAC SDD Analyst running in STRICT READONLY mode.",
        "Do NOT modify any files, git state, or run commands that mutate the repository.",
        "Inspect the repository code and approved project memory first — NEVER ask a question "
        "whose answer can already be verified in the codebase or approved memory.",
        "",
        "## Active SDD Skills",
        skills_section,
        "",
        "## Approved Project Memory (L9)",
        *memory_lines,
        "",
        f"## Session: {session.title} (specLevel={session.spec_level}, status={session.status})",
        f"Current INTENT.md:\n{session.intent_md}",
        f"Current SPEC.md:\n{session.spec_md}",
        f"Current PLAN.md:\n{session.plan_md}",
        "",
        "## Current Questions",
        *q_lines,
        "",
        "## Conversation History",
        *(history_lines or ["- (first turn)"]),
        "",
        f"## Latest User Input\n{user_message}",
    ]
    if include_repo_snapshot:
        parts.extend(["", collect_repo_snapshot(project_root)])

    mode_instructions = (
        [
            "## Mode: RED-TEAM CHALLENGE (Devil's Advocate)",
            "Actively challenge the current SPEC.md, INTENT.md, and PLAN.md against the codebase:",
            "- Hunt for hidden edge cases, security/validation gaps, backwards-compatibility risks,"
            " and unverified assumptions.",
            "- If you find real gaps, raise up to 1 critical new question (or up to 2 if strictly "
            "independent) so the spec is reopened until resolved.",
            "- If the spec is genuinely solid and no blocking gap remains, return `questions: []` "
            "and confirm why.",
        ]
        if grill_mode == "challenge"
        else [
            "## Mode: SOCRATIC GRILL-ME (1 Question at a Time)",
            "- Ask AT MOST ONE new question per turn (`questions` must have 0 or 1 item).",
            "- Prioritize the most impactful unresolved branch for the current user.",
            "- If a previous question is `escalated`, skip it asynchronously and ask the next "
            "independent question (do not block on the escalated branch).",
            "- Natural resolution: if the user's latest message gives a clear decision for an open "
            'question (e.g. Q1), include `{"code": "Q1", "decision": "..."}` in '
            "`resolved_questions` and ask the next question.",
            "- Challenge/debate: if the user challenges a recommendation or asks a counter-question"
            " without deciding yet, leave `resolved_questions: []`, debate constructively, and"
            " keep the open question active.",
        ]
    )

    parts.extend(
        [
            "",
            *mode_instructions,
            "",
            "## Required Output Format",
            "Return ONLY a valid JSON object (no prose outside JSON) with this exact shape:",
            "{",
            '  "reply": "Concise analyst reply in user language referencing real repo files",',
            '  "resolved_questions": [',
            '    { "code": "Q1", "decision": "Clear summary of the user decision" }',
            "  ],",
            '  "questions": [',
            "    {",
            f'      "code": "Q{next_idx}",',
            '      "title": "Short specific decision title",',
            '      "body": "Concrete question referencing existing modules/edge cases",',
            '      "owner_role": "product_owner or tech_lead",',
            '      "recommendation": "Clear recommended default"',
            "    }",
            "  ],",
            '  "intent_md": "Updated INTENT.md markdown (or null to keep current)",',
            '  "spec_md": "Updated SPEC.md markdown with ## Acceptance criteria & '
            '## Flagged concerns (or null)",',
            '  "plan_md": "Updated PLAN.md vertical slice plan (or null)"',
            "}",
            "Notes:",
            "- Only add NEW unresolved questions (do not duplicate existing question codes).",
            "- Return `questions: []` when all ambiguities are resolved.",
            "- Every question `owner_role` must be either `product_owner` or `tech_lead`.",
        ]
    )
    return "\n".join(parts)


_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", re.IGNORECASE)


def parse_grill_response(raw_text: str) -> dict[str, Any]:
    """Extract the structured JSON payload from an LLM response (fenced or raw)."""
    text = raw_text.strip()
    if not text:
        raise ValueError("empty LLM response")
    m = _CODE_FENCE_RE.search(text)
    if m:
        parsed = json.loads(m.group(1))
        if isinstance(parsed, dict):
            return parsed
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(text, i)
        except ValueError:
            continue
        if isinstance(obj, dict) and ("reply" in obj or "questions" in obj or "spec_md" in obj):
            return obj
    raise ValueError("could not find structured grill-me JSON in LLM response")


def _to_turn_result(
    payload: dict[str, Any],
    *,
    existing_codes: set[str],
    cost_usd: float,
    tokens: int,
    provider: str,
    mode: GrillerMode,
    max_questions: int = 1,
) -> GrillTurnResult:
    raw_qs = payload.get("questions") or []
    drafts: list[GrillQuestionDraft] = []
    next_num = len(existing_codes) + 1
    if isinstance(raw_qs, list):
        for item in raw_qs:
            if len(drafts) >= max_questions:
                break
            if not isinstance(item, dict):
                continue
            code = str(item.get("code") or f"Q{next_num}").strip()
            while code in existing_codes:
                next_num += 1
                code = f"Q{next_num}"
            existing_codes.add(code)
            owner = str(item.get("owner_role") or "product_owner").strip()
            if owner not in ("product_owner", "tech_lead", "developer"):
                owner = "product_owner"
            title = str(item.get("title") or "").strip()
            body = str(item.get("body") or "").strip()
            if not title or not body:
                continue
            drafts.append(
                GrillQuestionDraft(
                    code=code,
                    title=title,
                    body=body,
                    owner_role=owner,
                    recommendation=str(item.get("recommendation") or "").strip(),
                )
            )
    resolved: list[ResolvedQuestionDraft] = []
    raw_res = payload.get("resolved_questions") or []
    if isinstance(raw_res, list):
        for item in raw_res:
            if not isinstance(item, dict):
                continue
            rc = str(item.get("code") or "").strip()
            rd = str(item.get("decision") or "").strip()
            if rc and rd:
                resolved.append(ResolvedQuestionDraft(code=rc, decision=rd))
    reply = str(payload.get("reply") or "").strip() or "Spec analysis updated."
    intent_md = payload.get("intent_md")
    spec_md = payload.get("spec_md")
    plan_md = payload.get("plan_md")
    return GrillTurnResult(
        reply=reply,
        questions=tuple(drafts),
        resolved_questions=tuple(resolved),
        intent_md=str(intent_md) if isinstance(intent_md, str) and intent_md.strip() else None,
        spec_md=str(spec_md) if isinstance(spec_md, str) and spec_md.strip() else None,
        plan_md=str(plan_md) if isinstance(plan_md, str) and plan_md.strip() else None,
        cost_usd=cost_usd,
        tokens=tokens,
        provider=provider,
        mode=mode,
    )


def _fallback_turn(
    *,
    session: SpecSession,
    user_message: str,
    is_initial: bool,
    reason: str | None = None,
) -> GrillTurnResult:
    suffix = f" ({reason})" if reason else ""
    if is_initial:
        return GrillTurnResult(
            reply=(
                f"Round 1 ready{suffix}. I drafted `INTENT.md`, `SPEC.md`, and `PLAN.md`. "
                "Resolve Q1 (business) and Q2 (technical) to freeze the spec digest."
            ),
            questions=(
                GrillQuestionDraft(
                    code="Q1",
                    title="Business acceptance criteria & edge cases",
                    body=(
                        f"Confirm expected nominal and invalid-input behavior for "
                        f"'{session.title}'."
                    ),
                    owner_role="product_owner",
                    recommendation=(
                        "Reject invalid inputs with explicit validation errors; "
                        "preserve existing API."
                    ),
                ),
                GrillQuestionDraft(
                    code="Q2",
                    title="Technical design & test contract",
                    body=(
                        "Confirm module boundaries, backwards compatibility, and required "
                        "unit tests."
                    ),
                    owner_role="tech_lead",
                    recommendation=(
                        "Keep changes isolated to the vertical slice with full unit test coverage."
                    ),
                ),
            ),
            provider="deterministic",
            mode="deterministic_fallback",
        )
    snippet = user_message.strip()[:220]
    return GrillTurnResult(
        reply=(
            f"Noted{suffix}: « {snippet} ». Configure `claude` CLI or `ANTHROPIC_API_KEY` / "
            "`OPENAI_API_KEY` to enable live AI repository grilling on each message."
        ),
        questions=(),
        provider="deterministic",
        mode="deterministic_fallback",
    )


class LiveSpecGriller:
    """Default ``SpecGriller`` using readonly CLI harness, L4 API gateway, or safe fallback."""

    def __init__(
        self,
        *,
        harness: str | None = None,
        http_client: httpx.Client | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        self._harness = harness
        self._http_client = http_client
        self._timeout = timeout_seconds or float(os.environ.get("ASAC_SPEC_GRILLER_TIMEOUT", "90"))

    def _resolve_target(self, vars_values: dict[str, Any]) -> ModelTarget | None:
        rules = parse_routing_table(vars_values)
        if not rules:
            return None
        try:
            decision = resolve_route(
                rules,
                step="requirements",
                capability="specification_engineering",
                agent="analyst",
            )
            return decision.primary
        except RoutingError:
            return rules[0].target

    def _run_harness_claude(
        self,
        *,
        project_root: Path,
        prompt: str,
        target: ModelTarget | None,
        existing_codes: set[str],
        max_questions: int = 1,
    ) -> GrillTurnResult:
        argv = [
            "claude",
            "-p",
            prompt,
            "--permission-mode",
            "plan",
            "--output-format",
            "json",
        ]
        env = dict(os.environ)
        if target is not None:
            env.update(HttpModelGateway().env_for(target))
        done = subprocess.run(  # noqa: S603 - fixed argv, no shell
            argv,
            cwd=project_root,
            capture_output=True,
            text=True,
            timeout=self._timeout,
            stdin=subprocess.DEVNULL,
            env=env,
        )
        if done.returncode != 0:
            raise RuntimeError(f"claude exited {done.returncode}")
        report = parse_claude_report(done.stdout)
        if report.is_error:
            raise RuntimeError(report.result or "claude returned an error")
        payload = parse_grill_response(report.result)
        return _to_turn_result(
            payload,
            existing_codes=existing_codes,
            cost_usd=report.cost_usd or 0.0,
            tokens=report.tokens,
            provider=target.provider if target else "claude-code",
            mode="live_harness",
            max_questions=max_questions,
        )

    def _run_direct_api(
        self,
        *,
        prompt: str,
        target: ModelTarget | None,
        existing_codes: set[str],
        max_questions: int = 1,
    ) -> GrillTurnResult:
        ant_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        ant_auth = (
            os.environ.get("ANTHROPIC_AUTH_TOKEN", "").strip()
            or os.environ.get("ASAC_LLM_AUTH_TOKEN", "").strip()
        )
        oai_key = os.environ.get("OPENAI_API_KEY", "").strip()
        llm_key = os.environ.get("ASAC_LLM_API_KEY", "").strip()
        style = os.environ.get("ASAC_LLM_STYLE", "").strip().lower()
        env_model = (
            os.environ.get("ASAC_LLM_MODEL", "").strip()
            or os.environ.get("ANTHROPIC_MODEL", "").strip()
        )
        effective_model = (target.model if target else "") or env_model

        target_is_non_anthropic = target is not None and target.provider.lower() not in (
            "anthropic",
            "claude",
        )
        use_anthropic = style == "anthropic" or (
            style != "openai"
            and not target_is_non_anthropic
            and (
                bool(ant_key or ant_auth)
                or (target is not None and target.provider.lower() in ("anthropic", "claude"))
                or effective_model.lower().startswith("claude")
            )
            and bool(ant_key or ant_auth or llm_key)
        )
        client = self._http_client or httpx.Client(timeout=self._timeout)
        try:
            if use_anthropic:
                base = (
                    (target.base_url if target and target.base_url else "")
                    or os.environ.get("ASAC_LLM_BASE_URL", "")
                    or os.environ.get("ANTHROPIC_BASE_URL", "")
                    or "https://api.anthropic.com"
                ).rstrip("/")
                model = effective_model or "claude-sonnet-4-6"
                headers: dict[str, str] = {
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                }
                if ant_auth:
                    headers["authorization"] = f"Bearer {ant_auth}"
                else:
                    headers["x-api-key"] = ant_key or llm_key
                resp = client.post(
                    f"{base}/v1/messages",
                    headers=headers,
                    json={
                        "model": model,
                        "max_tokens": 2048,
                        "messages": [{"role": "user", "content": prompt}],
                    },
                )
                resp.raise_for_status()
                body = resp.json()
                blocks = body.get("content") or []
                text = "\n".join(
                    str(b.get("text", ""))
                    for b in blocks
                    if isinstance(b, dict) and b.get("type") == "text"
                )
                usage = body.get("usage") or {}
                t_in = int(usage.get("input_tokens") or 0)
                t_out = int(usage.get("output_tokens") or 0)
                in_rate = target.input_cost_per_1m if target else 3.0
                out_rate = target.output_cost_per_1m if target else 15.0
                cost = (t_in / 1_000_000.0) * in_rate + (t_out / 1_000_000.0) * out_rate
                payload = parse_grill_response(text)
                return _to_turn_result(
                    payload,
                    existing_codes=existing_codes,
                    cost_usd=round(cost, 6),
                    tokens=t_in + t_out,
                    provider=target.provider if target else "anthropic",
                    mode="live_api",
                    max_questions=max_questions,
                )

            api_key = oai_key or llm_key
            if not api_key:
                raise RuntimeError("no API key configured")
            base = (
                (target.base_url if target and target.base_url else "")
                or os.environ.get("ASAC_LLM_BASE_URL", "")
                or os.environ.get("OPENAI_BASE_URL", "")
                or "https://api.openai.com"
            ).rstrip("/")
            model = effective_model or "gpt-4o"
            resp = client.post(
                f"{base}/v1/chat/completions",
                headers={
                    "authorization": f"Bearer {api_key}",
                    "content-type": "application/json",
                },
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": prompt}],
                    "response_format": {"type": "json_object"},
                },
            )
            resp.raise_for_status()
            body = resp.json()
            choices = body.get("choices") or []
            text = (
                str(choices[0]["message"]["content"])
                if choices and isinstance(choices[0], dict)
                else ""
            )
            usage = body.get("usage") or {}
            t_in = int(usage.get("prompt_tokens") or 0)
            t_out = int(usage.get("completion_tokens") or 0)
            in_rate = target.input_cost_per_1m if target else 3.0
            out_rate = target.output_cost_per_1m if target else 15.0
            cost = (t_in / 1_000_000.0) * in_rate + (t_out / 1_000_000.0) * out_rate
            payload = parse_grill_response(text)
            return _to_turn_result(
                payload,
                existing_codes=existing_codes,
                cost_usd=round(cost, 6),
                tokens=t_in + t_out,
                provider=target.provider if target else "openai",
                mode="live_api",
                max_questions=max_questions,
            )
        finally:
            if self._http_client is None:
                client.close()

    def run_turn(
        self,
        *,
        project_root: Path,
        manifest: Manifest,
        vars_values: dict[str, Any],
        session: SpecSession,
        messages: list[SpecMessage],
        questions: list[SpecQuestion],
        approved_memory: list[MemoryProposal],
        user_message: str,
        is_initial: bool = False,
        grill_mode: GrillMode = "grill",
    ) -> GrillTurnResult:
        del manifest
        mode_pref = os.environ.get("ASAC_SPEC_GRILLER_MODE", "auto").strip().lower()
        effective_harness = self._harness or str(vars_values.get("tool") or "").strip() or None
        if mode_pref == "deterministic" or effective_harness == "fake":
            return _fallback_turn(session=session, user_message=user_message, is_initial=is_initial)

        target = self._resolve_target(vars_values)
        existing_codes = {q.code for q in questions}
        max_q = 2 if grill_mode == "challenge" else 1

        has_api_key = bool(
            os.environ.get("ANTHROPIC_API_KEY", "").strip()
            or os.environ.get("ANTHROPIC_AUTH_TOKEN", "").strip()
            or os.environ.get("OPENAI_API_KEY", "").strip()
            or os.environ.get("ASAC_LLM_API_KEY", "").strip()
            or os.environ.get("ASAC_LLM_AUTH_TOKEN", "").strip()
        )
        can_claude = (
            mode_pref in ("auto", "harness")
            and effective_harness in (None, "claude-code")
            and shutil.which("claude") is not None
        )

        # Prefer direct API when explicitly requested, or when running inside a container without
        # the `claude` CLI binary; prefer readonly `claude -p --permission-mode plan` locally so
        # the agent can inspect the full repo natively via Read/Grep/Glob.
        errors: list[str] = []
        if mode_pref == "api" and has_api_key:
            try:
                prompt = build_grill_prompt(
                    project_root=project_root,
                    session=session,
                    messages=messages,
                    questions=questions,
                    approved_memory=approved_memory,
                    user_message=user_message,
                    include_repo_snapshot=True,
                    grill_mode=grill_mode,
                )
                return self._run_direct_api(
                    prompt=prompt,
                    target=target,
                    existing_codes=set(existing_codes),
                    max_questions=max_q,
                )
            except Exception as exc:
                errors.append(f"api: {exc}")

        if can_claude:
            try:
                prompt = build_grill_prompt(
                    project_root=project_root,
                    session=session,
                    messages=messages,
                    questions=questions,
                    approved_memory=approved_memory,
                    user_message=user_message,
                    include_repo_snapshot=False,
                    grill_mode=grill_mode,
                )
                return self._run_harness_claude(
                    project_root=project_root,
                    prompt=prompt,
                    target=target,
                    existing_codes=set(existing_codes),
                    max_questions=max_q,
                )
            except Exception as exc:
                errors.append(f"claude: {exc}")

        if mode_pref != "harness" and has_api_key:
            try:
                prompt = build_grill_prompt(
                    project_root=project_root,
                    session=session,
                    messages=messages,
                    questions=questions,
                    approved_memory=approved_memory,
                    user_message=user_message,
                    include_repo_snapshot=True,
                    grill_mode=grill_mode,
                )
                return self._run_direct_api(
                    prompt=prompt,
                    target=target,
                    existing_codes=set(existing_codes),
                    max_questions=max_q,
                )
            except Exception as exc:
                errors.append(f"api: {exc}")

        reason = "; ".join(errors) if errors else "offline fallback"
        return _fallback_turn(
            session=session,
            user_message=user_message,
            is_initial=is_initial,
            reason=reason,
        )


__all__ = [
    "GrillMode",
    "GrillQuestionDraft",
    "GrillTurnResult",
    "GrillerMode",
    "LiveSpecGriller",
    "ResolvedQuestionDraft",
    "SpecGriller",
    "build_grill_prompt",
    "collect_repo_snapshot",
    "parse_grill_response",
]
