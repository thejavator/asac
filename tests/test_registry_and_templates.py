"""Tests for Étape 4 (Part 1): Enterprise Registry and Golden Path `bugfix-tdd` template."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from asac.adapters.registry_fs import FilesystemRegistry, RegistryError
from asac.cli import app as cli_app
from asac.governance.bundle import generate_keypair
from asac.loader.load import load_manifest
from asac.templates.render import TEMPLATES, render_template
from asac.validate import Severity, validate


def test_registry_publish_search_resolve_install_immutability_and_signatures(
    tmp_path: Path,
) -> None:
    priv, pub = generate_keypair()
    _, other_pub = generate_keypair()

    skill_src = tmp_path / "src-skill"
    skill_src.mkdir()
    (skill_src / "SKILL.md").write_text("# Secure SQL review\nNever concatenate SQL.\n")

    reg_dir = tmp_path / "registry"
    reg = FilesystemRegistry(reg_dir)
    published = reg.publish(
        str(skill_src),
        "registry.asac.dev/security/sql-review@1.0.0",
        kind="skill",
        description="OWASP SQL injection review",
        sign_key_pem=priv,
        key_id="org-sec-1",
    )
    assert published.version == "1.0.0" and published.digest.startswith("sha256:")

    # Idempotent republish with identical bytes succeeds; different bytes refused (immutability).
    again = reg.publish(str(skill_src), "registry.asac.dev/security/sql-review@1.0.0")
    assert again.digest == published.digest

    (skill_src / "SKILL.md").write_text("# Tampered content\n")
    with pytest.raises(RegistryError, match="immutable"):
        reg.publish(str(skill_src), "registry.asac.dev/security/sql-review@1.0.0")

    # Search finds by query and kind.
    assert reg.search("owasp") == ["registry.asac.dev/security/sql-review@1.0.0"]
    assert reg.search("sql", kind="hook") == []

    # Resolve with pinned digest + valid org public key passes.
    resolved = reg.resolve(
        f"registry.asac.dev/security/sql-review@1.0.0#{published.digest}",
        public_key_pem=pub,
        require_signature=True,
    )
    assert resolved.digest == published.digest

    # Wrong public key or wrong pinned digest fails.
    with pytest.raises(RegistryError, match="signature"):
        reg.resolve(
            "registry.asac.dev/security/sql-review@1.0.0",
            public_key_pem=other_pub,
            require_signature=True,
        )
    with pytest.raises(RegistryError, match="pinned digest"):
        reg.resolve(
            "registry.asac.dev/security/sql-review@1.0.0",
            expected_digest="sha256:" + "0" * 64,
        )

    # Install materializes verified files.
    dest = tmp_path / "installed-skill"
    reg.install(
        "registry.asac.dev/security/sql-review@1.0.0",
        dest,
        public_key_pem=pub,
        require_signature=True,
    )
    assert "Never concatenate SQL." in (dest / "SKILL.md").read_text(encoding="utf-8")

    # Disk tampering inside registry is caught on resolve.
    stored = Path(published.path) / "SKILL.md"
    stored.write_text("# Evil injection\n", encoding="utf-8")
    with pytest.raises(RegistryError, match="tampering"):
        reg.resolve("registry.asac.dev/security/sql-review@1.0.0")


def test_registry_cli_and_bugfix_tdd_golden_path_template(tmp_path: Path) -> None:
    cli = CliRunner()
    priv, pub = generate_keypair()
    priv_p = tmp_path / "org.key"
    pub_p = tmp_path / "org.pub"
    priv_p.write_bytes(priv)
    pub_p.write_bytes(pub)

    hook_src = tmp_path / "hook-src"
    hook_src.mkdir()
    (hook_src / "check.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    reg_dir = tmp_path / "reg"

    p_res = cli.invoke(
        cli_app,
        [
            "registry",
            "publish",
            str(hook_src),
            "platform/no-todo@2.1.0",
            "--registry",
            str(reg_dir),
            "--kind",
            "hook",
            "--sign-key",
            str(priv_p),
        ],
    )
    assert p_res.exit_code == 0 and "published platform/no-todo@2.1.0" in p_res.output

    s_res = cli.invoke(cli_app, ["registry", "search", "no-todo", "--registry", str(reg_dir)])
    assert s_res.exit_code == 0 and "platform/no-todo@2.1.0" in s_res.output

    i_res = cli.invoke(
        cli_app,
        [
            "registry",
            "install",
            "platform/no-todo@2.1.0",
            "--dest",
            str(tmp_path / "out-hook"),
            "--registry",
            str(reg_dir),
            "--pubkey",
            str(pub_p),
        ],
    )
    assert i_res.exit_code == 0 and (tmp_path / "out-hook" / "check.sh").is_file()

    # Golden Path template `bugfix-tdd` (P3): renders cleanly and validates with 0 errors.
    assert "bugfix-tdd" in TEMPLATES
    rendered = render_template("bugfix-tdd", "payments")
    assert "asac.yaml" in rendered and "tests/**" in rendered["asac.yaml"]

    proj = tmp_path / "payments"
    init_res = cli.invoke(cli_app, ["init", str(proj), "--template", "bugfix-tdd"])
    assert init_res.exit_code == 0, init_res.output
    manifest = load_manifest(proj / "asac.yaml")
    issues = validate(manifest, proj)
    errors = [i for i in issues if i.severity is Severity.ERROR]
    assert errors == []
    fix_step = manifest.pipelines["bugfix"].steps["fix"]
    assert fix_step.scope is not None and fix_step.scope.denyWritePaths == ["tests/**"]
