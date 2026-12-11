"""Opt-in live OCI Skill Registry E2E test (GHCR / Harbor / Zot).

Skipped by default in offline CI; run against a live OCI v1.1 registry with:
    ASAC_TEST_OCI_LIVE=1 ASAC_OCI_REGISTRY_URL=http://127.0.0.1:5000 \\
      pytest tests/test_oci_live.py -v
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from asac.adapters.registry_oci import OciRegistry

pytestmark = pytest.mark.skipif(
    os.environ.get("ASAC_TEST_OCI_LIVE") != "1",
    reason="Set ASAC_TEST_OCI_LIVE=1 with ASAC_OCI_REGISTRY_URL pointing to a live OCI registry",
)


def test_oci_live_publish_verify_and_resolve_roundtrip(tmp_path: Path) -> None:
    base_url = os.environ["ASAC_OCI_REGISTRY_URL"]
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

    skill_dir = tmp_path / "skill-src"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "# Live OCI Skill\nVerified end-to-end.\n", encoding="utf-8"
    )

    reg = OciRegistry(
        base_url=base_url,
        cache_dir=tmp_path / "cache",
        namespace=os.environ.get("ASAC_OCI_NAMESPACE", "asac-e2e"),
        token=os.environ.get("ASAC_OCI_TOKEN") or None,
        public_key_pem=pub_pem,
        private_key_pem=priv_pem,
    )
    published = reg.publish(
        str(skill_dir),
        "e2e/live-skill@1.0.0",
        kind="skill",
        description="Live OCI verification skill",
    )
    resolved = reg.resolve(f"e2e/live-skill@1.0.0#{published.digest}")
    assert resolved.digest == published.digest
    assert (Path(resolved.path) / "SKILL.md").read_text(encoding="utf-8").startswith("# Live OCI")
