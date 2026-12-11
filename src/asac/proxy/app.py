"""Governed LLM sidecar proxy (``asac-llm-proxy``).

Enforces:
- Short-lived per-step tokens (never exposes upstream provider keys to agent sandboxes).
- Fail-closed pre-request budget guard (HTTP 429 ``budget_exceeded``).
- Recursive DLP secret redaction on outbound payloads before forwarding upstream.
- P8 verified spend accounting (``assurance="verified"``) via ``GET /metrics/{run_id}``.
"""

from __future__ import annotations

import contextlib
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"sk-ant-[A-Za-z0-9_-]{12,}"),
    re.compile(r"sk-(?:proj-)?[A-Za-z0-9_-]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
)


def redact_secrets(text: str) -> tuple[str, int]:
    """Strip known secret patterns from *text* and return ``(redacted, count)``."""
    count = 0
    out = text
    for pattern in _SECRET_PATTERNS:
        out, n = pattern.subn("[REDACTED_SECRET]", out)
        count += n
    return out, count


def redact_payload(obj: Any) -> tuple[Any, int]:
    """Recursively redact secrets in decoded JSON values without breaking structure."""
    if isinstance(obj, str):
        return redact_secrets(obj)
    if isinstance(obj, list):
        total = 0
        items: list[Any] = []
        for item in obj:
            cleaned, n = redact_payload(item)
            items.append(cleaned)
            total += n
        return items, total
    if isinstance(obj, dict):
        total = 0
        result: dict[str, Any] = {}
        for k, v in obj.items():
            cleaned, n = redact_payload(v)
            result[k] = cleaned
            total += n
        return result, total
    return obj, 0


@dataclass(frozen=True)
class StepGrant:
    token: str
    run_id: str
    step_id: str
    budget_usd: float | None
    expires_at: float
    input_cost_per_1m: float = 3.0
    output_cost_per_1m: float = 15.0


@dataclass
class StepUsage:
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    requests: int = 0
    dlp_redactions: int = 0


