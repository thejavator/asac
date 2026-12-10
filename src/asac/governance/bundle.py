"""Signed governance bundles, cache and strict merge (portail-entreprise.md § 8, P1).

An organisation publishes a signed bundle containing common non-relaxable rules:
- mandatory Rego policies and hooks
- budget ceilings (tokens, cost_usd)
- per-capability requirements (required hooks, mode, minimum gate type and role)
- denied network domains

Strict merge rule (§ 8.3): a project can only add or tighten; weakening any requirement is a
hard validation error naming the violated requirement, never a warning.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import BaseModel, ConfigDict, Field

from asac.clock import now_iso, parse_ts
from asac.model.manifest import (
    Budgets,
    HookDefinition,
    Hooks,
    Manifest,
    PerRun,
    StepHooks,
)

_GATE_STRENGTH: dict[str, int] = {"automated": 0, "quality": 1, "human": 2}
_MODE_STRENGTH: dict[str, int] = {"assist": 0, "delegate": 1}


class BundleError(Exception):
    """Invalid, untrusted, tampered or expired governance bundle."""


class BundleHookSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attach: Literal["pre_tool", "post_step"] = "post_step"
    script: str = Field(min_length=1)
    on_fail: Literal["block", "warn"] = "block"


class BudgetCeilings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_tokens: int | None = Field(default=None, ge=1)
    max_cost_usd: float | None = Field(default=None, gt=0.0)


class CapabilityRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    required_hooks: list[str] = Field(default_factory=list)
    required_mode: Literal["assist", "delegate"] | None = None
    min_gate_type: Literal["automated", "quality", "human"] | None = None
    min_gate_role: str | None = None


class GovernanceBundle(BaseModel):
    """Unsigned governance bundle payload published by an organisation (scoped by ``tenant_id``)."""

    model_config = ConfigDict(extra="forbid")

    version: str = Field(min_length=1, max_length=64)
    tenant_id: str = Field(default="default", min_length=1, max_length=64)
    expires_at: str
    key_id: str = Field(min_length=1, max_length=128)
    mandatory_hooks: dict[str, BundleHookSpec] = Field(default_factory=dict)
    mandatory_policies: dict[str, str] = Field(default_factory=dict)
    budget_ceilings: BudgetCeilings = Field(default_factory=BudgetCeilings)
    capability_requirements: dict[str, CapabilityRequirement] = Field(default_factory=dict)
    denied_domains: list[str] = Field(default_factory=list)
    offline_mode: Literal["fail-closed", "warn"] = "fail-closed"


class SignedBundle(BaseModel):
    """Envelope carrying a canonical bundle, its sha256 digest and its Ed25519 signature."""

    model_config = ConfigDict(extra="forbid")

    bundle: GovernanceBundle
    sha256: str
    signature: str
    alg: Literal["ed25519"] = "ed25519"
    key_id: str


@dataclass(frozen=True)
class BundleViolation:
    path: str
    message: str


@dataclass(frozen=True)
class MergeResult:
    effective: Manifest
    violations: tuple[BundleViolation, ...]
    warnings: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.violations


def canonical_bundle_bytes(bundle: GovernanceBundle) -> bytes:
    return json.dumps(
        bundle.model_dump(mode="json"),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")


def generate_keypair() -> tuple[bytes, bytes]:
    """Generate an Ed25519 ``(private_pem, public_pem)`` pair for bundle signing."""
    priv = Ed25519PrivateKey.generate()
    priv_pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub_pem = priv.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return priv_pem, pub_pem


def sign_bundle(bundle: GovernanceBundle, private_key_pem: bytes) -> SignedBundle:
    """Sign ``bundle`` with an Ed25519 PEM private key."""
    key = serialization.load_pem_private_key(private_key_pem, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise BundleError("signing key must be an Ed25519 private key")
    raw = canonical_bundle_bytes(bundle)
    digest = hashlib.sha256(raw).hexdigest()
    sig = base64.b64encode(key.sign(raw)).decode("ascii")
    return SignedBundle(
        bundle=bundle,
        sha256=digest,
        signature=sig,
        key_id=bundle.key_id,
    )


def verify_bundle(
    signed: SignedBundle,
    public_key_pem: bytes,
    *,
    now: str | None = None,
) -> tuple[GovernanceBundle, str, list[str]]:
    """Verify Ed25519 signature, sha256 digest and expiration.

    Returns ``(bundle, bundle_sha256, warnings)``. Raises ``BundleError`` if tampered, invalid key,
    or expired under ``fail-closed``.
    """
    try:
        pub = serialization.load_pem_public_key(public_key_pem)
    except Exception as exc:
        raise BundleError(f"invalid public key: {exc}") from None
    if not isinstance(pub, Ed25519PublicKey):
        raise BundleError("verification key must be an Ed25519 public key")

    raw = canonical_bundle_bytes(signed.bundle)
    actual_sha = hashlib.sha256(raw).hexdigest()
    if actual_sha != signed.sha256:
        raise BundleError("bundle digest mismatch (content modified after signing)")
    if signed.key_id != signed.bundle.key_id:
        raise BundleError("bundle key_id mismatch between envelope and payload")
    try:
        sig_bytes = base64.b64decode(signed.signature.encode("ascii"), validate=True)
        pub.verify(sig_bytes, raw)
    except (ValueError, InvalidSignature):
        raise BundleError("bundle signature verification failed") from None

    warnings: list[str] = []
    check_time = parse_ts(now or now_iso())
    exp_time = parse_ts(signed.bundle.expires_at)
    if check_time > exp_time:
        if signed.bundle.offline_mode == "fail-closed":
            raise BundleError(f"governance bundle expired at {signed.bundle.expires_at}")
        warnings.append(
            f"governance bundle expired at {signed.bundle.expires_at} (offline_mode=warn)"
        )
    return signed.bundle, actual_sha, warnings


def cache_bundle(
    cache_dir: Path,
    signed: SignedBundle,
    public_key_pem: bytes,
    *,
    now: str | None = None,
) -> tuple[Path, str]:
    """Verify and write a signed bundle to ``cache_dir/bundle.json`` outside any worktree."""
    _, sha, _ = verify_bundle(signed, public_key_pem, now=now)
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / "bundle.json"
    target.write_text(signed.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return target, sha


def load_cached_bundle(
    cache_dir: Path, public_key_pem: bytes, *, now: str | None = None
) -> tuple[GovernanceBundle, str, list[str]]:
    target = cache_dir / "bundle.json"
    if not target.is_file():
        raise BundleError(f"cached bundle not found at {target}")
    try:
        signed = SignedBundle.model_validate_json(target.read_text(encoding="utf-8"))
    except Exception as exc:
        raise BundleError(f"cannot parse cached bundle: {exc}") from None
    return verify_bundle(signed, public_key_pem, now=now)


def materialize_bundle_rules(bundle: GovernanceBundle, rules_root: Path) -> None:
    """Write mandatory bundle hook scripts and Rego policies into a rules root (e.g. verifier)."""
    if bundle.mandatory_hooks:
        hdir = rules_root / ".asac" / "hooks" / "bundle"
        hdir.mkdir(parents=True, exist_ok=True)
        for name, spec in bundle.mandatory_hooks.items():
            target = hdir / f"{name}.sh"
            target.write_text(spec.script, encoding="utf-8")
            target.chmod(0o755)
    if bundle.mandatory_policies:
        pdir = rules_root / ".asac" / "policies"
        pdir.mkdir(parents=True, exist_ok=True)
        for name, rego in bundle.mandatory_policies.items():
            (pdir / f"{name}.rego").write_text(rego, encoding="utf-8")


def merge_strict(
    bundle: GovernanceBundle,
    manifest: Manifest,
    *,
    sandbox_domains: Sequence[str] = (),
) -> MergeResult:
    """Compute ``effective = merge_strict(bundle, manifest)`` (portail-entreprise.md § 8.3).

    Any project declaration weaker than the bundle produces a hard ``BundleViolation``.
    Mandatory hooks, policies and tighter budget ceilings are applied onto ``effective``.
    """
    violations: list[BundleViolation] = []
    eff = manifest.model_copy(deep=True)

    # 1. Denied network domains (denied always wins).
    denied = {d.strip().lower() for d in bundle.denied_domains if d.strip()}
    for dom in sandbox_domains:
        if dom.strip().lower() in denied:
            violations.append(
                BundleViolation(
                    "sandbox_domains",
                    f"domain '{dom}' is forbidden by governance bundle v{bundle.version}",
                )
            )

    # 2. Budget ceilings (minimum of both; project declaring higher than ceiling is a violation).
    ceil = bundle.budget_ceilings
    proj_run = eff.budgets.per_run if eff.budgets is not None else None
    if ceil.max_cost_usd is not None:
        if proj_run is not None and proj_run.cost_usd is not None:
            if proj_run.cost_usd > ceil.max_cost_usd:
                violations.append(
                    BundleViolation(
                        "budgets.per_run.cost_usd",
                        f"project cost budget ({proj_run.cost_usd}) exceeds "
                        f"bundle ceiling ({ceil.max_cost_usd})",
                    )
                )
        else:
            if eff.budgets is None:
                eff.budgets = Budgets(per_run=PerRun(cost_usd=ceil.max_cost_usd))
            elif eff.budgets.per_run is None:
                eff.budgets.per_run = PerRun(cost_usd=ceil.max_cost_usd)
            else:
                eff.budgets.per_run.cost_usd = ceil.max_cost_usd
    if ceil.max_tokens is not None:
        if proj_run is not None and proj_run.tokens is not None:
            if proj_run.tokens > ceil.max_tokens:
                violations.append(
                    BundleViolation(
                        "budgets.per_run.tokens",
                        f"project token budget ({proj_run.tokens}) exceeds "
                        f"bundle ceiling ({ceil.max_tokens})",
                    )
                )
        else:
            if eff.budgets is None:
                eff.budgets = Budgets(per_run=PerRun(tokens=ceil.max_tokens))
            elif eff.budgets.per_run is None:
                eff.budgets.per_run = PerRun(tokens=ceil.max_tokens)
            else:
                eff.budgets.per_run.tokens = ceil.max_tokens

    # 3. Union mandatory hooks onto effective manifest (project cannot disable or weaken on_fail).
    if bundle.mandatory_hooks:
        if eff.hooks is None:
            eff.hooks = Hooks()
        for name, spec in bundle.mandatory_hooks.items():
            existing = eff.hooks.definitions.get(name)
            if existing is not None and spec.on_fail == "block" and existing.on_fail != "block":
                violations.append(
                    BundleViolation(
                        f"hooks.definitions.{name}.on_fail",
                        f"mandatory bundle hook '{name}' requires on_fail: block",
                    )
                )
            eff.hooks.definitions[name] = HookDefinition(
                run=f".asac/hooks/bundle/{name}.sh", on_fail=spec.on_fail
            )
            attach_list: list[str] = getattr(eff.hooks, spec.attach)
            if name not in attach_list:
                attach_list.insert(0, name)

    # 4. Union mandatory policies & enforce per-capability requirements (§ 8.2).
    for pname, pipe in eff.pipelines.items():
        for sid, step in pipe.steps.items():
            for pol in bundle.mandatory_policies:
                if pol not in step.policies:
                    step.policies.append(pol)
            req = bundle.capability_requirements.get(step.capability)
            if req is None:
                continue
            loc = f"pipelines.{pname}.steps.{sid}"
            if (
                req.required_mode is not None
                and _MODE_STRENGTH[step.mode] < _MODE_STRENGTH[req.required_mode]
            ):
                violations.append(
                    BundleViolation(
                        f"{loc}.mode",
                        f"capability '{step.capability}' requires mode '{req.required_mode}' "
                        f"(got '{step.mode}')",
                    )
                )
            if req.min_gate_type is not None:
                if step.gate is None:
                    violations.append(
                        BundleViolation(
                            f"{loc}.gate",
                            f"capability '{step.capability}' requires a '{req.min_gate_type}' gate",
                        )
                    )
                elif _GATE_STRENGTH[step.gate.type] < _GATE_STRENGTH[req.min_gate_type]:
                    violations.append(
                        BundleViolation(
                            f"{loc}.gate.type",
                            f"capability '{step.capability}' requires at least gate type "
                            f"'{req.min_gate_type}' (got '{step.gate.type}')",
                        )
                    )
            if req.min_gate_role is not None and (
                step.gate is None or step.gate.role != req.min_gate_role
            ):
                got = step.gate.role if step.gate is not None else None
                violations.append(
                    BundleViolation(
                        f"{loc}.gate.role",
                        f"capability '{step.capability}' requires gate role "
                        f"'{req.min_gate_role}' (got {got!r})",
                    )
                )
            if req.required_hooks:
                declared_step_hooks = set(
                    (step.hooks.pre_tool if step.hooks else [])
                    + (step.hooks.post_step if step.hooks else [])
                    + (eff.hooks.pre_tool if eff.hooks else [])
                    + (eff.hooks.post_step if eff.hooks else [])
                )
                for hname in req.required_hooks:
                    if hname not in declared_step_hooks:
                        if eff.hooks is not None and hname in eff.hooks.definitions:
                            if step.hooks is None:
                                step.hooks = StepHooks()
                            step.hooks.post_step.append(hname)
                        else:
                            violations.append(
                                BundleViolation(
                                    f"{loc}.hooks",
                                    f"capability '{step.capability}' requires hook '{hname}'",
                                )
                            )

    return MergeResult(effective=eff, violations=tuple(violations))


def load_signed_bundle(path: Path) -> SignedBundle:
    try:
        return SignedBundle.model_validate_json(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise BundleError(f"cannot load bundle '{path}': {exc}") from None


def summary_dict(result: MergeResult, bundle_sha: str | None = None) -> dict[str, Any]:
    return {
        "ok": result.ok,
        "bundle_sha256": bundle_sha,
        "violations": [{"path": v.path, "message": v.message} for v in result.violations],
        "warnings": list(result.warnings),
    }
