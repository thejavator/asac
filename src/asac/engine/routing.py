"""L4 Multi-model routing resolver, data residency/sensitivity policy, and G6 critic.distinct."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from asac.ports.gateway import DataSensitivity, GatewayKind, GatewayProbeResult, ModelTarget


class RoutingError(Exception):
    """Fail-closed routing refusal (no authorized target, residency violation, etc.)."""


class CriticNotDistinctError(RoutingError):
    """G6 violation: critic step resolved to the same provider/model as the author step."""


@dataclass(frozen=True)
class RoutingRule:
    target: ModelTarget
    fallbacks: tuple[ModelTarget, ...] = ()
    step: str | None = None
    capability: str | None = None
    agent: str | None = None
    sensitivity: DataSensitivity | None = None


@dataclass(frozen=True)
class RoutingDecision:
    primary: ModelTarget
    fallbacks: tuple[ModelTarget, ...]
    rule_source: str


_VALID_SENSITIVITIES: tuple[DataSensitivity, ...] = ("public", "internal", "confidential")


def _parse_target(raw: dict[str, Any]) -> ModelTarget:
    raw_sens = raw.get("allowed_sensitivities")
    sens: tuple[DataSensitivity, ...] = (
        tuple(s for s in _VALID_SENSITIVITIES if s in raw_sens)
        if isinstance(raw_sens, (list, tuple))
        else _VALID_SENSITIVITIES
    )
    kind: GatewayKind = raw.get("gateway_kind", "direct")
    return ModelTarget(
        provider=str(raw["provider"]),
        model=str(raw["model"]),
        base_url=str(raw.get("base_url") or ""),
        region=str(raw.get("region") or "eu"),
        gateway_kind=kind,
        allowed_sensitivities=sens,
        effort=raw.get("effort"),
        input_cost_per_1m=float(raw.get("input_cost_per_1m", 3.0)),
        output_cost_per_1m=float(raw.get("output_cost_per_1m", 15.0)),
    )


def parse_routing_table(vars_values: dict[str, Any]) -> list[RoutingRule]:
    """Parse Layer-2 ``routing:`` rules from ``asac.vars.yaml``."""
    raw = vars_values.get("routing")
    if not isinstance(raw, list):
        return []
    rules: list[RoutingRule] = []
    for item in raw:
        if not isinstance(item, dict) or "target" not in item:
            continue
        target = _parse_target(item["target"])
        fbs = tuple(_parse_target(fb) for fb in (item.get("fallback") or []))
        rules.append(
            RoutingRule(
                target=target,
                fallbacks=fbs,
                step=item.get("step"),
                capability=item.get("capability"),
                agent=item.get("agent"),
                sensitivity=item.get("sensitivity"),
            )
        )
    return rules


def _target_allowed(
    target: ModelTarget,
    *,
    sensitivity: DataSensitivity,
    allowed_regions: frozenset[str] | None,
) -> bool:
    if sensitivity not in target.allowed_sensitivities:
        return False
    return not (allowed_regions is not None and target.region not in allowed_regions)


def resolve_route(
    rules: list[RoutingRule],
    *,
    step: str | None = None,
    capability: str | None = None,
    agent: str | None = None,
    sensitivity: DataSensitivity = "internal",
    allowed_regions: frozenset[str] | None = None,
) -> RoutingDecision:
    """Resolve the most specific matching rule and filter targets fail-closed by residency."""
    best: tuple[int, RoutingRule] | None = None
    for rule in rules:
        if rule.step is not None and rule.step != step:
            continue
        if rule.capability is not None and rule.capability != capability:
            continue
        if rule.agent is not None and rule.agent != agent:
            continue
        if rule.sensitivity is not None and rule.sensitivity != sensitivity:
            continue
        score = (
            (8 if rule.step is not None else 0)
            + (4 if rule.agent is not None else 0)
            + (2 if rule.capability is not None else 0)
            + (1 if rule.sensitivity is not None else 0)
        )
        if best is None or score > best[0]:
            best = (score, rule)

    if best is None:
        raise RoutingError(
            f"no routing rule matched (step={step}, capability={capability}, "
            f"agent={agent}, sensitivity={sensitivity})"
        )

    rule = best[1]
    candidates = [rule.target, *rule.fallbacks]
    permitted = [
        t
        for t in candidates
        if _target_allowed(t, sensitivity=sensitivity, allowed_regions=allowed_regions)
    ]
    if not permitted:
        raise RoutingError(
            f"fail-closed: all candidate models for step '{step}' refused by "
            f"sensitivity='{sensitivity}' / region policy"
        )
    return RoutingDecision(
        primary=permitted[0],
        fallbacks=tuple(permitted[1:]),
        rule_source=(
            f"step={rule.step or '*'},cap={rule.capability or '*'},agent={rule.agent or '*'}"
        ),
    )


def check_critic_distinct(
    author: ModelTarget,
    critic: ModelTarget,
    mode: Literal["provider", "model"] = "provider",
) -> None:
    """Enforce G6: critic step must not share the same provider (or model) as the author step."""
    if mode == "provider" and author.provider.lower() == critic.provider.lower():
        raise CriticNotDistinctError(
            f"critic.not_distinct: author and critic share provider '{author.provider}'"
        )
    if (
        mode == "model"
        and author.provider.lower() == critic.provider.lower()
        and author.model.lower() == critic.model.lower()
    ):
        raise CriticNotDistinctError(
            f"critic.not_distinct: author and critic share model '{author.provider}/{author.model}'"
        )


def should_fallback(status_code: int) -> bool:
    """Fallback only on transient infra/rate-limit errors (429/408/5xx), never 400/413/422."""
    return status_code in (408, 429) or 500 <= status_code <= 599


class HttpModelGateway:
    """Default ``ModelGateway`` implementation supporting Direct, DSI, LiteLLM, Envoy, and Proxy."""

    def __init__(self, *, client: httpx.Client | None = None) -> None:
        self._client = client

    def probe(self, target: ModelTarget) -> GatewayProbeResult:
        if not target.base_url:
            return GatewayProbeResult(
                provider=target.provider,
                model=target.model,
                base_url="",
                region=target.region,
                ok=True,
                latency_ms=0,
                detail="direct provider default endpoint (no custom base_url to probe)",
            )
        t0 = time.monotonic()
        client = self._client or httpx.Client(timeout=5.0)
        try:
            r = client.get(f"{target.base_url.rstrip('/')}/health")
            ms = int((time.monotonic() - t0) * 1000)
            ok = r.status_code < 500
            return GatewayProbeResult(
                provider=target.provider,
                model=target.model,
                base_url=target.base_url,
                region=target.region,
                ok=ok,
                latency_ms=ms,
                detail=f"HTTP {r.status_code}",
            )
        except httpx.HTTPError as exc:
            ms = int((time.monotonic() - t0) * 1000)
            return GatewayProbeResult(
                provider=target.provider,
                model=target.model,
                base_url=target.base_url,
                region=target.region,
                ok=False,
                latency_ms=ms,
                detail=f"unreachable: {type(exc).__name__}",
            )
        finally:
            if self._client is None:
                client.close()

    def env_for(self, target: ModelTarget, *, step_token: str | None = None) -> dict[str, str]:
        env: dict[str, str] = {"ANTHROPIC_MODEL": target.model}
        if target.base_url:
            env["ANTHROPIC_BASE_URL"] = target.base_url
        if step_token:
            env["ANTHROPIC_API_KEY"] = step_token
        return env


__all__ = [
    "CriticNotDistinctError",
    "HttpModelGateway",
    "RoutingDecision",
    "RoutingError",
    "RoutingRule",
    "check_critic_distinct",
    "parse_routing_table",
    "resolve_route",
    "should_fallback",
]