class ProxyLedger:
    """Thread-safe grant registry and P8 verified spend ledger for ``asac-llm-proxy``."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._grants: dict[str, StepGrant] = {}
        # (run_id, step_id) -> StepUsage
        self._usage: dict[tuple[str, str], StepUsage] = {}

    def issue_grant(
        self,
        run_id: str,
        step_id: str,
        *,
        budget_usd: float | None = None,
        ttl_seconds: float = 1800.0,
        token: str | None = None,
        input_cost_per_1m: float = 3.0,
        output_cost_per_1m: float = 15.0,
    ) -> StepGrant:
        tok = token or f"asac_step_{secrets.token_urlsafe(24)}"
        grant = StepGrant(
            token=tok,
            run_id=run_id,
            step_id=step_id,
            budget_usd=budget_usd,
            expires_at=time.time() + ttl_seconds,
            input_cost_per_1m=input_cost_per_1m,
            output_cost_per_1m=output_cost_per_1m,
        )
        with self._lock:
            self._grants[tok] = grant
            self._usage.setdefault((run_id, step_id), StepUsage())
        return grant

    def validate_token(self, token: str, *, now: float | None = None) -> StepGrant | None:
        ts = time.time() if now is None else now
        with self._lock:
            grant = self._grants.get(token)
        if grant is None or ts >= grant.expires_at:
            return None
        return grant

    def within_budget(self, grant: StepGrant) -> bool:
        if grant.budget_usd is None:
            return True
        with self._lock:
            usage = self._usage.get((grant.run_id, grant.step_id))
            spent = usage.cost_usd if usage is not None else 0.0
        return spent < grant.budget_usd

    def record_usage(
        self,
        grant: StepGrant,
        *,
        tokens_in: int,
        tokens_out: int,
        dlp_redactions: int = 0,
    ) -> float:
        cost = (tokens_in / 1_000_000.0) * grant.input_cost_per_1m + (
            tokens_out / 1_000_000.0
        ) * grant.output_cost_per_1m
        with self._lock:
            usage = self._usage.setdefault((grant.run_id, grant.step_id), StepUsage())
            usage.tokens_in += tokens_in
            usage.tokens_out += tokens_out
            usage.cost_usd += cost
            usage.requests += 1
            usage.dlp_redactions += dlp_redactions
        return cost

    def metrics(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            steps: dict[str, dict[str, Any]] = {}
            total_in = 0
            total_out = 0
            total_cost = 0.0
            total_reqs = 0
            total_dlp = 0
            for (rid, sid), usage in sorted(self._usage.items()):
                if rid != run_id:
                    continue
                total_in += usage.tokens_in
                total_out += usage.tokens_out
                total_cost += usage.cost_usd
                total_reqs += usage.requests
                total_dlp += usage.dlp_redactions
                steps[sid] = {
                    "tokens_in": usage.tokens_in,
                    "tokens_out": usage.tokens_out,
                    "tokens": usage.tokens_in + usage.tokens_out,
                    "cost_usd": round(usage.cost_usd, 6),
                    "requests": usage.requests,
                    "dlp_redactions": usage.dlp_redactions,
                }
        return {
            "run_id": run_id,
            "assurance": "verified",
            "tokens_in": total_in,
            "tokens_out": total_out,
            "total_tokens": total_in + total_out,
            "total_cost_usd": round(total_cost, 6),
            "requests": total_reqs,
            "dlp_redactions": total_dlp,
            "steps": steps,
        }


def _extract_token(request: Request) -> str:
    api_key = request.headers.get("x-api-key")
    if api_key:
        return api_key.strip()
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def _parse_usage(payload: Any) -> tuple[int, int]:
    if not isinstance(payload, dict):
        return 0, 0
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return 0, 0
    t_in = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
    t_out = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
    return t_in, t_out


def create_proxy_app(
    upstream_url: str,
    upstream_api_key: str,
    *,
    ledger: ProxyLedger | None = None,
    upstream_client: httpx.Client | None = None,
) -> FastAPI:
    """Create the governed ``asac-llm-proxy`` ASGI application."""
    store = ledger if ledger is not None else ProxyLedger()
    base = upstream_url.rstrip("/")
    app = FastAPI(title="ASAC Governed LLM Proxy", version="0.1.0")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/metrics/{run_id}")
    def get_metrics(run_id: str) -> dict[str, Any]:
        return store.metrics(run_id)

    def _forward(request: Request, path: str, *, anthropic_style: bool) -> Response:
        token = _extract_token(request)
        grant = store.validate_token(token)
        if grant is None:
            return JSONResponse(
                status_code=401,
                content={"error": "invalid_or_expired_step_token"},
            )
        if not store.within_budget(grant):
            return JSONResponse(
                status_code=429,
                content={
                    "error": "budget_exceeded",
                    "run_id": grant.run_id,
                    "step_id": grant.step_id,
                    "budget_usd": grant.budget_usd,
                },
            )

        body_bytes = request._body if hasattr(request, "_body") else b""
        dlp_count = 0
        if body_bytes:
            try:
                parsed = json.loads(body_bytes.decode("utf-8"))
                cleaned, dlp_count = redact_payload(parsed)
                forward_bytes = json.dumps(cleaned).encode("utf-8")
            except (UnicodeDecodeError, json.JSONDecodeError):
                cleaned_text, dlp_count = redact_secrets(
                    body_bytes.decode("utf-8", errors="replace")
                )
                forward_bytes = cleaned_text.encode("utf-8")
        else:
            forward_bytes = b""

        headers: dict[str, str] = {"content-type": "application/json"}
        if anthropic_style:
            headers["x-api-key"] = upstream_api_key
            av = request.headers.get("anthropic-version")
            if av:
                headers["anthropic-version"] = av
        else:
            headers["authorization"] = f"Bearer {upstream_api_key}"

        client = upstream_client or httpx.Client(timeout=120.0)
        try:
            upstream_resp = client.post(
                f"{base}{path}",
                content=forward_bytes,
                headers=headers,
            )
        finally:
            if upstream_client is None:
                client.close()

        tokens_in, tokens_out = 0, 0
        with contextlib.suppress(ValueError):
            tokens_in, tokens_out = _parse_usage(upstream_resp.json())
        store.record_usage(
            grant,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            dlp_redactions=dlp_count,
        )

        return Response(
            content=upstream_resp.content,
            status_code=upstream_resp.status_code,
            media_type=upstream_resp.headers.get("content-type", "application/json"),
        )

    @app.post("/v1/messages")
    async def proxy_messages(request: Request) -> Response:
        await request.body()
        return _forward(request, "/v1/messages", anthropic_style=True)

    @app.post("/v1/chat/completions")
    async def proxy_chat_completions(request: Request) -> Response:
        await request.body()
        return _forward(request, "/v1/chat/completions", anthropic_style=False)

    return app


__all__ = [
    "ProxyLedger",
    "StepGrant",
    "StepUsage",
    "create_proxy_app",
    "redact_payload",
    "redact_secrets",
]
