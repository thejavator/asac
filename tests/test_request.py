"""Structured run requests: typed sources, immutable digest, worktree injection and briefs."""

from __future__ import annotations

from pathlib import Path

import pytest

from asac.adapters.base import AdapterContext
from asac.adapters.claude_code import ClaudeCodeHarness
from asac.daemon.triggers import (
    event_to_request,
    parse_github,
    parse_gitlab,
    parse_jira,
    run_id_for_event,
)
from asac.engine.apply import create_run, execute
from asac.engine.request import (
    REQUEST_FILE,
    REQUEST_SOURCES,
    RequestError,
    RunRequestData,
    from_text,
    load_request_arg,
)
from asac.engine.run_state import RunState
from asac.engine.runtime import make_context, store_for
from asac.loader.load import load_manifest
from tests.conftest import init_git


def test_request_sources_include_external_web_cli_and_internal() -> None:
    """C9/C8f: a request's source is typed and never assumes external-only trackers."""
    assert {"jira", "github", "gitlab", "web", "cli", "internal"} <= REQUEST_SOURCES


def test_request_digest_is_deterministic_and_roundtrips() -> None:
    r1 = RunRequestData(
        source="jira",
        key="PAY-42",
        title="Add SEPA refunds",
        body="Support partial refunds via SEPA.",
        author="alice",
        url="https://jira.example/browse/PAY-42",
    )
    r2 = RunRequestData.from_dict(r1.to_dict())
    assert r1 == r2
    assert r1.sha256 == r2.sha256 and len(r1.sha256) == 64
    r3 = RunRequestData(source="jira", key="PAY-42", title="Add SEPA refunds", body="Changed.")
    assert r3.sha256 != r1.sha256


def test_request_validation_rejects_bad_source_or_empty() -> None:
    with pytest.raises(RequestError):
        RunRequestData.from_dict({"source": "unknown", "title": "x"})
    with pytest.raises(RequestError):
        RunRequestData.from_dict({"source": "internal", "title": "  ", "body": ""})
    with pytest.raises(RequestError):
        from_text("   ", source="cli")


def test_load_request_arg_handles_inline_and_file(tmp_path: Path) -> None:
    inline = load_request_arg("Add health endpoint\nMust return 200 OK.", author="bob")
    assert inline.source == "cli" and inline.title == "Add health endpoint"
    assert "200 OK" in inline.body and inline.author == "bob"

    md = tmp_path / "ask.md"
    md.write_text("# Export CSV\nInclude UTF-8 BOM.\n", encoding="utf-8")
    from_file = load_request_arg(f"@{md}", author="bob")
    assert from_file.title == "Export CSV" and "UTF-8 BOM" in from_file.body

    with pytest.raises(RequestError, match="not found"):
        load_request_arg(f"@{tmp_path / 'missing.md'}")


def test_parsers_extract_title_body_author_and_avoid_provider_collisions() -> None:
    jira = parse_jira(
        {
            "webhookEvent": "jira:issue_created",
            "issue": {
                "key": "PAY-7",
                "self": "https://jira.example/rest/api/3/issue/PAY-7",
                "fields": {
                    "summary": "Refund split",
                    "description": {
                        "type": "doc",
                        "content": [
                            {
                                "type": "paragraph",
                                "content": [{"type": "text", "text": "Split refund logic."}],
                            },
                            {
                                "type": "paragraph",
                                "content": [{"type": "text", "text": "Keep audit intact."}],
                            },
                        ],
                    },
                    "issuetype": {"name": "Story"},
                    "labels": ["asac-enabled"],
                    "reporter": {"displayName": "Alice PO"},
                },
            },
        }
    )
    assert jira is not None
    req_j = event_to_request(jira)
    assert req_j is not None
    assert req_j.source == "jira" and req_j.key == "PAY-7"
    assert req_j.title == "Refund split"
    assert "Split refund logic." in req_j.body and "Keep audit intact." in req_j.body
    assert req_j.author == "Alice PO"

    gh = parse_github(
        "issues",
        {
            "action": "opened",
            "issue": {
                "number": 12,
                "title": "Fix timeout",
                "body": "Retries exceed 30s.",
                "html_url": "https://github.com/o/r/issues/12",
                "user": {"login": "octocat"},
                "labels": [{"name": "asac-enabled"}],
            },
        },
    )
    gl = parse_gitlab(
        {
            "object_kind": "issue",
            "user": {"username": "tanuki"},
            "object_attributes": {
                "iid": 12,
                "action": "open",
                "title": "Fix timeout",
                "description": "Same number, different forge.",
                "url": "https://gitlab.com/g/p/-/issues/12",
                "issue_type": "issue",
            },
            "labels": [{"title": "asac-enabled"}],
        }
    )
    assert gh is not None and gl is not None
    assert run_id_for_event("feature", gh) != run_id_for_event("feature", gl)
    assert run_id_for_event("feature", gh) == "run_feature_github_12"
    assert run_id_for_event("feature", gl) == "run_feature_gitlab_12"
    req_gh = event_to_request(gh)
    req_gl = event_to_request(gl)
    assert (
        req_gh is not None and req_gh.body == "Retries exceed 30s." and req_gh.author == "octocat"
    )
    assert req_gl is not None and req_gl.body == "Same number, different forge."


def test_create_run_writes_request_into_worktree_audit_and_brief(
    sandbox_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-01-01T10:00:00Z")
    monkeypatch.setenv("ASAC_ISOLATE", "1")
    init_git(sandbox_project)
    manifest = load_manifest(sandbox_project / "asac.yaml")
    store = store_for(sandbox_project / "asac.yaml")
    ctx = make_context(manifest, "feature", store, sandbox_project, "fake")

    req = RunRequestData(
        source="internal",
        key="REQ-1",
        title="Add idempotency key",
        body="All POST /payments calls must accept Idempotency-Key.",
        author="po@acme",
    )
    create_run(ctx, "req-run-1", request=req)
    # Re-calling create_run is idempotent and does not record a second request.
    create_run(ctx, "req-run-1", request=req)

    state = RunState(store.audit("req-run-1"))
    assert state.request is not None
    assert state.request.source == "internal"
    assert state.request.key == "REQ-1"
    assert state.request.sha256 == req.sha256
    assert state.request.title == "Add idempotency key"
    assert [a for a in store.audit("req-run-1") if a.action == "request.recorded"].__len__() == 1

    work = state.workspace
    assert work is not None and (work / REQUEST_FILE).is_file()
    md = (work / REQUEST_FILE).read_text(encoding="utf-8")
    assert "Add idempotency key" in md and "Idempotency-Key" in md and req.sha256 in md

    # ClaudeCodeHarness includes REQUEST.md in the generated step brief.
    assert ctx.state_dir is not None
    step = manifest.pipelines["feature"].steps["requirements"]
    skill = manifest.agents[step.agent].skill
    h = ClaudeCodeHarness(AdapterContext(sandbox_project, manifest, ctx.state_dir, work=work))
    h.mount(skill)
    res = h.run(
        {
            "step": "requirements",
            "capability": step.capability,
            "agent": step.agent,
            "skill": skill,
            "produces": list(step.producesEvidence),
        },
        {"run_id": "req-run-1"},
    )
    brief = Path(str(res["brief"])).read_text(encoding="utf-8")
    assert "## Request" in brief and "Idempotency-Key" in brief

    # Executing proceeds cleanly with the recorded request intact.
    out = execute(ctx, "req-run-1")
    assert int(out.code) == 2
