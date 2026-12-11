"""Port for LLM model gateways (Direct, DSI gateway, LiteLLM, Envoy AI Gateway, asac-llm-proxy)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

GatewayKind = Literal[
    "direct", "litellm", "envoy", "dsi", "openai_compat", "anthropic_compat", "asac_proxy"
]
DataSensitivity = Literal["public", "internal", "confidential"]


@dataclass(frozen=True)
class ModelTarget:
    provider: str
    model: str
    base_url: str = ""
    region: str = "eu"
    gateway_kind: GatewayKind = "direct"
    allowed_sensitivities: tuple[DataSensitivity, ...] = ("public", "internal", "confidential")
    effort: str | None = None
    input_cost_per_1m: float = 3.0
    output_cost_per_1m: float = 15.0


@dataclass(frozen=True)
class GatewayProbeResult:
    provider: str
    model: str
    base_url: str
    region: str
    ok: bool
    latency_ms: int
    detail: str


class ModelGateway(Protocol):
    def probe(self, target: ModelTarget) -> GatewayProbeResult: ...
    def env_for(self, target: ModelTarget, *, step_token: str | None = None) -> dict[str, str]: ...


__all__ = [
    "DataSensitivity",
    "GatewayKind",
    "GatewayProbeResult",
    "ModelGateway",
    "ModelTarget",
]
