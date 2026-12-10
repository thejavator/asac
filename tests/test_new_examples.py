"""End-to-end validation for examples/sdd-studio-demo and examples/multirepo-product."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import yaml
from typer.testing import CliRunner

from asac.cli import app as cli_app
from asac.engine.products import ProductRepo, compute_waves
from asac.engine.routing import check_critic_distinct, parse_routing_table, resolve_route
from asac.loader.load import load_manifest, load_vars
from asac.validate import Severity, validate

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"


def test_sdd_studio_demo_validates_passes_tests_and_l4_routing(tmp_path: Path) -> None:
    work = tmp_path / "sdd-studio-demo"
    shutil.copytree(EXAMPLES / "sdd-studio-demo", work)
    vars_file = work / "asac.vars.yaml"
    shutil.copy(work / "asac.vars.yaml.example", vars_file)

    manifest = load_manifest(work / "asac.yaml")
    vf = load_vars(vars_file)
    errors = [i for i in validate(manifest, work, vf) if i.severity is Severity.ERROR]
    assert errors == [], f"validation errors: {errors}"
    assert manifest.agents["analyst"].skill_list() == [
        "grill-me",
        "write-a-prd",
        "vertical-slice",
    ]

    # Unit tests pass through the shipped hook
    proc = subprocess.run(
        [str(work / ".asac" / "hooks" / "tests-green.sh")],
        cwd=work,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr

    # L4 routing table parses cleanly and satisfies G6 critic.distinct between dev & review
    rules = parse_routing_table(vf.values)
    assert len(rules) == 3
    dev_dec = resolve_route(
        rules, step="development", capability="implementation", agent="developer"
    )
    rev_dec = resolve_route(rules, step="review", capability="code_review", agent="reviewer")
    check_critic_distinct(dev_dec.primary, rev_dec.primary, mode="provider")

    # `asac models list` works out of the box on the example
    runner = CliRunner()
    res = runner.invoke(cli_app, ["models", "list", "-f", str(work / "asac.yaml")])
    assert res.exit_code == 0, res.output
    assert "anthropic/claude-sonnet-4-6" in res.output
    assert "mistral/mistral-large-latest" in res.output


def test_multirepo_product_examples_validate_and_compute_waves(tmp_path: Path) -> None:
    base = tmp_path / "multirepo-product"
    shutil.copytree(EXAMPLES / "multirepo-product", base)

    for repo_name in ("billing-api", "checkout-web"):
        repo = base / repo_name
        shutil.copy(repo / "asac.vars.yaml.example", repo / "asac.vars.yaml")
        manifest = load_manifest(repo / "asac.yaml")
        vf = load_vars(repo / "asac.vars.yaml")
        errors = [i for i in validate(manifest, repo, vf) if i.severity is Severity.ERROR]
        assert errors == [], f"{repo_name} validation errors: {errors}"
        proc = subprocess.run(
            [str(repo / ".asac" / "hooks" / "tests-green.sh")],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr

    product_doc = yaml.safe_load((base / "product.yaml").read_text(encoding="utf-8"))
    repos = tuple(
        ProductRepo(
            project_id=r["project_id"],
            publishes=tuple(r.get("publishes") or ()),
            consumes=tuple(r.get("consumes") or ()),
            merge_after=tuple(r.get("merge_after") or ()),
        )
        for r in product_doc["repos"]
    )
    assert compute_waves(repos) == {"billing-api": 0, "checkout-web": 1}


def test_compose_docker_e2e_yaml_parses_with_optional_proxy_service() -> None:
    doc = yaml.safe_load((ROOT / "compose.docker-e2e.yaml").read_text(encoding="utf-8"))
    assert {"postgres", "portal", "daemon", "worker", "proxy"} <= set(doc["services"])
    assert doc["services"]["proxy"]["profiles"] == ["proxy"]
