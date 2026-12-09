"""End-to-end validation and smoke tests for examples/enterprise-showcase."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from asac.engine.evals import run_evals
from asac.engine.graph import validate_pipeline_graph
from asac.loader.load import load_manifest, load_vars
from asac.validate import Severity, validate
from tests.conftest import init_git

SHOWCASE = Path(__file__).resolve().parent.parent / "examples" / "enterprise-showcase"


def test_enterprise_showcase_validates_with_zero_errors_and_passes_unit_tests(
    tmp_path: Path,
) -> None:
    work = tmp_path / "enterprise-showcase"
    shutil.copytree(SHOWCASE, work)
    vars_file = work / "asac.vars.yaml"
    shutil.copy(work / "asac.vars.yaml.example", vars_file)

    manifest = load_manifest(work / "asac.yaml")
    vf = load_vars(vars_file)
    issues = validate(manifest, work, vf)
    errors = [i for i in issues if i.severity is Severity.ERROR]
    assert errors == [], f"unexpected validation errors: {errors}"

    # Verify all new features are declared in the manifest.
    feat = manifest.pipelines["feature"]
    assert feat.trigger is not None and feat.trigger.provider == "github"
    assert feat.steps["requirements"].scope is not None
    assert feat.steps["requirements"].scope.denyWritePaths == ["app/**", "tests/**"]
    assert feat.steps["development"].loop is not None
    assert feat.steps["development"].gate is not None
    assert feat.steps["development"].gate.type == "automated"
    assert feat.steps["review"].autonomy == "readonly"

    # L2 conditional graph validates cleanly with bounded cycles and goalGate.
    graph_pipe = manifest.pipelines["autofix-graph"]
    assert validate_pipeline_graph(graph_pipe) == []
    assert graph_pipe.steps["check"].goalGate is True

    # Project's own unittest suite passes via its tests-green.sh hook.
    proc = subprocess.run(
        [str(work / ".asac" / "hooks" / "tests-green.sh")],
        cwd=work,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr

    # Evals suite runs cleanly in disposable worktrees.
    init_git(work)
    report = run_evals(work, work / "evals", harness="fake")
    assert report.payload.total == 1 and report.payload.pass_rate == 1.0
