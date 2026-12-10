"""Event envelope and trigger matching.

Jira ``issue_created``, GitHub ``issues``/``opened`` and GitLab issue ``open`` events are
mapped to one provider-neutral ``Event``. GitHub and GitLab issue openings are both named
``issue_opened``; the trigger filter reads ``labels`` (and ``issuetype`` for Jira).
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from typing import Any, cast

from asac.engine.request import REQUEST_SOURCES, RequestSource, RunRequestData
from asac.model import Manifest
from asac.model.manifest import Trigger


@dataclass(frozen=True)
class Event:
    """Provider-neutral envelope. Any event bus can post this shape."""

    provider: str
    event: str
    key: str  # stable id of the thing that happened, e.g. the Jira issue key
    attributes: dict[str, Any]
    title: str = ""
    body: str = ""
    author: str = ""
    url: str | None = None


def _adf_to_text(node: Any) -> str:
    """Extract readable plain text from a Jira Cloud Atlassian Document Format (ADF) node."""
    if isinstance(node, str):
        return node
    if not isinstance(node, dict):
        return ""
    if node.get("type") == "text":
        return str(node.get("text", ""))
    if node.get("type") == "hardBreak":
        return "\n"
    children = [_adf_to_text(c) for c in node.get("content") or []]
    joined = "".join(children)
    if node.get("type") in ("paragraph", "heading", "listItem", "blockquote", "codeBlock"):
        return joined + "\n"
    return joined


def _jira_description(raw: Any) -> str:
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, dict):
        return _adf_to_text(raw).strip()
    return ""


def parse_jira(payload: dict[str, Any]) -> Event | None:
    """Map a Jira webhook body to an Event. Returns None when it is not an issue event."""
    event = str(payload.get("webhookEvent", ""))
    issue = payload.get("issue")
    if not isinstance(issue, dict) or not event.startswith("jira:issue_"):
        return None
    fields = issue.get("fields") or {}
    issuetype = (fields.get("issuetype") or {}).get("name", "")
    labels = [str(x) for x in fields.get("labels") or []]
    reporter = fields.get("reporter") or fields.get("creator") or {}
    author = (
        str(reporter.get("displayName") or reporter.get("emailAddress") or "")
        if isinstance(reporter, dict)
        else ""
    )
    key = str(issue.get("key", ""))
    url = str(issue.get("self", "")) if issue.get("self") else None
    return Event(
        provider="jira",
        event=event.removeprefix("jira:"),
        key=key,
        attributes={"issuetype": issuetype, "labels": labels},
        title=str(fields.get("summary", "") or "").strip(),
        body=_jira_description(fields.get("description")),
        author=author,
        url=url,
    )


def parse_github(event_header: str | None, payload: dict[str, Any]) -> Event | None:
    """``X-GitHub-Event: issues`` with ``action: opened`` (or ``labeled``). Pull requests are
    not issues here."""
    issue = payload.get("issue")
    if event_header != "issues" or not isinstance(issue, dict):
        return None
    action = str(payload.get("action", ""))
    if action not in ("opened", "labeled"):
        return None
    labels = [str(x.get("name", "")) for x in issue.get("labels") or [] if isinstance(x, dict)]
    user = issue.get("user") or {}
    author = str(user.get("login", "")) if isinstance(user, dict) else ""
    url = str(issue.get("html_url", "")) if issue.get("html_url") else None
    return Event(
        provider="github",
        event="issue_opened" if action == "opened" else "issue_labeled",
        key=str(issue.get("number", "")),
        attributes={"labels": labels, "issuetype": "issue"},
        title=str(issue.get("title", "") or "").strip(),
        body=str(issue.get("body", "") or "").strip(),
        author=author,
        url=url,
    )


def parse_gitlab(payload: dict[str, Any]) -> Event | None:
    """``object_kind: issue`` with ``object_attributes.action`` ``open`` or ``update``."""
    attrs = payload.get("object_attributes")
    if payload.get("object_kind") != "issue" or not isinstance(attrs, dict):
        return None
    action = str(attrs.get("action", ""))
    if action not in ("open", "update"):
        return None
    labels = [str(x.get("title", "")) for x in payload.get("labels") or [] if isinstance(x, dict)]
    user = payload.get("user") or {}
    author = str(user.get("username") or user.get("name") or "") if isinstance(user, dict) else ""
    url = str(attrs.get("url", "")) if attrs.get("url") else None
    return Event(
        provider="gitlab",
        event="issue_opened" if action == "open" else "issue_updated",
        key=str(attrs.get("iid", "")),
        attributes={"labels": labels, "issuetype": str(attrs.get("issue_type", "issue"))},
        title=str(attrs.get("title", "") or "").strip(),
        body=str(attrs.get("description", "") or "").strip(),
        author=author,
        url=url,
    )


def run_id_for_event(pipeline: str, ev: Event) -> str:
    """Stable, collision-free run id: includes provider so GitHub #12 and GitLab #12 never clash."""
    return f"run_{pipeline}_{ev.provider}_{ev.key}"


def event_to_request(ev: Event) -> RunRequestData | None:
    """Convert a trigger event into a structured run request when it carries ticket content."""
    if ev.provider not in REQUEST_SOURCES:
        return None
    title = ev.title.strip() or f"{ev.provider} {ev.key}"
    return RunRequestData(
        source=cast(RequestSource, ev.provider),
        key=ev.key,
        title=title,
        body=ev.body,
        author=ev.author,
        url=ev.url,
    )


def safe_key(key: str) -> bool:
    """Keys end up in run ids: letters, digits and dashes only."""
    return 0 < len(key) <= 40 and all(c.isalnum() or c == "-" for c in key)


def matches(trigger: Trigger, ev: Event) -> bool:
    if trigger.type != "event":
        return False
    if trigger.provider and trigger.provider != ev.provider:
        return False
    if trigger.event and trigger.event != ev.event:
        return False
    for key, want in trigger.filter.items():
        have = ev.attributes.get(key)
        if isinstance(want, list):
            # every wanted value must be present (labels: [asac-enabled])
            have_list = have if isinstance(have, list) else [have]
            if not all(w in have_list for w in want):
                return False
        elif have != want:
            return False
    return True


def pipelines_for(manifest: Manifest, ev: Event) -> list[str]:
    return [name for name, p in manifest.pipelines.items() if p.trigger and matches(p.trigger, ev)]


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    """Constant-time check of an ``X-Hub-Signature``-style header."""
    return bool(header) and hmac.compare_digest(sign(secret, body), header or "")
