"""Structured run request: the immutable input that tells the pipeline what to build.

A request can come from an external tracker (``jira``, ``github``, ``gitlab``), from a person in
the portal (``web``) or on the command line (``cli``), or from an in-app ticket (``internal``).
Keeping ``source`` typed from the start ensures the engine never assumes requests are external.

Once recorded on a run (``request.recorded`` in the audit), its digest is fixed: a gate approves
work against a request that cannot silently change behind it.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

REQUEST_FILE = "REQUEST.md"

RequestSource = Literal["jira", "github", "gitlab", "web", "cli", "internal"]
REQUEST_SOURCES: frozenset[str] = frozenset({"jira", "github", "gitlab", "web", "cli", "internal"})


class RequestError(Exception):
    """Invalid request input or unsafe path."""


@dataclass(frozen=True)
class RunRequestData:
    """Normalized request carried by a run."""

    source: RequestSource
    key: str
    title: str
    body: str = ""
    author: str = ""
    url: str | None = None

    @property
    def sha256(self) -> str:
        """Canonical digest over the request identity and content."""
        canonical = json.dumps(
            {
                "source": self.source,
                "key": self.key,
                "title": self.title,
                "body": self.body,
            },
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def render_markdown(self) -> str:
        """Markdown file written into the run's worktree as ``REQUEST.md``."""
        heading = self.title.strip() or (f"Request {self.key}" if self.key else "Request")
        lines = [
            f"# {heading}",
            "",
            f"- **Source**: {self.source}",
        ]
        if self.key:
            lines.append(f"- **Key**: {self.key}")
        if self.author:
            lines.append(f"- **Author**: {self.author}")
        if self.url:
            lines.append(f"- **URL**: {self.url}")
        lines.append(f"- **Digest**: `sha256:{self.sha256}`")
        body = self.body.strip()
        if body:
            lines.extend(["", body])
        return "\n".join(lines) + "\n"

    def audit_detail(self) -> str:
        """Single structured header line followed by the title (parsed by ``RunState``)."""
        parts = [f"source={self.source}", f"key={self.key or '-'}", f"sha256={self.sha256}"]
        if self.author:
            parts.append(f"author={_clean_token(self.author)}")
        if self.url:
            parts.append(f"url={_clean_token(self.url)}")
        header = " ".join(parts)
        title = self.title.strip().replace("\n", " ")[:300]
        return f"{header}\n{title}" if title else header

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "source": self.source,
            "key": self.key,
            "title": self.title,
            "body": self.body,
            "author": self.author,
        }
        if self.url:
            out["url"] = self.url
        return out

    @staticmethod
    def from_dict(data: dict[str, Any]) -> RunRequestData:
        raw_source = str(data.get("source", ""))
        if raw_source not in REQUEST_SOURCES:
            raise RequestError(f"unsupported request source {raw_source!r}")
        title = str(data.get("title", "")).strip()
        body = str(data.get("body", ""))
        if not title and not body.strip():
            raise RequestError("request must have a title or body")
        url_raw = data.get("url")
        return RunRequestData(
            source=cast(RequestSource, raw_source),
            key=str(data.get("key", "")).strip(),
            title=title,
            body=body,
            author=str(data.get("author", "")).strip(),
            url=str(url_raw).strip() if url_raw else None,
        )


@dataclass(frozen=True)
class RecordedRequest:
    """Read-only summary parsed from the run's ``request.recorded`` audit entry."""

    source: str
    key: str
    sha256: str
    author: str = ""
    url: str | None = None
    title: str = ""


def _clean_token(value: str) -> str:
    """Keep header tokens space-free so key=value parsing stays unambiguous."""
    return "_".join(value.strip().split())


def from_text(
    text: str,
    *,
    source: RequestSource,
    author: str = "",
    key: str = "",
    url: str | None = None,
) -> RunRequestData:
    """Build a structured request from free-form text (CLI ``--request`` or portal launch form)."""
    cleaned = text.strip()
    if not cleaned:
        raise RequestError("request text cannot be empty")
    lines = cleaned.splitlines()
    first = lines[0].lstrip("#").strip()
    if len(lines) == 1:
        title = first[:120]
        body = cleaned if len(first) > 120 else ""
    else:
        title = first[:120]
        body = "\n".join(lines[1:]).strip()
    return RunRequestData(
        source=source,
        key=key or source,
        title=title,
        body=body,
        author=author,
        url=url,
    )


def load_request_arg(
    raw: str, *, source: RequestSource = "cli", author: str = ""
) -> RunRequestData:
    """Parse ``--request``: ``@path`` reads a UTF-8 file, any other value is literal text."""
    if raw.startswith("@"):
        path = Path(raw[1:])
        if not path.is_file():
            raise RequestError(f"request file not found: {path}")
        return from_text(path.read_text(encoding="utf-8"), source=source, author=author)
    return from_text(raw, source=source, author=author)


def write_request(workdir: Path, request: RunRequestData) -> Path:
    """Write ``REQUEST.md`` inside ``workdir``, confined to that directory."""
    root = workdir.resolve()
    target = (root / REQUEST_FILE).resolve()
    if not target.is_relative_to(root):
        raise RequestError("request target escapes worktree")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(request.render_markdown(), encoding="utf-8")
    return target
