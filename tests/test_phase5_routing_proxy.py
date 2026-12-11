"""Tests for Phase 5: L4 multi-model routing, G6 critic.distinct, CLI models, and asac-llm-proxy."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from asac.cli import app as cli_app
from asac.engine.routing import (
    CriticNotDistinctError,
    HttpModelGateway,
    RoutingError,
    check_critic_distinct,
    parse_routing_table,
    resolve_route,
    should_fallback,
)
from asac.ports.gateway import ModelTarget
from asac.proxy import ProxyLedger, create_proxy_app, redact_payload, redact_secrets


def _sample_vars() -> dict[str, Any]:
    return {
        "routing": [
            {
                "capability": "implementation",
                "target": {
                    "provider": "anthropic",
                    "model": "claude-sonnet-4-6",
                    "region": "eu",
                    "gateway_kind": "litellm",
                    "base_url": "https://litellm.internal",
                    "allowed_sensitivities": ["public", "internal"],
                },
                "fallback": [
                    {
                        "provider": "mistral",
                        "model": "mistral-large-latest",
                        "region": "eu",
                        "gateway_kind": "dsi",
                        "base_url": "https://dsi-ai.internal",
                        "allowed_sensitivities": ["public", "internal", "confidential"],
                    }
                ],
            },
            {
                "step": "review",
                "agent": "reviewer",
                "target": {
                    "provider": "openai",
                    "model": "gpt-5",
                    "region": "us",
                    "gateway_kind": "envoy",
                    "base_url": "https://envoy-ai.internal",
                    "allowed_sensitivities": ["public", "internal"],
                },
                "fallback": [
                    {
                        "provider": "mistral",
                        "model": "mistral-large-latest",
                        "region": "eu",
                        "gateway_kind": "dsi",
                        "base_url": "https://dsi-ai.internal",
                        "allowed_sensitivities": ["public", "internal", "confidential"],
                    }
                ],
            },
        ]
    }


def test_parse_and_resolve_routing_specificity_and_fail_closed() -> None:
    rules = parse_routing_table(_sample_vars())
    assert len(rules) == 2

    # Specific step rule wins over generic capability rule
    dec_review = resolve_route(
        rules, step="review", agent="reviewer", capability="implementation", sensitivity="internal"
    )
    assert dec_review.primary.provider == "openai"
    assert len(dec_review.fallbacks) == 1
    assert dec_review.fallbacks[0].provider == "mistral"

    # Region policy filters out US primary and promotes EU fallback
    dec_eu_only = resolve_route(
        rules,
        step="review",
        agent="reviewer",
        sensitivity="internal",
        allowed_regions=frozenset({"eu"}),
    )
    assert dec_eu_only.primary.provider == "mistral"
    assert dec_eu_only.fallbacks == ()

    # Sensitivity=confidential filters out anthropic and promotes mistral fallback
    dec_conf = resolve_route(rules, capability="implementation", sensitivity="confidential")
    assert dec_conf.primary.provider == "mistral"

    # Fail-closed when no candidate satisfies residency
    with pytest.raises(RoutingError, match="fail-closed"):
        resolve_route(
            rules,
            capability="implementation",
            sensitivity="confidential",
            allowed_regions=frozenset({"ap"}),
        )

    # No matching rule raises fail-closed RoutingError
    with pytest.raises(RoutingError, match="no routing rule matched"):
        resolve_route(rules, step="unknown", capability="unknown")


def test_critic_distinct_and_should_fallback() -> None:
    dev = ModelTarget(provider="anthropic", model="claude-sonnet-4-6")
    rev_same_provider = ModelTarget(provider="anthropic", model="claude-opus-4-6")
    rev_same_model = ModelTarget(provider="anthropic", model="claude-sonnet-4-6")
    rev_other_provider = ModelTarget(provider="openai", model="gpt-5")

    # Provider mode rejects same provider even with different model
    with pytest.raises(CriticNotDistinctError):
        check_critic_distinct(dev, rev_same_provider, mode="provider")
    check_critic_distinct(dev, rev_other_provider, mode="provider")

    # Model mode allows different model on same provider, rejects identical pair
    check_critic_distinct(dev, rev_same_provider, mode="model")
    with pytest.raises(CriticNotDistinctError):
        check_critic_distinct(dev, rev_same_model, mode="model")

    # Fallback policy: only transient 408/429/5xx
    assert should_fallback(408) is True
    assert should_fallback(429) is True
    assert should_fallback(502) is True
    assert should_fallback(503) is True
    assert should_fallback(400) is False
    assert should_fallback(413) is False
    assert should_fallback(422) is False


def test_http_model_gateway_probe_and_env() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "healthy"})
        return httpx.Response(503)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    gw = HttpModelGateway(client=client)

    direct_res = gw.probe(ModelTarget(provider="anthropic", model="claude-sonnet-4-6"))
    assert direct_res.ok is True

    ok_res = gw.probe(
        ModelTarget(
            provider="anthropic",
            model="claude-sonnet-4-6",
            base_url="https://gw.local",
            region="eu",
        )
    )
    assert ok_res.ok is True
    assert ok_res.detail == "HTTP 200"

    env = gw.env_for(
        ModelTarget(provider="anthropic", model="claude-sonnet-4-6", base_url="https://gw.local"),
        step_token="tok-ephemeral",
    )
    assert env == {
        "ANTHROPIC_MODEL": "claude-sonnet-4-6",
        "ANTHROPIC_BASE_URL": "https://gw.local",
        "ANTHROPIC_API_KEY": "tok-ephemeral",
    }
    client.close()


def test_dlp_redaction_strips_known_secret_formats() -> None:
    fake_ant = "sk-" + "ant-api03-" + "X" * 20
    fake_gh = "ghp_" + "A1b2C3d4E5" * 3
    fake_aws = "AKIA" + "0123456789ABCDEF"
    fake_pem = "-----BEGIN " + "PRIVATE KEY-----\nMIIEFAKE\n-----END " + "PRIVATE KEY-----"

    cleaned, count = redact_secrets(f"a={fake_ant} b={fake_gh} c={fake_aws}\n{fake_pem}")
    assert count == 4
    assert fake_ant not in cleaned
    assert fake_gh not in cleaned
    assert fake_aws not in cleaned
    assert "MIIEFAKE" not in cleaned
    assert cleaned.count("[REDACTED_SECRET]") == 4

    nested, n = redact_payload({"messages": [{"role": "user", "content": f"key={fake_gh}"}]})
    assert n == 1
    assert nested["messages"][0]["content"] == "key=[REDACTED_SECRET]"


def test_proxy_enforces_token_dlp_verified_p8_metrics_and_budget_429() -> None:
    captured_requests: list[tuple[dict[str, str], dict[str, Any]]] = []

    def upstream_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append((dict(request.headers), body))
        if request.url.path == "/v1/messages":
            return httpx.Response(
                200,
                json={
                    "id": "msg_1",
                    "type": "message",
                    "usage": {"input_tokens": 100_000, "output_tokens": 20_000},
                },
            )
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl_1",
                "usage": {"prompt_tokens": 50_000, "completion_tokens": 10_000},
            },
        )

    ledger = ProxyLedger()
    # Budget $0.50: 100k in ($0.30) + 20k out ($0.30) = $0.60 -> crosses budget
    grant = ledger.issue_grant(
        "run_p5",
        "development",
        budget_usd=0.50,
        ttl_seconds=600,
        input_cost_per_1m=3.0,
        output_cost_per_1m=15.0,
    )
    expired = ledger.issue_grant("run_p5", "expired_step", budget_usd=5.0, ttl_seconds=-1)
    assert ledger.validate_token(expired.token, now=time.time() + 1) is None

    upstream_client = httpx.Client(transport=httpx.MockTransport(upstream_handler))
    upstream_secret = "real-upstream-" + "secret-value"
    app = create_proxy_app(
        "https://upstream.example",
        upstream_secret,
        ledger=ledger,
        upstream_client=upstream_client,
    )
    client = TestClient(app)

    assert client.get("/healthz").json() == {"status": "ok"}

    # 1. Missing / expired / invalid tokens -> 401
    assert client.post("/v1/messages", json={"messages": []}).status_code == 401
    assert (
        client.post(
            "/v1/messages",
            headers={"x-api-key": expired.token},
            json={"messages": []},
        ).status_code
        == 401
    )

    # 2. Valid ephemeral token -> DLP redacts outbound secret, swaps key, records P8 usage
    leaked = "ghp_" + "Z9y8X7w6V5" * 3
    resp = client.post(
        "/v1/messages",
        headers={"x-api-key": grant.token, "anthropic-version": "2023-06-01"},
        json={"model": "claude-sonnet-4-6", "messages": [{"role": "user", "content": leaked}]},
    )
    assert resp.status_code == 200
    assert len(captured_requests) == 1
    up_headers, up_body = captured_requests[0]
    assert up_headers["x-api-key"] == upstream_secret
    assert up_headers["anthropic-version"] == "2023-06-01"
    assert leaked not in json.dumps(up_body)
    assert "[REDACTED_SECRET]" in json.dumps(up_body)

    # 3. Verified P8 metrics reflect exact token & USD spend + DLP redactions
    metrics = client.get("/metrics/run_p5").json()
    assert metrics["assurance"] == "verified"
    assert metrics["tokens_in"] == 100_000
    assert metrics["tokens_out"] == 20_000
    assert metrics["total_tokens"] == 120_000
    assert metrics["total_cost_usd"] == pytest.approx(0.60)
    assert metrics["dlp_redactions"] == 1
    assert metrics["steps"]["development"]["requests"] == 1

    # 4. Next call for same step is blocked BEFORE reaching upstream with HTTP 429 budget_exceeded
    resp_blocked = client.post(
        "/v1/messages",
        headers={"x-api-key": grant.token},
        json={"model": "claude-sonnet-4-6", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp_blocked.status_code == 429
    assert resp_blocked.json()["error"] == "budget_exceeded"
    assert len(captured_requests) == 1  # upstream was NOT called again

    # 5. OpenAI-compatible /v1/chat/completions endpoint via Authorization: Bearer
    grant2 = ledger.issue_grant("run_p5", "review", budget_usd=10.0, ttl_seconds=600)
    resp_oai = client.post(
        "/v1/chat/completions",
        headers={"authorization": f"Bearer {grant2.token}"},
        json={"model": "gpt-5", "messages": [{"role": "user", "content": "review"}]},
    )
    assert resp_oai.status_code == 200
    assert captured_requests[1][0]["authorization"] == f"Bearer {upstream_secret}"
    metrics2 = client.get("/metrics/run_p5").json()
    assert metrics2["steps"]["review"]["tokens"] == 60_000
    upstream_client.close()


def test_cli_models_list_and_test(tmp_path: Path) -> None:
    manifest = tmp_path / "asac.yaml"
    manifest.write_text("schema_version: '0.4'\nproject: demo\n", encoding="utf-8")
    vars_file = tmp_path / "asac.vars.yaml"
    vars_file.write_text(
        "routing:\n"
        "  - step: requirements\n"
        "    target:\n"
        "      provider: anthropic\n"
        "      model: claude-sonnet-4-6\n"
        "      region: eu\n"
        "      gateway_kind: direct\n",
        encoding="utf-8",
    )

    runner = CliRunner()
    res_list = runner.invoke(cli_app, ["models", "list", "-f", str(manifest)])
    assert res_list.exit_code == 0, res_list.output
    assert "anthropic/claude-sonnet-4-6" in res_list.output
    assert "region=eu" in res_list.output

    res_json = runner.invoke(cli_app, ["models", "list", "-f", str(manifest), "--json"])
    assert res_json.exit_code == 0
    data = json.loads(res_json.output)
    assert data[0]["step"] == "requirements"

    res_test = runner.invoke(cli_app, ["models", "test", "-f", str(manifest)])
    assert res_test.exit_code == 0, res_test.output
    assert "OK" in res_test.output
    assert "anthropic/claude-sonnet-4-6" in res_test.output
