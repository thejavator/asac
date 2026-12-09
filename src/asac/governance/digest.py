"""Action digests and approval freshness checks (invariant G1).

An approval binds to a canonical digest of the exact object being decided:
- specification: ``sha256(spec)``
- commit: ``sha256(commit_sha)``
- merge request: ``sha256(repo + cr_id + head_sha)``

If the object changes or the approval expires before execution, the approval is no longer valid
and the gate returns to ``pending`` (``gate.stale`` / ``gate.expired``).
"""

from __future__ import annotations

import hashlib
import json

from asac.clock import parse_ts
from asac.ports.state import GateRecord


def _canon_hash(payload: dict[str, str]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def commit_digest(sha: str) -> str:
    return _canon_hash({"kind": "commit", "sha": sha.strip()})


def spec_digest(content: str | bytes) -> str:
    raw = content.encode("utf-8") if isinstance(content, str) else content
    body_hash = hashlib.sha256(raw).hexdigest()
    return _canon_hash({"kind": "spec", "content_sha256": body_hash})


def mr_digest(repo: str, cr_id: str, head_sha: str) -> str:
    return _canon_hash(
        {
            "kind": "pr_merge",
            "repo": repo.strip(),
            "cr_id": cr_id.strip(),
            "head_sha": head_sha.strip(),
        }
    )


def check_approval_freshness(
    gate: GateRecord, current_digest: str | None, now: str
) -> tuple[bool, str | None]:
    """Return ``(True, None)`` if an approval still holds, else ``(False, reason)``."""
    if gate.expires_at and parse_ts(now) > parse_ts(gate.expires_at):
        return False, "gate.expired"
    if gate.action_digest and current_digest and gate.action_digest != current_digest:
        return False, "gate.stale"
    return True, None
