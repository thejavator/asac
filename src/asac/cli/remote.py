"""Outbound-only HTTPS CLI client for Web <-> CLI symmetry (R1: zero inbound workstation port).

Stores per-portal session cookies + CSRF token in ``~/.asac/credentials.json`` (mode ``0600``,
overridable via ``ASAC_CONFIG_DIR`` for isolated tests).
"""

from __future__ import annotations

import contextlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx


class RemoteError(Exception):
    """Any failure communicating with a remote ASAC portal."""


@dataclass(frozen=True)
class RemoteProfile:
    portal_url: str
    cookie: str
    csrf: str
    user_name: str


def _creds_path() -> Path:
    base = Path(os.environ.get("ASAC_CONFIG_DIR") or (Path.home() / ".asac"))
    return base / "credentials.json"


def save_profile(profile: RemoteProfile) -> Path:
    path = _creds_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    data[profile.portal_url.rstrip("/")] = {
        "cookie": profile.cookie,
        "csrf": profile.csrf,
        "user_name": profile.user_name,
    }
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    with contextlib.suppress(OSError):
        path.chmod(0o600)
    return path


def load_profile(portal_url: str) -> RemoteProfile:
    path = _creds_path()
    if not path.is_file():
        raise RemoteError(f"not logged in; run `asac login --portal {portal_url}` first")
    data = json.loads(path.read_text(encoding="utf-8"))
    key = portal_url.rstrip("/")
    entry = data.get(key)
    if not isinstance(entry, dict) or not entry.get("cookie"):
        raise RemoteError(f"no saved session for {key}; run `asac login --portal {key}`")
    return RemoteProfile(
        portal_url=key,
        cookie=str(entry["cookie"]),
        csrf=str(entry.get("csrf", "")),
        user_name=str(entry.get("user_name", "")),
    )


class RemotePortalClient:
    """Outbound HTTPS client targeting ``/api/v1`` of an ASAC portal."""

    def __init__(self, portal_url: str, *, client: httpx.Client | None = None) -> None:
        self.portal_url = portal_url.rstrip("/")
        self._client = client or httpx.Client(base_url=self.portal_url, timeout=30.0)

    def login_dev(self, persona: str) -> RemoteProfile:
        """Sign in against a portal running in ``ASAC_ENV=dev`` (local/demo convenience)."""
        r = self._client.get(f"/login?persona={persona}", follow_redirects=False)
        if r.status_code not in (200, 303):
            raise RemoteError(f"login failed (HTTP {r.status_code}): {r.text[:200]}")
        cookie = r.cookies.get("asac_session") or self._client.cookies.get("asac_session") or ""
        if not cookie:
            raise RemoteError("portal did not issue an asac_session cookie")
        me_r = self._client.get("/api/v1/me", cookies={"asac_session": cookie})
        if me_r.status_code != 200:
            raise RemoteError(f"failed to load session profile (HTTP {me_r.status_code})")
        me = me_r.json()
        prof = RemoteProfile(
            portal_url=self.portal_url,
            cookie=cookie,
            csrf=str(me["csrf"]),
            user_name=str(me["name"]),
        )
        save_profile(prof)
        return prof

    def _headers(self, prof: RemoteProfile) -> tuple[dict[str, str], dict[str, str]]:
        return ({"X-CSRF-Token": prof.csrf}, {"asac_session": prof.cookie})

    def takeover(self, project_id: str, run_id: str) -> dict[str, Any]:
        prof = load_profile(self.portal_url)
        headers, cookies = self._headers(prof)
        r = self._client.post(
            f"/api/v1/projects/{project_id}/runs/{run_id}/takeover",
            headers=headers,
            cookies=cookies,
        )
        if r.status_code != 200:
            raise RemoteError(f"takeover refused (HTTP {r.status_code}): {r.text[:200]}")
        return dict(r.json())

    def submit_remote(
        self,
        project_id: str,
        run_id: str,
        commit_sha: str,
        *,
        step_id: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        prof = load_profile(self.portal_url)
        headers, cookies = self._headers(prof)
        r = self._client.post(
            f"/api/v1/projects/{project_id}/runs/{run_id}/submit",
            json={"commit_sha": commit_sha, "step_id": step_id, "note": note},
            headers=headers,
            cookies=cookies,
        )
        if r.status_code != 200:
            raise RemoteError(f"remote submit refused (HTTP {r.status_code}): {r.text[:200]}")
        return dict(r.json())


__all__ = [
    "RemoteError",
    "RemotePortalClient",
    "RemoteProfile",
    "load_profile",
    "save_profile",
]
