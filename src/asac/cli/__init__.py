from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Annotated, Any

import typer
from pydantic import ValidationError

from asac.engine.apply import Context, Outcome
from asac.model import Manifest
from asac.templates.render import TEMPLATES, render_template

app = typer.Typer(
    help="ASAC: Agentic SDLC as Code (spec v0.4). Version 0.1 supports: init, doctor, validate, "
    "vars, plan, apply, run, worker, submit, approve, gates, status, logs, audit, evidence, "
    "learn, clean, kill.",
    no_args_is_help=True,
)
vars_app = typer.Typer(help="Inspect layer 2 (asac.vars.yaml).", no_args_is_help=True)
app.add_typer(vars_app, name="vars")
evidence_app = typer.Typer(help="Inspect and bootstrap evidence.", no_args_is_help=True)
app.add_typer(evidence_app, name="evidence")

ManifestOpt = Annotated[Path, typer.Option("--file", "-f", help="Path to asac.yaml.")]


@app.callback()
def main() -> None:
    """ASAC command line."""


@app.command()
def version() -> None:
    """Print the implementation and the spec version it targets."""
    from asac import SPEC_VERSION, __version__

    typer.echo(f"asac {__version__} (spec {SPEC_VERSION})")


def _vars_path(manifest: Path, vars_opt: Path | None) -> Path:
    return vars_opt or manifest.parent / "asac.vars.yaml"


def _load(manifest: Path):  # type: ignore[no-untyped-def]
    from asac.loader.load import DuplicateKey, load_manifest

    try:
        return load_manifest(manifest)
    except FileNotFoundError:
        typer.echo(f"error: {manifest} not found", err=True)
        raise typer.Exit(1) from None
    except DuplicateKey as exc:
        typer.echo(f"error {manifest.name}: {exc}", err=True)
        raise typer.Exit(1) from None
    except ValidationError as e:
        from asac.loader.load import describe_validation_error

        for line in describe_validation_error(e):
            typer.echo(line, err=True)
        raise typer.Exit(1) from None


