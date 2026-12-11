"""Resolve a ``${vault.path}`` reference to its secret value.

Supports pluggable enterprise backends selected by ``ASAC_VAULT_BACKEND``:
- ``env`` (default): reads ``ASAC_VAULT_<PATH>`` from the process environment.
- ``k8s``: reads secret files under ``ASAC_VAULT_K8S_DIR`` (default ``/var/run/secrets/asac``),
  as provisioned by Kubernetes CSI Secrets Store or External Secrets Operator.
- ``hashicorp``: reads HashiCorp Vault KV v2 (``VAULT_ADDR``, ``VAULT_TOKEN``, ``VAULT_MOUNT``).
- ``aws``: reads AWS Secrets Manager via ``boto3`` (optional dependency).

Error messages name the reference, never a secret value.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import httpx

from asac.ports.vars import VAULT_REF


class VaultError(Exception):
    pass


def env_name(ref: str) -> str:
    return "ASAC_VAULT_" + re.sub(r"[^A-Za-z0-9]", "_", ref[8:-1]).upper()


def _secret_key(ref: str) -> str:
    return ref[8:-1]


def _resolve_k8s(ref: str) -> str:
    base = Path(os.environ.get("ASAC_VAULT_K8S_DIR", "/var/run/secrets/asac")).resolve()
    key = _secret_key(ref)
    candidates = [
        key,
        re.sub(r"[^A-Za-z0-9._-]", "_", key),
        env_name(ref),
    ]
    for name in candidates:
        candidate = (base / name).resolve()
        if not candidate.is_relative_to(base):
            continue
        if candidate.is_file():
            value = candidate.read_text(encoding="utf-8").strip()
            if value:
                return value
    raise VaultError(f"vault reference {ref} is not mounted under {base}")


def _resolve_hashicorp(ref: str, *, client: httpx.Client | None = None) -> str:
    addr = os.environ.get("VAULT_ADDR", "").rstrip("/")
    token = os.environ.get("VAULT_TOKEN", "")
    if not addr or not token:
        raise VaultError(f"HashiCorp Vault not configured for {ref} (set VAULT_ADDR & VAULT_TOKEN)")
    mount = os.environ.get("VAULT_MOUNT", "secret").strip("/")
    prefix = os.environ.get("VAULT_PREFIX", "asac").strip("/")
    key = _secret_key(ref)
    if "." in key:
        sub_path, field = key.rsplit(".", 1)
    else:
        sub_path, field = key, "value"
    secret_path = f"{prefix}/{sub_path}".strip("/")
    url = f"{addr}/v1/{mount}/data/{secret_path}"
    headers: dict[str, str] = {"X-Vault-Token": token}
    ns = os.environ.get("VAULT_NAMESPACE")
    if ns:
        headers["X-Vault-Namespace"] = ns
    http = client or httpx.Client(timeout=10.0)
    try:
        resp = http.get(url, headers=headers)
    except httpx.HTTPError as exc:
        raise VaultError(f"HashiCorp Vault unreachable for {ref}: {type(exc).__name__}") from None
    finally:
        if client is None:
            http.close()
    if resp.status_code != 200:
        raise VaultError(f"HashiCorp Vault refused {ref} (HTTP {resp.status_code})")
    payload = resp.json()
    data = (payload.get("data") or {}).get("data") or {}
    val = data.get(field) or data.get(key) or data.get("value")
    if not isinstance(val, str) or not val:
        raise VaultError(f"vault reference {ref} missing field in HashiCorp Vault")
    return val


def _resolve_aws(ref: str, *, boto_client: Any | None = None) -> str:
    if boto_client is None:
        try:
            import boto3  # type: ignore[import-not-found]
        except ImportError:
            raise VaultError(
                f"AWS Secrets Manager backend for {ref} requires 'boto3' to be installed"
            ) from None
        boto_client = boto3.client("secretsmanager")
    prefix = os.environ.get("ASAC_VAULT_AWS_PREFIX", "asac/").rstrip("/")
    secret_id = f"{prefix}/{_secret_key(ref)}" if prefix else _secret_key(ref)
    try:
        resp = boto_client.get_secret_value(SecretId=secret_id)
    except Exception as exc:
        raise VaultError(f"AWS Secrets Manager failed for {ref}: {type(exc).__name__}") from None
    val = resp.get("SecretString")
    if not isinstance(val, str) or not val:
        raise VaultError(f"vault reference {ref} has no SecretString in AWS Secrets Manager")
    return val


def resolve_vault(
    ref: str,
    what: str = "the token",
    *,
    http_client: httpx.Client | None = None,
    aws_client: Any | None = None,
) -> str:
    if not VAULT_REF.match(ref):
        raise VaultError(f"{what} must be a vault reference")
    backend = os.environ.get("ASAC_VAULT_BACKEND", "env").strip().lower()
    if backend == "env":
        value = os.environ.get(env_name(ref))
        if not value:
            raise VaultError(f"vault reference {ref} is not available to the portal")
        return value
    if backend == "k8s":
        return _resolve_k8s(ref)
    if backend == "hashicorp":
        return _resolve_hashicorp(ref, client=http_client)
    if backend == "aws":
        return _resolve_aws(ref, boto_client=aws_client)
    raise VaultError(f"unknown ASAC_VAULT_BACKEND '{backend}' for {ref}")