@app.command()
def validate(
    file: ManifestOpt = Path("asac.yaml"),
    vars_file: Annotated[Path | None, typer.Option("--vars")] = None,
    bundle: Annotated[
        Path | None, typer.Option("--bundle", help="Signed governance bundle JSON to enforce.")
    ] = None,
    pubkey: Annotated[
        Path | None, typer.Option("--pubkey", help="Ed25519 public key PEM for --bundle.")
    ] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Validate asac.yaml (and asac.vars.yaml if present). Exit 1 on errors."""
    from asac.governance.bundle import BundleError, load_signed_bundle, merge_strict, verify_bundle
    from asac.loader.load import load_vars
    from asac.validate import Issue, Severity
    from asac.validate import validate as run

    manifest = _load(file)
    vp = _vars_path(file, vars_file)
    vf = load_vars(vp) if vp.exists() else None
    issues = run(manifest, file.parent, vf)
    if bundle is not None:
        if pubkey is None or not pubkey.is_file():
            typer.echo("error: --pubkey is required when --bundle is given", err=True)
            raise typer.Exit(1)
        try:
            signed = load_signed_bundle(bundle)
            parsed_bundle, _, warnings = verify_bundle(signed, pubkey.read_bytes())
        except BundleError as exc:
            issues.append(Issue("ASAC029", Severity.ERROR, "bundle", str(exc)))
        else:
            for w in warnings:
                issues.append(Issue("ASAC029", Severity.WARNING, "bundle", w))
            domains = list((vf.values.get("sandbox_domains") or []) if vf is not None else [])
            merged = merge_strict(parsed_bundle, manifest, sandbox_domains=domains)
            for v in merged.violations:
                issues.append(Issue("ASAC029", Severity.ERROR, v.path, v.message))
    if as_json:
        typer.echo(json.dumps([{**i.__dict__, "severity": i.severity.value} for i in issues]))
    else:
        for i in issues:
            typer.echo(f"{i.severity.value} {i.code} {i.path}: {i.message}", err=True)
    errors = [i for i in issues if i.severity is Severity.ERROR]
    if not as_json:
        typer.echo(f"{len(errors)} error(s), {len(issues) - len(errors)} warning(s)")
    raise typer.Exit(1 if errors else 0)


def _var_report(file: Path, vars_file: Path | None) -> tuple[list[str], list[str]]:
    from asac.loader.load import load_vars

    manifest = _load(file)
    vp = _vars_path(file, vars_file)
    # No values file yet: every variable without a default is simply still to be set.
    provided = set(load_vars(vp).user_values()) if vp.exists() else set()
    declared = {k for k, v in manifest.variables.items() if v.default is None}
    return sorted(declared - provided), sorted(provided - set(manifest.variables))


@vars_app.command("check")
def vars_check(
    file: ManifestOpt = Path("asac.yaml"),
    vars_file: Annotated[Path | None, typer.Option("--vars")] = None,
) -> None:
    """Fail if a declared variable without default has no value."""
    missing, _ = _var_report(file, vars_file)
    for k in missing:
        typer.echo(f"missing: {k}", err=True)
    raise typer.Exit(1 if missing else 0)


@vars_app.command("diff")
def vars_diff(
    file: ManifestOpt = Path("asac.yaml"),
    vars_file: Annotated[Path | None, typer.Option("--vars")] = None,
) -> None:
    """Show missing and unused variables (reserved keys are never unused)."""
    missing, unused = _var_report(file, vars_file)
    for k in missing:
        typer.echo(f"missing: {k}")
    for k in unused:
        typer.echo(f"unused: {k}")
    raise typer.Exit(1 if missing else 0)


GITIGNORE_ENTRIES = ("asac.vars.yaml", ".asac-state/")

STACK_MARKERS = {
    "pom.xml": "java",
    "build.gradle": "java",
    "package.json": "node",
    "pyproject.toml": "python",
    "go.mod": "go",
}


def detect_stack(path: Path) -> str:
    for marker, stack in STACK_MARKERS.items():
        if (path / marker).exists():
            return stack
    return "generic"


@app.command()
def init(
    path: Annotated[Path, typer.Argument()] = Path("."),
    name: Annotated[str | None, typer.Option("--name")] = None,
    template: Annotated[str, typer.Option("--template")] = "minimal",
    force: Annotated[bool, typer.Option("--force")] = False,
) -> None:
    """Create asac.yaml and the .asac/ layout, detecting the project stack."""
    if template not in TEMPLATES:
        typer.echo(f"error: unknown template '{template}' ({', '.join(TEMPLATES)})", err=True)
        raise typer.Exit(1)
    path.mkdir(parents=True, exist_ok=True)
    workspace = name or path.resolve().name
    stack = detect_stack(path)
    files = _template_files(template, workspace)
    clash = [rel for rel in files if (path / rel).exists()]
    if clash and not force:
        typer.echo(f"error: {path / clash[0]} exists (use --force)", err=True)
        raise typer.Exit(1)
    for rel, text in files.items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        if target.suffix == ".sh":
            target.chmod(0o755)
    for sub in ("policies", "hooks", "knowledge", "instructions"):
        (path / ".asac" / sub).mkdir(parents=True, exist_ok=True)
    if template != "minimal":  # the empty manifest is the only file `minimal` creates (F66.8)
        _ignore_local_files(path)
    typer.echo(f"created {path / 'asac.yaml'} (stack: {stack}, template: {template})")
    if template == "feature":
        typer.echo("next: cp asac.vars.yaml.example asac.vars.yaml, then asac vars check")
        if stack not in ("python", "generic"):
            typer.echo(
                f"note: the tests-green hook runs python3 -m unittest; edit "
                f".asac/hooks/tests-green.sh for a {stack} project"
            )


def _template_files(template: str, workspace: str) -> dict[str, str]:
    """The files a template creates, as relative path -> text. ``__NAME__`` is the workspace."""
    return render_template(template, workspace)


def _ignore_local_files(path: Path) -> None:
    """Keep the local values and the state folder out of git, without touching other lines."""
    target = path / ".gitignore"
    have = target.read_text(encoding="utf-8").splitlines() if target.exists() else []
    missing = [e for e in GITIGNORE_ENTRIES if e not in have]
    if missing:
        text = "\n".join([*have, *missing]) + "\n"
        target.write_text(text, encoding="utf-8")


# --- execution (M2): plan, apply, run, status, gates, approve, evidence, logs, audit ---

EXIT_OK, EXIT_ERROR, EXIT_WAITING, EXIT_BLOCKED = 0, 1, 2, 3
HarnessOpt = Annotated[
    str | None,
    typer.Option("--harness", help="Override every agent's harness (e.g. 'fake')."),
]
PipelineOpt = Annotated[str | None, typer.Option("--pipeline", "-p", help="Pipeline name.")]


def _ctx_or_exit(manifest_path: Path, pipeline: str | None, harness: str | None = None):  # type: ignore[no-untyped-def]
    from asac.adapters import harness_available
    from asac.engine.runtime import make_context, project_root, store_for

    manifest = _load(manifest_path)
    if pipeline is None:
        if len(manifest.pipelines) != 1:
            names = ", ".join(manifest.pipelines) or "none"
            typer.echo(f"error: choose a pipeline with --pipeline ({names})", err=True)
            raise typer.Exit(EXIT_ERROR)
        pipeline = next(iter(manifest.pipelines))
    if pipeline not in manifest.pipelines:
        typer.echo(f"error: unknown pipeline '{pipeline}'", err=True)
        raise typer.Exit(EXIT_ERROR)
    if harness is not None and not harness_available(harness):
        typer.echo(f"error: harness '{harness}' has no adapter in this build", err=True)
        raise typer.Exit(EXIT_ERROR)
    store = store_for(manifest_path)
    root = project_root(manifest_path)
    return make_context(manifest, pipeline, store, root, harness), pipeline


@app.command()
def plan(
    file: ManifestOpt = Path("asac.yaml"),
    pipeline: PipelineOpt = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Show the step order, gates and estimated cost. Changes nothing."""
    from asac.engine.plan import build_plan, render_plan

    manifest = _load(file)
    name = _pick_pipeline(manifest, pipeline)
    p = build_plan(manifest, name)
    if as_json:
        typer.echo(
            json.dumps(
                {
                    "pipeline": p.pipeline,
                    "steps": [
                        {
                            "id": s.id,
                            "level": s.level,
                            "capability": s.capability,
                            "agent": s.agent,
                            "mode": s.mode,
                            "gate": s.gate,
                            "requires": list(s.requires),
                            "produces": list(s.produces),
                        }
                        for s in p.steps
                    ],
                    "estimated_tokens": p.estimated_tokens,
                    "budget_tokens": p.budget_tokens,
                },
                indent=2,
            )
        )
    else:
        for line in render_plan(p):
            typer.echo(line)
    if p.over_budget:
        raise typer.Exit(EXIT_BLOCKED)


def _pick_pipeline(manifest: Manifest, pipeline: str | None) -> str:
    if pipeline is None:
        if len(manifest.pipelines) != 1:
            typer.echo("error: choose a pipeline with --pipeline", err=True)
            raise typer.Exit(EXIT_ERROR)
        return next(iter(manifest.pipelines))
    if pipeline not in manifest.pipelines:
        typer.echo(f"error: unknown pipeline '{pipeline}'", err=True)
        raise typer.Exit(EXIT_ERROR)
    return pipeline


def _report(outcome: Outcome, manifest_path: Path | None = None) -> None:
    typer.echo(f"run {outcome.run_id}: {outcome.message}")
    for g in outcome.gates:
        typer.echo(f"gate {g} is pending. Approve with: asac approve {g}")
    if manifest_path is not None:
        _tell_where_the_work_is(manifest_path, outcome.run_id)


def _tell_where_the_work_is(manifest_path: Path, run_id: str) -> None:
    """When a step waits for a person: the worktree to work in, and how to hand it back."""
    from asac.engine.runtime import recorded_workspace

    try:
        store = store_for_path(manifest_path)
        waiting = "handoff" in store.list_steps(run_id).values()
        work = recorded_workspace(store, run_id) if waiting else None
    except Exception:  # a report must never fail the command it reports on
        return
    if work is None:
        return
    typer.echo(f"work in: {work}\n  cd {work}\nwhen done: asac submit {run_id}")


def _run_engine(
    manifest_path: Path,
    pipeline: str | None,
    run_id: str | None,
    harness: str | None,
    only: str | None = None,
    request_text: str | None = None,
) -> None:
    from asac.engine.apply import create_run, execute
    from asac.engine.request import RequestError, load_request_arg
    from asac.ports.state import StateError

    req_data = None
    if request_text is not None:
        try:
            req_data = load_request_arg(
                request_text, source="cli", author=os.environ.get("USER", "cli")
            )
        except RequestError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(EXIT_ERROR) from None
    ctx, name = _ctx_or_exit(manifest_path, pipeline, harness)
    rid = run_id or f"run_{name}_{ctx.store.list_runs().__len__() + 1:04d}"
    try:
        create_run(ctx, rid, request=req_data)
        outcome = execute(ctx, rid, only=only)
    except StateError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    _report(outcome, manifest_path)
    raise typer.Exit(int(outcome.code))


@app.command()
def apply(
    file: ManifestOpt = Path("asac.yaml"),
    pipeline: PipelineOpt = None,
    resume: Annotated[str | None, typer.Option("--resume", help="Run id to continue.")] = None,
    run_id: Annotated[str | None, typer.Option("--run-id", help="Id for a new run.")] = None,
    harness: HarnessOpt = None,
    request: Annotated[
        str | None,
        typer.Option(
            "--request",
            help="Request text (or @path to a file) written into the run's worktree as REQUEST.md.",
        ),
    ] = None,
    reopen: Annotated[
        bool, typer.Option("--reopen", help="With --resume: reopen the rejected gate first.")
    ] = False,
    watch: Annotated[
        bool,
        typer.Option("--watch", help="Stay in the foreground and continue after each decision."),
    ] = False,
    poll: Annotated[
        float, typer.Option("--poll", help="Seconds between checks with --watch.")
    ] = 2.0,
    enqueue: Annotated[
        bool,
        typer.Option(
            "--enqueue", help="Put the run in the job queue for `asac worker`; run nothing."
        ),
    ] = False,
    remote: Annotated[
        bool,
        typer.Option("--remote", help="Start the run on a remote ASAC portal via HTTPS."),
    ] = False,
    portal: Annotated[
        str | None, typer.Option("--portal", help="Remote portal URL (or ASAC_PORTAL_URL).")
    ] = None,
    project: Annotated[
        str | None, typer.Option("--project", help="Project id on the remote portal.")
    ] = None,
) -> None:
    """Execute a pipeline. Exits 2 at a gate (never waits unless --watch)."""
    if remote:
        from asac.cli.remote import RemoteError, RemotePortalClient

        url = portal or os.environ.get("ASAC_PORTAL_URL")
        pid = project or os.environ.get("ASAC_PROJECT")
        if not url or not pid or not pipeline:
            typer.echo(
                "error: --remote requires --portal URL, --project ID, and --pipeline NAME",
                err=True,
            )
            raise typer.Exit(EXIT_ERROR)
        title = (request or "").splitlines()[0][:120] if request else ""
        try:
            res = RemotePortalClient(url).start_run(
                pid, pipeline, request_title=title, request_body=request or ""
            )
        except RemoteError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(EXIT_ERROR) from None
        typer.echo(f"started remote run {res['run_id']} on {url} (project {pid})")
        return
    if enqueue:
        if watch or resume is not None or reopen:
            typer.echo("error: --enqueue starts a new run: it cannot be combined with "
                       "--watch, --resume or --reopen", err=True)  # fmt: skip
            raise typer.Exit(EXIT_ERROR)
        _enqueue(file, pipeline, run_id, harness, request)
        return
    if watch:
        _watch(file, pipeline, resume, run_id, harness, reopen, poll, request)
        return
    if reopen and resume is None:
        typer.echo("error: --reopen needs --resume <run-id>", err=True)
        raise typer.Exit(EXIT_ERROR)
    if resume is not None:
        if request is not None:
            typer.echo("error: --request is only for a new run, not --resume", err=True)
            raise typer.Exit(EXIT_ERROR)
        _resume(file, resume, harness, reopen)
        return
    _run_engine(file, pipeline, run_id, harness, request_text=request)


def _jobs_for(manifest_path: Path):  # type: ignore[no-untyped-def]
    """The job queue next to the run state (Postgres if ASAC_STATE_URL is set, else SQLite)."""
    from asac.adapters import open_jobs
    from asac.engine.runtime import project_root

    return open_jobs(project_root(manifest_path))


def _enqueue(
    manifest_path: Path,
    pipeline: str | None,
    run_id: str | None,
    harness: str | None,
    request_text: str | None = None,
) -> None:
    """Queue a run for a worker. Everything that can be refused now is refused now."""
    import uuid

    from asac.engine.request import RequestError, load_request_arg
    from asac.engine.worker import RunRequest, enqueue_run

    req_data = None
    if request_text is not None:
        try:
            req_data = load_request_arg(
                request_text, source="cli", author=os.environ.get("USER", "cli")
            )
        except RequestError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(EXIT_ERROR) from None
    _, name = _ctx_or_exit(manifest_path, pipeline, harness)  # unknown pipeline or harness
    rid = run_id or f"run_{name}_{uuid.uuid4().hex[:8]}"
    queue = _jobs_for(manifest_path)
    try:
        job_id = enqueue_run(queue, RunRequest(name, rid, harness, request=req_data))
    finally:
        queue.close()
    typer.echo(f"job {job_id} queued: run {rid} ({name}). Start a worker: asac worker")


def _watch(
    manifest_path: Path,
    pipeline: str | None,
    resume: str | None,
    run_id: str | None,
    harness: str | None,
    reopen: bool,
    poll: float,
    request_text: str | None = None,
) -> None:
    """Run, then keep continuing each time a gate is decided or evidence is recorded."""
    import time

    from asac.engine.apply import create_run, execute
    from asac.engine.request import RequestError, load_request_arg
    from asac.engine.runtime import make_context, project_root, store_for
    from asac.ports.state import StateError

    if resume is None:
        req_data = None
        if request_text is not None:
            try:
                req_data = load_request_arg(
                    request_text, source="cli", author=os.environ.get("USER", "cli")
                )
            except RequestError as exc:
                typer.echo(f"error: {exc}", err=True)
                raise typer.Exit(EXIT_ERROR) from None
        ctx, name = _ctx_or_exit(manifest_path, pipeline, harness)
        rid = run_id or f"run_{name}_{len(ctx.store.list_runs()) + 1:04d}"
        try:
            create_run(ctx, rid, request=req_data)
        except StateError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(EXIT_ERROR) from None
    else:
        rid = resume
        if reopen:
            _resume(manifest_path, rid, harness, True, run=False)
    store = store_for(manifest_path)
    manifest = _load(manifest_path)
    last = ""
    try:
        while True:
            try:
                rec = store.get_run(rid)
            except Exception:
                typer.echo(f"error: run '{rid}' not found", err=True)
                raise typer.Exit(EXIT_ERROR) from None
            ctx = make_context(manifest, rec.pipeline, store, project_root(manifest_path), harness)
            try:
                outcome = execute(ctx, rid)
            except StateError as exc:
                typer.echo(f"error: {exc}", err=True)
                raise typer.Exit(EXIT_ERROR) from None
            text = f"run {outcome.run_id}: {outcome.message}"
            if text != last:
                _report(outcome)
                last = text
            if int(outcome.code) != EXIT_WAITING:
                raise typer.Exit(int(outcome.code))
            time.sleep(poll)
    except KeyboardInterrupt:
        typer.echo("stopped watching; the run keeps its state (asac apply --resume).")
        raise typer.Exit(EXIT_WAITING) from None


def _auto_resume(manifest_path: Path, run_id: str, harness: str | None) -> None:
    """After a human decision, continue the run unless it is finished or broken."""
    store = store_for_path(manifest_path)
    try:
        status = store.get_run(run_id).status
    except Exception:
        return
    if status in ("running", "gate_waiting"):
        _resume(manifest_path, run_id, harness, exit_after=False)


def _resume(
    manifest_path: Path,
    run_id: str,
    harness: str | None,
    reopen: bool = False,
    run: bool = True,
    exit_after: bool = True,
) -> None:
    from asac.ports.state import NotFound, StateError

    manifest = _load(manifest_path)
    from asac.engine.runtime import make_context, project_root, store_for

    store = store_for(manifest_path)
    try:
        rec = store.get_run(run_id)
    except NotFound:
        typer.echo(f"error: run '{run_id}' not found", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    ctx = make_context(manifest, rec.pipeline, store, project_root(manifest_path), harness)
    if reopen:
        from asac.engine.apply import reopen as reopen_run
        from asac.ports.state import StateError

        try:
            gates = reopen_run(ctx, run_id, os.environ.get("USER", "unknown"))
        except StateError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(EXIT_ERROR) from None
        typer.echo(f"reopened: {', '.join(gates)}")
    if run:
        _run_engine_with(ctx, run_id, exit_after=exit_after)


def _run_engine_with(ctx: Context, run_id: str, *, exit_after: bool = True) -> None:
    from asac.engine.apply import execute
    from asac.ports.state import StateError

    try:
        outcome = execute(ctx, run_id)
    except StateError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    _report(outcome, (ctx.root / "asac.yaml") if ctx.root is not None else None)
    if exit_after:
        raise typer.Exit(int(outcome.code))


@app.command()
def worker(
    file: Annotated[
        Path | None,
        typer.Option(
            "-f",
            "--file",
            help="Fallback manifest for single-project mode (optional with --multi-project).",
        ),
    ] = None,
    data: Annotated[
        Path | None,
        typer.Option(
            "--data",
            help="Portal data folder for ProjectRegistry (used when ASAC_STATE_URL is unset).",
        ),
    ] = None,
    multi_project: Annotated[
        bool,
        typer.Option(
            "--multi-project",
            help="Resolve each job's project_id dynamically from the shared ProjectRegistry.",
        ),
    ] = False,
    once: Annotated[
        bool, typer.Option("--once", help="Handle the jobs that are due, then stop.")
    ] = False,
    poll: Annotated[
        float, typer.Option("--poll", help="Seconds to wait for a job when the queue is empty.")
    ] = 2.0,
) -> None:
    """Run jobs queued by `asac apply --enqueue`, portal or daemon (single or multi-project)."""
    import time

    from asac.adapters import open_jobs, open_projects
    from asac.engine.worker import RunRequest, execute_run_request, work_once

    env_multi = os.environ.get("ASAC_MULTI_PROJECT", "").lower() in ("1", "true", "yes")
    use_registry = multi_project or env_multi or data is not None
    fallback: Path | None = file
    if fallback is None and not use_registry:
        fallback = Path("asac.yaml")
    if fallback is not None and not use_registry:
        _ = _load(fallback)

    registry = open_projects(data or Path(".asac-portal")) if use_registry else None

    def execute_request(req: RunRequest):  # type: ignore[no-untyped-def]
        return execute_run_request(req, registry=registry, fallback_manifest=fallback)

    queue_root = fallback.resolve().parent if fallback is not None else (data or Path.cwd())
    queue = open_jobs(queue_root)
    try:
        while True:
            done = work_once(queue, execute_request)
            if done is not None:
                typer.echo(f"job {done.job_id}  {done.run_id}  {done.result}")
                continue
            if once:
                return
            time.sleep(poll)
    except KeyboardInterrupt:
        typer.echo("worker stopped")
    finally:
        close_q = getattr(queue, "close", None)
        if callable(close_q):
            close_q()
        if registry is not None:
            close_r = getattr(registry, "close", None)
            if callable(close_r):
                close_r()


@app.command()
def run(
    step: Annotated[str | None, typer.Argument(help="Run only this step.")] = None,
    file: ManifestOpt = Path("asac.yaml"),
    pipeline: PipelineOpt = None,
    harness: HarnessOpt = None,
) -> None:
    """Create a run and execute it (same exit codes as apply). With a step, run only that step."""
    _run_engine(file, pipeline, None, harness, only=step)


@app.command()
def status(
    file: ManifestOpt = Path("asac.yaml"),
    run_id: Annotated[str | None, typer.Option("--run-id")] = None,
    remote: Annotated[
        bool, typer.Option("--remote", help="Query a remote ASAC portal via HTTPS.")
    ] = False,
    portal: Annotated[
        str | None, typer.Option("--portal", help="Remote portal URL (or ASAC_PORTAL_URL).")
    ] = None,
    project: Annotated[
        str | None, typer.Option("--project", help="Project id on the remote portal.")
    ] = None,
) -> None:
    """Show runs, or the steps of one run."""
    if remote:
        from asac.cli.remote import RemoteError, RemotePortalClient

        url = portal or os.environ.get("ASAC_PORTAL_URL")
        pid = project or os.environ.get("ASAC_PROJECT")
        if not url or not pid:
            typer.echo("error: --remote requires --portal URL and --project ID", err=True)
            raise typer.Exit(EXIT_ERROR)
        cli = RemotePortalClient(url)
        try:
            if run_id is None:
                runs = cli.list_runs(pid)
                if not runs:
                    typer.echo("no runs")
                for r in runs:
                    typer.echo(f"{r['run_id']}  {r['pipeline']:<12} {r['status']}")
                return
            detail = cli.get_run(pid, run_id)
        except RemoteError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(EXIT_ERROR) from None
        r_obj = detail["run"]
        typer.echo(f"{r_obj['run_id']}  {r_obj['pipeline']}  {r_obj['status']}")
        for step in r_obj.get("steps", []):
            typer.echo(f"  {step['id']:<14} {step['status']}")
        return

    from asac.ports.state import NotFound

    store = store_for_path(file)
    if run_id is None:
        runs = store.list_runs()
        if not runs:
            typer.echo("no runs")
        for r in runs:
            typer.echo(f"{r.run_id}  {r.pipeline:<12} {r.status}")
        return
    try:
        rec = store.get_run(run_id)
    except NotFound:
        typer.echo(f"error: run '{run_id}' not found", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    typer.echo(f"{rec.run_id}  {rec.pipeline}  {rec.status}")
    for sid, st in store.list_steps(run_id).items():
        typer.echo(f"  {sid:<14} {st}")


def store_for_path(file: Path):  # type: ignore[no-untyped-def]
    from asac.engine.runtime import store_for

    return store_for(file)


@app.command()
def gates(
    file: ManifestOpt = Path("asac.yaml"),
    status_filter: Annotated[str | None, typer.Option("--status")] = None,
) -> None:
    """List gates, pending ones first."""
    store = store_for_path(file)
    for g in store.list_gates(status_filter):
        role = g.role or "-"
        due = f" due {g.timeout_at}" if g.timeout_at else ""
        commit = f" commit={g.subject[:12]}" if g.subject else ""
        typer.echo(f"{g.gate_id}  {g.status:<9} role={role}{due}{commit}")


@app.command()
def approve(
    gate_id: Annotated[str, typer.Argument()],
    file: ManifestOpt = Path("asac.yaml"),
    role: Annotated[list[str], typer.Option("--role", help="Roles held by the approver.")] = [],  # noqa: B006
    by: Annotated[str | None, typer.Option("--by")] = None,
    comment: Annotated[str | None, typer.Option("--comment")] = None,
    reject: Annotated[bool, typer.Option("--reject")] = False,
    harness: HarnessOpt = None,
    no_resume: Annotated[
        bool, typer.Option("--no-resume", help="Only record the decision.")
    ] = False,
    remote: Annotated[
        bool, typer.Option("--remote", help="Decide the gate on a remote ASAC portal via HTTPS.")
    ] = False,
    portal: Annotated[
        str | None, typer.Option("--portal", help="Remote portal URL (or ASAC_PORTAL_URL).")
    ] = None,
    project: Annotated[
        str | None, typer.Option("--project", help="Project id on the remote portal.")
    ] = None,
) -> None:
    """Approve (or reject) a pending gate, then continue the run (unless --no-resume)."""
    if remote:
        from asac.cli.remote import RemoteError, RemotePortalClient

        url = portal or os.environ.get("ASAC_PORTAL_URL")
        pid = project or os.environ.get("ASAC_PROJECT")
        if not url or not pid:
            typer.echo("error: --remote requires --portal URL and --project ID", err=True)
            raise typer.Exit(EXIT_ERROR)
        try:
            res = RemotePortalClient(url).decide_gate(
                pid, gate_id, "reject" if reject else "approve", comment=comment or ""
            )
        except RemoteError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(EXIT_ERROR) from None
        typer.echo(f"{gate_id}: {res['gate']['status']} ({res.get('resumed', '')})")
        return

    from asac.engine.apply import Forbidden, decide_gate
    from asac.ports.state import GateError, NotFound, StateError

    store = store_for_path(file)
    who = by or os.environ.get("USER", "unknown")
    try:
        g = decide_gate(
            store, gate_id, "rejected" if reject else "approved", who, set(role), comment
        )
    except Forbidden as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_BLOCKED) from None
    except (NotFound, GateError, StateError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    typer.echo(f"gate {g.gate_id} {g.status} by {g.decided_by}")
    if no_resume:
        typer.echo(f"continue with: asac apply --resume {g.run_id}")
    elif g.status == "approved":
        _auto_resume(file, g.run_id, harness)


@app.command()
def submit(
    run_id: Annotated[str, typer.Argument(help="Run whose step you worked on.")],
    file: ManifestOpt = Path("asac.yaml"),
    by: Annotated[str | None, typer.Option("--by", help="Who hands the step back.")] = None,
    harness: HarnessOpt = None,
    remote: Annotated[
        bool,
        typer.Option(
            "--remote", help="Submit a pushed commit SHA to a remote portal for P8 verification."
        ),
    ] = False,
    portal: Annotated[
        str | None, typer.Option("--portal", help="Remote portal URL for --remote.")
    ] = None,
    project: Annotated[
        str | None, typer.Option("--project", help="Project id on the remote portal.")
    ] = None,
    sha: Annotated[
        str | None, typer.Option("--sha", help="Pushed commit SHA for --remote.")
    ] = None,
    note: Annotated[str, typer.Option("--note", help="Optional note for --remote.")] = "",
) -> None:
    """Hand back the step you worked on. Its checks run; its evidence is recorded if they pass."""
    if remote:
        import subprocess

        from asac.cli.remote import RemoteError, RemotePortalClient

        url = portal or os.environ.get("ASAC_PORTAL_URL")
        pid = project or os.environ.get("ASAC_PROJECT")
        resolved_sha = sha
        if not resolved_sha:
            done = subprocess.run(
                ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False
            )
            if done.returncode == 0 and done.stdout.strip():
                resolved_sha = done.stdout.strip()
        if not url or not pid or not resolved_sha:
            typer.echo(
                "error: --remote requires --portal URL, --project ID, and --sha COMMIT "
                "(or a git checkout with HEAD)",
                err=True,
            )
            raise typer.Exit(EXIT_ERROR)
        try:
            res = RemotePortalClient(url).submit_remote(pid, run_id, resolved_sha, note=note)
        except RemoteError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(EXIT_ERROR) from None
        typer.echo(
            f"submitted {res['commit_sha'][:12]} for {res['run_id']} ({res['verification_status']})"
        )
        return

    from asac.engine.apply import submit_step
    from asac.engine.runtime import make_context, project_root
    from asac.ports.state import NotFound, StateError

    manifest = _load(file)
    store = store_for_path(file)
    who = by or os.environ.get("USER", "unknown")
    try:
        rec = store.get_run(run_id)
    except NotFound:
        typer.echo(f"error: run '{run_id}' not found", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    ctx = make_context(manifest, rec.pipeline, store, project_root(file), harness)
    try:
        outcome = submit_step(ctx, run_id, who)
    except StateError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    _report(outcome, file)
    raise typer.Exit(int(outcome.code))


@app.command()
def login(
    portal: Annotated[str, typer.Option("--portal", help="Portal base URL (https://...).")],
    persona: Annotated[
        str | None,
        typer.Option("--persona", help="Dev persona id when the portal runs with ASAC_ENV=dev."),
    ] = None,
    timeout: Annotated[
        float, typer.Option("--timeout", help="Seconds to wait for OIDC browser approval.")
    ] = 300.0,
) -> None:
    """Authenticate the CLI to a remote ASAC portal (outbound only, R1)."""
    from asac.cli.remote import RemoteError, RemotePortalClient

    cli = RemotePortalClient(portal)
    try:
        if persona:
            prof = cli.login_dev(persona)
        else:
            ch = cli.start_device_login()
            typer.echo(f"Open {ch.verification_uri_complete} in your browser to sign in via OIDC.")
            typer.echo(f"Confirmation code: {ch.user_code}")
            prof = cli.poll_device_login(
                ch.device_code, timeout=timeout, interval=float(ch.interval)
            )
    except RemoteError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    typer.echo(f"signed in to {prof.portal_url} as {prof.user_name}")


@app.command()
def checkout(
    run_id: Annotated[str, typer.Argument(help="Run id to take over locally.")],
    portal: Annotated[
        str | None, typer.Option("--portal", help="Portal base URL (or ASAC_PORTAL_URL).")
    ] = None,
    project: Annotated[
        str | None, typer.Option("--project", help="Project id (or ASAC_PROJECT).")
    ] = None,
    exec_git: Annotated[
        bool,
        typer.Option("--exec", help="Run `git fetch origin <branch> && git checkout <branch>`."),
    ] = False,
) -> None:
    """Take over a portal run in your local terminal/IDE (outbound pull under R1)."""
    import subprocess

    from asac.cli.remote import RemoteError, RemotePortalClient

    url = portal or os.environ.get("ASAC_PORTAL_URL")
    pid = project or os.environ.get("ASAC_PROJECT")
    if not url or not pid:
        typer.echo("error: checkout requires --portal URL and --project ID", err=True)
        raise typer.Exit(EXIT_ERROR)
    try:
        bundle = RemotePortalClient(url).takeover(pid, run_id)
    except RemoteError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    typer.echo(f"run {bundle['run_id']} ({bundle['pipeline']}) handed off to local CLI")
    branch = bundle.get("branch")
    if branch:
        if exec_git:
            subprocess.run(["git", "fetch", "origin", branch], check=True)  # noqa: S603, S607
            subprocess.run(["git", "checkout", branch], check=True)  # noqa: S603, S607
            typer.echo(f"checked out {branch}")
        else:
            typer.echo(f"  git fetch origin {branch} && git checkout {branch}")
    typer.echo(
        f"when done, push your commit and run:\n"
        f"  asac submit {bundle['run_id']} --remote --portal {url} --project {pid}"
    )


@app.command()
def deliver(
    run_id: Annotated[str, typer.Argument(help="Completed run id to push and open a PR/MR for.")],
    portal: Annotated[
        str | None, typer.Option("--portal", help="Portal base URL (or ASAC_PORTAL_URL).")
    ] = None,
    project: Annotated[
        str | None, typer.Option("--project", help="Project id (or ASAC_PROJECT).")
    ] = None,
) -> None:
    """Trigger remote git push & PR/MR opening on a completed portal run."""
    from asac.cli.remote import RemoteError, RemotePortalClient

    url = portal or os.environ.get("ASAC_PORTAL_URL")
    pid = project or os.environ.get("ASAC_PROJECT")
    if not url or not pid:
        typer.echo("error: deliver requires --portal URL and --project ID", err=True)
        raise typer.Exit(EXIT_ERROR)
    try:
        res = RemotePortalClient(url).deliver_run(pid, run_id)
    except RemoteError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    typer.echo(f"delivery requested for {res['run_id']} on {url}")


@evidence_app.command("show")
def evidence_show(
    run_id: Annotated[str, typer.Argument()],
    file: ManifestOpt = Path("asac.yaml"),
) -> None:
    """List the evidence recorded for a run."""
    store = store_for_path(file)
    for e in store.list_evidence(run_id):
        flags = []
        if e.bootstrapped:
            flags.append("bootstrapped")
        if e.approved_by:
            flags.append(f"approved_by={e.approved_by}")
        extra = f"  [{', '.join(flags)}]" if flags else ""
        typer.echo(f"{e.evidence_id}  by {e.produced_by}  at {e.at}{extra}")


@evidence_app.command("verify")
def evidence_verify(
    run_id: Annotated[str, typer.Argument()],
    file: ManifestOpt = Path("asac.yaml"),
) -> None:
    """Check that every requirement of the run's completed steps is satisfied."""
    manifest = _load(file)
    store = store_for_path(file)
    try:
        rec = store.get_run(run_id)
    except Exception:
        typer.echo(f"error: run '{run_id}' not found", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    pipe = manifest.pipelines[rec.pipeline]
    steps = store.list_steps(run_id)
    problems = []
    for sid, step in pipe.steps.items():
        if steps.get(sid) != "completed":
            continue
        for ev in step.requiresEvidence:
            if not store.has_evidence(run_id, ev):
                problems.append(f"{sid} requires {ev}")
    if problems:
        for p in problems:
            typer.echo(f"missing: {p}", err=True)
        raise typer.Exit(EXIT_ERROR)
    typer.echo("evidence ok")


@evidence_app.command("bootstrap")
def evidence_bootstrap(
    run_id: Annotated[str, typer.Argument()],
    evidence: Annotated[str, typer.Option("--evidence", help="Evidence id to record.")],
    file: ManifestOpt = Path("asac.yaml"),
    by: Annotated[str | None, typer.Option("--by")] = None,
    harness: HarnessOpt = None,
    no_resume: Annotated[
        bool, typer.Option("--no-resume", help="Only record the evidence.")
    ] = False,
) -> None:
    """Record evidence produced outside ASAC (marked bootstrapped, never agent-produced)."""
    from asac import clock
    from asac.ports.state import EvidenceExists, NotFound

    store = store_for_path(file)
    who = by or os.environ.get("USER", "unknown")
    try:
        store.add_evidence(
            run_id,
            evidence,
            produced_by="bootstrap",
            at=clock.now_iso(),
            approved_by=who,
            bootstrapped=True,
        )
    except EvidenceExists as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    except NotFound as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    store.append_audit(run_id, who, "evidence.bootstrapped", clock.now_iso(), detail=evidence)
    typer.echo(f"recorded {evidence} (bootstrapped by {who})")
    if not no_resume:
        _auto_resume(file, run_id, harness)


@app.command()
def logs(
    run_id: Annotated[str, typer.Argument()],
    file: ManifestOpt = Path("asac.yaml"),
    as_json: Annotated[bool, typer.Option("--json", help="Emit OTel-shaped spans.")] = False,
) -> None:
    """Show the audit trail of a run, in order."""
    store = store_for_path(file)
    records = store.audit(run_id)
    if as_json:
        # One OpenTelemetry-shaped span per audit record (offline; export is up to the user).
        trace = hashlib.sha256(run_id.encode()).hexdigest()[:32]  # stable across processes
        typer.echo(
            json.dumps(
                [
                    {
                        "trace_id": trace,
                        "span_id": f"{a.seq:016x}",
                        "name": a.action,
                        "start_time": a.at,
                        "attributes": {
                            "asac.run_id": run_id,
                            "asac.step_id": a.step_id or "",
                            "asac.actor": a.actor,
                            "asac.detail": a.detail,
                        },
                    }
                    for a in records
                ],
                indent=2,
            )
        )
        return
    for a in records:
        step = f" {a.step_id}" if a.step_id else ""
        detail = f"  {a.detail}" if a.detail else ""
        typer.echo(f"{a.at}  {a.actor:<10} {a.action}{step}{detail}")


#: audit events whose detail is the point of the line, so the default view prints it
SHOWN_WITH_DETAIL = frozenset({"sandbox.denied", "integrity.violated", "gate.denied"})


@app.command()
def audit(
    file: ManifestOpt = Path("asac.yaml"),
    run_id: Annotated[str | None, typer.Option("--run-id")] = None,
    fmt: Annotated[str, typer.Option("--format")] = "text",
) -> None:
    """Show the audit log, as text or CSV."""
    import csv
    import io

    records = store_for_path(file).audit(run_id)
    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(["seq", "at", "run_id", "step_id", "actor", "action", "detail"])
        for a in records:
            writer.writerow(
                [a.seq, a.at, a.run_id or "", a.step_id or "", a.actor, a.action, a.detail]
            )
        typer.echo(buf.getvalue(), nl=False)
        return
    if fmt != "text":
        typer.echo(f"error: unknown format '{fmt}'", err=True)
        raise typer.Exit(EXIT_ERROR)
    for a in records:
        line = f"{a.seq:>4} {a.at}  {a.actor:<10} {a.action}  {a.run_id or '-'}"
        if a.action in SHOWN_WITH_DETAIL:  # a reviewer must see what was refused or tampered with
            line += f"  {a.detail.splitlines()[0] if a.detail else ''}"
        typer.echo(line)


@app.command()
def kill(
    run_id: Annotated[str, typer.Argument()],
    file: ManifestOpt = Path("asac.yaml"),
    by: Annotated[str | None, typer.Option("--by")] = None,
    reason: Annotated[str, typer.Option("--reason")] = "",
) -> None:
    """Stop a run for good. The engine checks this before every step; it cannot be resumed."""
    from asac import clock
    from asac.ports.state import NotFound

    store = store_for_path(file)
    who = by or os.environ.get("USER", "unknown")
    try:
        rec = store.get_run(run_id)
    except NotFound:
        typer.echo(f"error: run '{run_id}' not found", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    if rec.status in ("completed", "killed"):
        typer.echo(f"error: run '{run_id}' is already {rec.status}", err=True)
        raise typer.Exit(EXIT_ERROR)
    store.set_run_status(run_id, "killed")
    store.append_audit(run_id, who, "run.killed", clock.now_iso(), detail=reason)
    typer.echo(f"run {run_id} killed")


@app.command()
def learn(
    run_id: Annotated[str, typer.Argument()],
    file: ManifestOpt = Path("asac.yaml"),
) -> None:
    """Write a proposal from a run's failures and blocks. Never applied automatically."""
    from asac import clock
    from asac.engine.runtime import project_root
    from asac.ports.state import NotFound

    store = store_for_path(file)
    try:
        rec = store.get_run(run_id)
    except NotFound:
        typer.echo(f"error: run '{run_id}' not found", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    findings = [
        a
        for a in store.audit(run_id)
        if a.action in ("step.failed", "step.blocked", "step.escalated", "hook.failed")
    ]
    lines = [
        f"# Proposal from run {run_id}",
        "",
        f"Pipeline: {rec.pipeline}. Status: {rec.status}. Generated {clock.now_iso()}.",
        "",
        "> A proposal only. Review it and edit `asac.yaml`, instructions or policies by hand;",
        "> ASAC never applies it.",
        "",
        "## Observations",
        "",
    ]
    lines += [f"- `{a.action}` at `{a.step_id or '-'}`: {a.detail}" for a in findings] or [
        "- Nothing to learn: no failure, block or escalation was recorded."
    ]
    out_dir = project_root(file) / ".asac" / "proposals"
    out_dir.mkdir(parents=True, exist_ok=True)
    from asac.adapters.base import safe_name

    target = out_dir / f"{safe_name(run_id)}.md"
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    store.append_audit(run_id, "cli", "proposal.written", clock.now_iso(), detail=str(target.name))
    typer.echo(f"proposal written to {target}")


def _serve(application: object, host: str, port: int) -> None:
    import uvicorn

    uvicorn.run(application, host=host, port=port, log_level="info")  # type: ignore[arg-type]


@app.command(hidden=True)
def portal(
    data: Annotated[
        Path, typer.Option(help="Portal data folder (projects, sessions, admin).")
    ] = Path(".asac-portal"),
    host: Annotated[
        str, typer.Option(help="Bind address. Put a TLS proxy in front.")
    ] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Listen port.")] = 8080,
    harness: Annotated[str | None, typer.Option(help="Harness used to resume runs.")] = None,
    local: Annotated[
        bool,
        typer.Option(
            "--local",
            help="Developer mode: serve the project of --file on this machine, no sign-in.",
        ),
    ] = False,
    file: ManifestOpt = Path("asac.yaml"),
    project: Annotated[
        list[str] | None,
        typer.Option(
            "--project",
            help="Register a project at startup, as ID=PATH-TO-asac.yaml (repeatable, idempotent).",
        ),
    ] = None,
    enqueue: Annotated[
        bool,
        typer.Option(
            "--enqueue",
            help="Enqueue starts, resumes and approvals onto the JobQueue for an external worker.",
        ),
    ] = False,
) -> None:
    """Serve the governance portal. OIDC settings come from ASAC_OIDC_* variables."""
    from asac.portal.app import PortalSettings, create_app
    from asac.portal.oidc import OidcConfig

    env = os.environ
    if local:
        _portal_local(file, host, port, harness)
        return
    oidc = None
    if env.get("ASAC_OIDC_ISSUER"):
        try:
            oidc = OidcConfig(
                issuer=env["ASAC_OIDC_ISSUER"],
                client_id=env["ASAC_OIDC_CLIENT_ID"],
                client_secret=env.get("ASAC_OIDC_CLIENT_SECRET"),
                redirect_uri=env["ASAC_OIDC_REDIRECT_URI"],
                roles_claim=env.get("ASAC_OIDC_ROLES_CLAIM", "roles"),
            )
        except KeyError as exc:
            typer.echo(f"error: missing environment variable {exc.args[0]}", err=True)
            raise typer.Exit(1) from None
    elif env.get("ASAC_ENV") != "dev":
        typer.echo("error: set ASAC_OIDC_ISSUER (or ASAC_ENV=dev for local use)", err=True)
        raise typer.Exit(1)
    personas = None
    if oidc is None:  # ASAC_ENV=dev only: three local personas, no SSO
        from asac.portal.oidc import Identity

        personas = {
            "po": Identity("dev-po", "Dev PO", frozenset({"product_owner"})),
            "tech_lead": Identity("dev-tl", "Dev Tech Lead", frozenset({"tech_lead", "developer"})),
            "qa": Identity("dev-qa", "Dev QA", frozenset({"qa_engineer"})),
            "security": Identity("dev-sec", "Dev Security", frozenset({"security_officer"})),
            "auditor": Identity("dev-auditor", "Dev Auditor", frozenset({"auditor", "manager"})),
            "dev": Identity("dev-dev", "Dev Developer", frozenset({"developer"})),
            "admin": Identity("dev-admin", "Dev Admin", frozenset({"admin"})),
        }
    if project:
        _register_projects(data, project)
    enqueue_on = enqueue or env.get("ASAC_PORTAL_ENQUEUE", "").lower() in ("1", "true", "yes")
    settings = PortalSettings(
        data_dir=data,
        oidc=oidc,
        dev_personas=personas,
        harness=harness,
        secure_cookie=oidc is not None,
        enqueue_runs=enqueue_on,
    )
    _serve(create_app(settings), host, port)


LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def local_portal_dir(manifest: Path) -> Path:
    """Where the local portal keeps its own data: outside the repository, one folder per project."""
    import hashlib

    root = manifest.resolve().parent
    tag = hashlib.sha256(str(root).encode()).hexdigest()[:10]
    return Path.home() / ".asac" / "portal" / f"{root.name}-{tag}"


def _portal_local(manifest: Path, host: str, port: int, harness: str | None) -> None:
    """The developer's portal: this project, this machine, no sign-in."""
    from asac.adapters.projects_sqlite import SqliteProjectRegistry
    from asac.portal.app import PortalSettings, create_app
    from asac.portal.oidc import Identity
    from asac.ports.projects import Project

    if os.environ.get("ASAC_OIDC_ISSUER"):
        typer.echo("error: --local has no sign-in, so it cannot be combined with OIDC", err=True)
        raise typer.Exit(1)
    if host not in LOCAL_HOSTS:
        typer.echo(
            f"error: --local has no sign-in and must stay on 127.0.0.1 (got {host}); "
            "for a shared portal use OIDC",
            err=True,
        )
        raise typer.Exit(1)
    path = manifest.resolve()
    if not path.is_file():
        typer.echo(f"error: {path} does not exist", err=True)
        raise typer.Exit(1)
    data = local_portal_dir(path)
    data.mkdir(parents=True, exist_ok=True)
    registry = SqliteProjectRegistry(data / "portal-admin.db")
    pid = _project_id(path.parent.name)
    known = {p.id for p in registry.load(include_archived=True).projects}
    if pid not in known:
        registry.create(Project(pid, path.parent.name, path))
    personas = {
        "po": Identity("local-po", "Product owner", frozenset({"product_owner"})),
        "tech_lead": Identity("local-tl", "Tech lead", frozenset({"tech_lead", "developer"})),
        "qa": Identity("local-qa", "QA engineer", frozenset({"qa_engineer"})),
        "security": Identity("local-sec", "Security officer", frozenset({"security_officer"})),
        "dev": Identity("local-dev", "Developer", frozenset({"developer"})),
        "auditor": Identity("local-auditor", "Auditor", frozenset({"auditor", "manager"})),
        "admin": Identity("local-admin", "Admin", frozenset({"admin"})),
    }
    os.environ["ASAC_ENV"] = "dev"  # this process only: the dev personas need it
    typer.echo(
        f"ASAC portal (local mode): http://{host}:{port}/  project '{pid}' from {path}\n"
        "No sign-in: choose a role on the login page. Reachable from this machine only. "
        "For a shared portal, use OIDC instead.\n"
        f"Portal data: {data}"
    )
    _say_which_state(path)
    settings = PortalSettings(
        data_dir=data, dev_personas=personas, harness=harness, secure_cookie=False,
        shared_state=True,
    )  # fmt: skip
    _serve(create_app(settings), host, port)


def _register_projects(data: Path, specs: list[str]) -> None:
    """``--project ID=PATH``: make sure each project is in the portal database.

    Safe to repeat: a pod that restarts passes the same flags. An existing id is left as it is
    (its name, team and access may have been edited in the portal since).
    """
    from asac.adapters import open_projects
    from asac.ports.projects import PROJECT_ID, Project

    parsed: list[tuple[str, Path]] = []
    for spec in specs:
        pid, sep, raw = spec.partition("=")
        if not sep or not raw or not PROJECT_ID.match(pid):
            typer.echo(
                f"error: --project '{spec}' must be ID=PATH "
                "(id: lower case letters, digits, dashes)",
                err=True,
            )
            raise typer.Exit(1)
        path = Path(raw).resolve()
        if not path.is_file():
            typer.echo(f"error: --project {pid}: {path} does not exist", err=True)
            raise typer.Exit(1)
        parsed.append((pid, path))
    data.mkdir(parents=True, exist_ok=True)
    registry = open_projects(data)
    known = {p.id for p in registry.load(include_archived=True).projects}
    for pid, path in parsed:
        if pid not in known:
            registry.create(Project(pid, pid, path))
            typer.echo(f"registered project {pid} ({path})")
    close_r = getattr(registry, "close", None)
    if callable(close_r):
        close_r()


def _say_which_state(manifest: Path) -> None:
    """Name the state the portal reads and how many runs it holds.

    The CLI and the portal are two processes that must read the same state. When
    ASAC_STATE_DIR differs between their shells they silently read different ones, and the portal
    looks empty. Saying so at startup turns that into something the user can see.
    """
    from asac.adapters import state_dir
    from asac.engine.runtime import store_for

    where = state_dir(manifest.resolve().parent)
    try:
        store = store_for(manifest)
        runs = len(store.list_runs())
        close = getattr(store, "close", None)
        if callable(close):
            close()
    except Exception as exc:  # an unreadable state is worth saying, not worth crashing for
        typer.echo(f"State read: {where} (cannot be read: {exc})")
        return
    typer.echo(f"State read: {where} ({runs} run{'' if runs == 1 else 's'})")
    if runs == 0 and not os.environ.get("ASAC_STATE_DIR"):
        typer.echo(
            "No runs here. If your CLI runs wrote their state somewhere else (ASAC_STATE_DIR was "
            "set in that shell), export the same ASAC_STATE_DIR here and restart: another state "
            "may exist."
        )


def _project_id(name: str) -> str:
    """A folder name as a portal project id (lower case, digits, dashes, starting with a letter)."""
    import re

    pid = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")[:40] or "project"
    return pid if pid[0].isalpha() else f"p-{pid}"[:41]


project_app = typer.Typer(help="Manage the projects of a portal database.", no_args_is_help=True)
app.add_typer(project_app, name="project", hidden=True)
DataOpt = Annotated[Path, typer.Option(help="Portal data folder (same as `asac portal --data`).")]


def _registry(data: Path) -> Any:
    from asac.adapters.projects_sqlite import SqliteProjectRegistry

    data.mkdir(parents=True, exist_ok=True)
    return SqliteProjectRegistry(data / "portal-admin.db")


@project_app.command("add")
def project_add(
    project_id: Annotated[str, typer.Argument(help="Lower case letters, digits, dashes.")],
    manifest: Annotated[Path, typer.Argument(help="Path of the project's asac.yaml.")],
    name: Annotated[str | None, typer.Option(help="Display name (default: the id).")] = None,
    team: Annotated[str | None, typer.Option()] = None,
    repo: Annotated[str | None, typer.Option(help="Repository URL.")] = None,
    access: Annotated[
        list[str] | None, typer.Option(help="Group that can see it (repeatable).")
    ] = None,
    data: DataOpt = Path(".asac-portal"),
) -> None:
    """Create a project without the web interface (for the first one, or scripts)."""
    from asac.ports.projects import PROJECT_ID, Project, ProjectError

    path = manifest.resolve()
    if not PROJECT_ID.match(project_id):
        typer.echo("error: the id must be lower case letters, digits and dashes", err=True)
        raise typer.Exit(1)
    if not path.is_file():
        typer.echo(f"error: {path} does not exist", err=True)
        raise typer.Exit(1)
    try:
        _registry(data).create(
            Project(project_id, name or project_id, path, team, repo, frozenset(access or []))
        )
    except ProjectError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"project {project_id} created")


@project_app.command("list")
def project_list(
    data: DataOpt = Path(".asac-portal"),
    archived: Annotated[bool, typer.Option(help="Include archived projects.")] = False,
) -> None:
    """List the projects."""
    for p in _registry(data).load(include_archived=archived).projects:
        typer.echo(f"{p.id}\t{p.name}\t{p.manifest}\t{'archived' if p.archived else 'active'}")


@project_app.command("archive")
def project_archive(
    project_id: Annotated[str, typer.Argument()],
    restore: Annotated[bool, typer.Option(help="Restore instead of archive.")] = False,
    data: DataOpt = Path(".asac-portal"),
) -> None:
    """Archive a project (or restore it with --restore)."""
    from asac.ports.projects import ProjectError

    try:
        _registry(data).set_archived(project_id, not restore)
    except ProjectError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"project {project_id} {'restored' if restore else 'archived'}")


@app.command(hidden=True)
def daemon(
    file: ManifestOpt = Path("asac.yaml"),
    host: Annotated[str, typer.Option(help="Bind address.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Listen port.")] = 8090,
    harness: Annotated[str | None, typer.Option(help="Harness for started runs.")] = None,
    enqueue: Annotated[
        bool,
        typer.Option(
            "--enqueue", help="Enqueue triggered runs into the job queue for `asac worker`."
        ),
    ] = False,
) -> None:
    """Serve the webhook receiver (POST /webhooks/jira, HMAC via ASAC_WEBHOOK_SECRET)."""
    from asac.daemon.app import create_app

    if not os.environ.get("ASAC_WEBHOOK_SECRET"):
        typer.echo("error: ASAC_WEBHOOK_SECRET is not set", err=True)
        raise typer.Exit(1)
    q = _jobs_for(file) if enqueue else None
    proj_id = os.environ.get("ASAC_PROJECT") or None
    try:
        _serve(create_app(file, harness, queue=q, project_id=proj_id), host, port)
    finally:
        if q is not None:
            q.close()


@app.command()
def clean(
    run_id: Annotated[str, typer.Argument(help="Run whose worktree to remove.")],
    file: ManifestOpt = Path("asac.yaml"),
    force: Annotated[
        bool, typer.Option("--force", help="Remove it even if the run is not finished.")
    ] = False,
) -> None:
    """Remove a run's worktree. Its branch is kept: that is the work to review and merge."""
    from asac import clock
    from asac.engine.runtime import project_root, recorded_workspace
    from asac.engine.workspace import WorkspaceError, remove_workspace
    from asac.ports.state import NotFound, StateError

    store = store_for_path(file)
    try:
        rec = store.get_run(run_id)
    except NotFound:
        typer.echo(f"error: run '{run_id}' not found", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    try:
        path = recorded_workspace(store, run_id)
    except StateError:
        path = None  # recorded, but already removed: nothing left to clean
    if path is None or not path.exists():
        typer.echo(f"run {run_id}: no worktree to clean")
        return
    if rec.status not in ("completed", "failed", "killed") and not force:
        typer.echo(
            f"error: run {run_id} is still {rec.status}; its worktree is needed to resume "
            "(use --force to remove it anyway)",
            err=True,
        )
        raise typer.Exit(EXIT_ERROR)
    branch = f"asac/{run_id}"
    try:
        remove_workspace(project_root(file), path, branch)
    except WorkspaceError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    store.append_audit(run_id, os.environ.get("USER", "cli"), "workspace.removed",
                       clock.now_iso(), detail=str(path))  # fmt: skip
    typer.echo(f"run {run_id}: worktree removed; branch {branch} kept")


@app.command()
def doctor(file: ManifestOpt = Path("asac.yaml")) -> None:
    """Check what a run needs (git, opa, node, srt, claude) and say how to fix what is missing."""
    from asac import doctor as checks

    results = checks.run_checks(file.resolve().parent)
    failed = False
    for c in results:
        mark = "ok  " if c.ok else ("FAIL" if c.required else "warn")
        typer.echo(f"{mark}  {c.name:<15} {c.detail}")
        failed = failed or (not c.ok and c.required)
    if failed:
        raise typer.Exit(EXIT_ERROR)


@app.command(hidden=True)
def verify(
    target: Annotated[str, typer.Argument(help="Branch or commit sha to verify.")],
    repo: Annotated[Path, typer.Option("--repo", help="Git repository path.")] = Path("."),
    base: Annotated[
        str, typer.Option("--base", "--protected", help="Protected branch holding the rules.")
    ] = "main",
    pipeline: PipelineOpt = None,
    run_id: Annotated[str | None, typer.Option("--run-id", help="Expected run id.")] = None,
    bundle: Annotated[
        Path | None, typer.Option("--bundle", help="Signed governance bundle JSON.")
    ] = None,
    pubkey: Annotated[
        Path | None, typer.Option("--pubkey", help="Ed25519 public key PEM for --bundle.")
    ] = None,
    project_id: Annotated[
        str, typer.Option("--project-id", help="Project id for signed attestation.")
    ] = "default",
    tenant_id: Annotated[
        str, typer.Option("--tenant-id", help="Tenant id for signed attestation.")
    ] = "default",
    trace_run: Annotated[
        str | None,
        typer.Option("--trace-run", help="Verify trace ref refs/asac/trace/<run> and anchor head."),
    ] = None,
    sign_key: Annotated[
        Path | None,
        typer.Option("--sign-key", help="Ed25519 private key PEM to sign a DSSE attestation."),
    ] = None,
    key_id: Annotated[str, typer.Option("--key-id", help="Key id for --sign-key.")] = "org-default",
    attestation_out: Annotated[
        Path | None,
        typer.Option("--attestation-out", help="Write signed DSSE attestation JSON here."),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Emit machine-readable report.")] = False,
) -> None:
    """Replay step checks on TARGET using rules from the protected branch (exit 0/3/1)."""
    from asac.attest import (
        AttestationError,
        TraceError,
        build_statement_from_report,
        compare_trace_to_verdict,
        read_trace_ref,
        sign_attestation,
        verify_trace_chain,
    )
    from asac.engine.verify import VerifyError, verify_ref

    repo_path = repo.resolve()
    try:
        report = verify_ref(
            repo_path,
            target,
            protected_ref=base,
            pipeline_name=pipeline,
            run_id=run_id,
            bundle_path=bundle,
            pubkey_path=pubkey,
        )
    except VerifyError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from None

    trace_head: str | None = None
    trace_errors: list[str] = []
    if trace_run is not None:
        try:
            trace = read_trace_ref(repo_path, trace_run)
        except TraceError as exc:
            trace_errors.append(f"verify.trace_invalid: {exc}")
        else:
            tv = verify_trace_chain(trace)
            trace_head = tv.trace_head
            trace_errors.extend(tv.errors)
            trace_errors.extend(compare_trace_to_verdict(trace, report))

    if sign_key is not None:
        try:
            stmt = build_statement_from_report(
                report,
                project_id=project_id,
                tenant_id=tenant_id,
                trace_head=trace_head,
            )
            signed = sign_attestation(stmt, sign_key.read_bytes(), key_id=key_id)
        except (OSError, AttestationError) as exc:
            typer.echo(f"error: attestation signing failed: {exc}", err=True)
            raise typer.Exit(EXIT_ERROR) from None
        if attestation_out is not None:
            attestation_out.parent.mkdir(parents=True, exist_ok=True)
            attestation_out.write_text(signed.model_dump_json(indent=2) + "\n", encoding="utf-8")

    payload = report.to_dict()
    if trace_head is not None or trace_errors:
        payload["trace_head"] = trace_head
        payload["trace_errors"] = trace_errors
    if as_json:
        typer.echo(json.dumps(payload, indent=2))
    else:
        status_word = "VERIFIED" if (report.verified and not trace_errors) else "FAILED"
        typer.echo(
            f"{status_word} {report.target_sha[:8]} (rules {report.rules_sha[:8]}"
            + (f", bundle {report.bundle_sha256[:12]}" if report.bundle_sha256 else "")
            + ")"
        )
        for fail in [*report.failures, *trace_errors]:
            typer.echo(f"  fail  {fail}", err=True)
        for s in report.steps:
            mark = "ok  " if s.passed else "FAIL"
            sha = s.commit_sha[:8] if s.commit_sha else "missing"
            typer.echo(f"  {mark}  {s.step_id:<16} {sha}")
            for f in s.failures:
                typer.echo(f"        {f}", err=True)
    final_code = EXIT_BLOCKED if trace_errors else report.exit_code
    raise typer.Exit(final_code)


attest_app = typer.Typer(
    help="Verify signed in-toto/DSSE attestations and hash-chained traces.", no_args_is_help=True
)
app.add_typer(attest_app, name="attest", hidden=True)


@attest_app.command("verify")
def attest_verify(
    attestation: Annotated[Path, typer.Argument(help="Signed DSSE attestation JSON file.")],
    pubkey: Annotated[Path, typer.Option("--pubkey", help="Organisation Ed25519 public key PEM.")],
    sha: Annotated[str | None, typer.Option("--sha", help="Expected commit sha.")] = None,
    bundle_sha: Annotated[
        str | None, typer.Option("--bundle-sha", help="Expected bundle sha256.")
    ] = None,
    trace_head: Annotated[
        str | None, typer.Option("--trace-head", help="Expected anchored trace head.")
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Emit verified statement JSON.")] = False,
) -> None:
    """Verify a signed ASAC attestation against an organisation public key (exit 0/3/1)."""
    from asac.attest import AttestationError, SignedAttestation, verify_attestation

    try:
        env = SignedAttestation.model_validate_json(attestation.read_text(encoding="utf-8"))
        pub = pubkey.read_bytes()
    except Exception as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    try:
        stmt = verify_attestation(
            env,
            pub,
            expected_sha=sha,
            expected_bundle_sha=bundle_sha,
            expected_trace_head=trace_head,
        )
    except AttestationError as exc:
        typer.echo(f"INVALID: {exc}", err=True)
        raise typer.Exit(EXIT_BLOCKED) from None
    if as_json:
        typer.echo(stmt.model_dump_json(indent=2, by_alias=True))
    else:
        p = stmt.predicate
        typer.echo(f"VALID {p.project_id} {p.commit_sha[:8]} (rules {p.rules_sha[:8]})")
    raise typer.Exit(EXIT_OK)


eval_app = typer.Typer(
    help="Run configuration evaluation suites (evals/*.json).", no_args_is_help=True
)
app.add_typer(eval_app, name="eval", hidden=True)


@eval_app.command("run")
def eval_run(
    file: ManifestOpt = Path("asac.yaml"),
    eval_dir: Annotated[Path | None, typer.Option("--dir", help="Eval cases folder.")] = None,
    harness: Annotated[str, typer.Option("--harness", help="Harness for eval runs.")] = "fake",
    baseline: Annotated[
        Path | None, typer.Option("--baseline", help="Previous eval report JSON for delta.")
    ] = None,
    out: Annotated[Path | None, typer.Option("--out", help="Write JSON report to path.")] = None,
    min_pass_rate: Annotated[
        float, typer.Option("--min-pass-rate", help="Minimum pass rate required (0.0-1.0).")
    ] = 1.0,
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON report.")] = False,
) -> None:
    """Execute evals/*.json in disposable worktrees and compute eval_pass_rate."""
    from asac.engine.evals import EvalError, run_evals
    from asac.governance.evidence import EvalPassRatePayload

    base_payload: EvalPassRatePayload | None = None
    if baseline is not None:
        try:
            raw = json.loads(baseline.read_text(encoding="utf-8"))
            base_payload = EvalPassRatePayload.model_validate(raw.get("summary", raw))
        except Exception as exc:
            typer.echo(f"error: cannot read baseline '{baseline}': {exc}", err=True)
            raise typer.Exit(EXIT_ERROR) from None
    try:
        report = run_evals(
            file.resolve().parent,
            eval_dir,
            harness=harness,
            baseline=base_payload,
        )
    except EvalError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
    if as_json:
        typer.echo(json.dumps(report.to_dict(), indent=2))
    else:
        p = report.payload
        delta_s = f" (delta {p.delta:+.2%})" if p.delta is not None else ""
        typer.echo(
            f"evals: {p.passed}/{p.total} passed ({p.pass_rate:.0%}){delta_s} "
            f"cost=${p.cost_usd:.4f} duration={p.duration_seconds:.2f}s"
        )
        for c in report.cases:
            mark = "ok  " if c.passed else "FAIL"
            typer.echo(f"  {mark}  {c.case_id:<20} exit={c.exit_code}")
            for r in c.reasons:
                typer.echo(f"        {r}", err=True)
    raise typer.Exit(EXIT_OK if report.payload.pass_rate >= min_pass_rate else EXIT_BLOCKED)


registry_app = typer.Typer(
    help="Search, publish, and install signed skills, hooks, providers, and templates.",
    no_args_is_help=True,
)
app.add_typer(registry_app, name="registry", hidden=True)


@registry_app.command("search")
def registry_search(
    query: Annotated[str, typer.Argument(help="Search query (empty lists all).")] = "",
    root: Annotated[Path, typer.Option("--registry", help="Local registry root directory.")] = Path(
        ".asac-registry"
    ),
    kind: Annotated[
        str | None, typer.Option("--kind", help="Filter by kind: skill|hook|provider|template.")
    ] = None,
) -> None:
    """List artifacts matching QUERY in the enterprise registry."""
    from asac.adapters.registry_fs import ArtifactKind, FilesystemRegistry

    reg = FilesystemRegistry(root)
    k: ArtifactKind | None = None
    if kind is not None:
        if kind not in ("skill", "hook", "provider", "template"):
            typer.echo(f"error: unknown kind '{kind}'", err=True)
            raise typer.Exit(EXIT_ERROR)
        k = kind  # type: ignore[assignment]
    for ref in reg.search(query, kind=k):
        typer.echo(ref)


@registry_app.command("publish")
def registry_publish(
    source_dir: Annotated[Path, typer.Argument(help="Directory containing the artifact files.")],
    ref: Annotated[str, typer.Argument(help="Target ref, e.g. platform/sec-review@1.0.0.")],
    root: Annotated[Path, typer.Option("--registry", help="Local registry root directory.")] = Path(
        ".asac-registry"
    ),
    kind: Annotated[
        str, typer.Option("--kind", help="Artifact kind: skill|hook|provider|template.")
    ] = "skill",
    description: Annotated[str, typer.Option("--description", help="Short description.")] = "",
    sign_key: Annotated[
        Path | None, typer.Option("--sign-key", help="Ed25519 private key PEM to sign entry.")
    ] = None,
    key_id: Annotated[str, typer.Option("--key-id", help="Signing key id.")] = "org-registry",
) -> None:
    """Publish a content-addressed (and optionally Ed25519-signed) artifact to the registry."""
    from asac.adapters.registry_fs import ArtifactKind, FilesystemRegistry, RegistryError

    if kind not in ("skill", "hook", "provider", "template"):
        typer.echo(f"error: unknown kind '{kind}'", err=True)
        raise typer.Exit(EXIT_ERROR)
    k: ArtifactKind = kind  # type: ignore[assignment]
    reg = FilesystemRegistry(root)
    try:
        res = reg.publish(
            str(source_dir),
            ref,
            kind=k,
            description=description,
            sign_key_pem=sign_key.read_bytes() if sign_key is not None else None,
            key_id=key_id,
        )
    except (OSError, RegistryError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    typer.echo(f"published {res.ref} {res.digest}")


@registry_app.command("install")
def registry_install(
    ref: Annotated[str, typer.Argument(help="Artifact ref (optionally with #sha256:...).")],
    dest: Annotated[Path, typer.Option("--dest", help="Destination directory.")],
    root: Annotated[Path, typer.Option("--registry", help="Local registry root directory.")] = Path(
        ".asac-registry"
    ),
    digest: Annotated[str | None, typer.Option("--digest", help="Expected sha256 digest.")] = None,
    pubkey: Annotated[
        Path | None, typer.Option("--pubkey", help="Ed25519 public key PEM to require signature.")
    ] = None,
) -> None:
    """Verify digest/signature and install an artifact into DEST."""
    from asac.adapters.registry_fs import FilesystemRegistry, RegistryError

    reg = FilesystemRegistry(root)
    try:
        res = reg.install(
            ref,
            dest,
            expected_digest=digest,
            public_key_pem=pubkey.read_bytes() if pubkey is not None else None,
            require_signature=pubkey is not None,
        )
    except (OSError, RegistryError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_BLOCKED) from None
    typer.echo(f"installed {res.ref} ({res.digest}) -> {res.path}")


models_app = typer.Typer(
    help="Inspect and test multi-model routing & gateways (L4).",
    no_args_is_help=True,
)
app.add_typer(models_app, name="models")


def _load_routing_rules(file: Path, vars_file: Path | None) -> list[Any]:
    from asac.engine.routing import parse_routing_table
    from asac.loader.load import load_vars

    vp = _vars_path(file, vars_file)
    if not vp.exists():
        return []
    vf = load_vars(vp)
    return parse_routing_table(vf.values)


@models_app.command("list")
def models_list(
    file: ManifestOpt = Path("asac.yaml"),
    vars_file: Annotated[Path | None, typer.Option("--vars")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List L4 multi-model routing rules configured in asac.vars.yaml."""
    rules = _load_routing_rules(file, vars_file)
    if as_json:
        payload = [
            {
                "step": r.step,
                "capability": r.capability,
                "agent": r.agent,
                "sensitivity": r.sensitivity,
                "target": {
                    "provider": r.target.provider,
                    "model": r.target.model,
                    "region": r.target.region,
                    "gateway_kind": r.target.gateway_kind,
                    "base_url": r.target.base_url,
                },
                "fallbacks": [
                    {
                        "provider": fb.provider,
                        "model": fb.model,
                        "region": fb.region,
                        "gateway_kind": fb.gateway_kind,
                        "base_url": fb.base_url,
                    }
                    for fb in r.fallbacks
                ],
            }
            for r in rules
        ]
        typer.echo(json.dumps(payload, indent=2))
        return
    if not rules:
        typer.echo("No routing rules configured in asac.vars.yaml.")
        return
    for r in rules:
        scope = (
            f"step={r.step or '*'} cap={r.capability or '*'} "
            f"agent={r.agent or '*'} sens={r.sensitivity or '*'}"
        )
        fbs = ", ".join(f"{fb.provider}/{fb.model}({fb.region})" for fb in r.fallbacks)
        suffix = f"  fallback=[{fbs}]" if fbs else ""
        typer.echo(
            f"{scope} -> {r.target.provider}/{r.target.model} "
            f"[{r.target.gateway_kind} region={r.target.region}]{suffix}"
        )


@models_app.command("test")
def models_test(
    file: ManifestOpt = Path("asac.yaml"),
    vars_file: Annotated[Path | None, typer.Option("--vars")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Probe every configured model gateway endpoint and check reachability."""
    from asac.engine.routing import HttpModelGateway
    from asac.ports.gateway import ModelTarget

    rules = _load_routing_rules(file, vars_file)
    targets: list[ModelTarget] = []
    seen: set[tuple[str, str, str]] = set()
    for r in rules:
        for t in (r.target, *r.fallbacks):
            key = (t.provider, t.model, t.base_url)
            if key not in seen:
                seen.add(key)
                targets.append(t)

    if not targets:
        typer.echo("[]" if as_json else "No routing targets to probe.")
        return

    gw = HttpModelGateway()
    results = [gw.probe(t) for t in targets]
    if as_json:
        typer.echo(json.dumps([res.__dict__ for res in results], indent=2))
    else:
        for res in results:
            status = "OK" if res.ok else "FAIL"
            typer.echo(
                f"{status:4s} {res.provider}/{res.model} "
                f"(region={res.region}, {res.latency_ms}ms) {res.detail}"
            )
    if any(not res.ok for res in results):
        raise typer.Exit(EXIT_ERROR)


@app.command()
def proxy(
    host: Annotated[str, typer.Option(help="Bind host.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Listen port.")] = 8095,
    upstream: Annotated[
        str, typer.Option(help="Upstream LLM API base URL.")
    ] = "https://api.anthropic.com",
) -> None:
    """Run the optional governed ``asac-llm-proxy`` sidecar (short-lived tokens, DLP, P8 spend)."""
    from asac.proxy.app import create_proxy_app

    api_key = os.environ.get("ASAC_UPSTREAM_API_KEY", "").strip()
    if not api_key:
        typer.echo("error: ASAC_UPSTREAM_API_KEY is not set", err=True)
        raise typer.Exit(EXIT_ERROR)
    typer.echo(f"ASAC governed LLM proxy: http://{host}:{port}/ -> {upstream}")
    _serve(create_proxy_app(upstream, api_key), host, port)
