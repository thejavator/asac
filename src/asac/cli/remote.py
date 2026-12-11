"""Outbound-only HTTPS CLI client for Web <-> CLI symmetry (R1: zero inbound workstation port).

Supports both enterprise OIDC Device Authorization Flow (``POST /api/v1/auth/device`` +
browser approval at ``/cli/verify``) and local dev persona login (``ASAC_ENV=dev``).
Stores per-portal session cookies + CSRF token in ``~/.asac/credentials.json`` (mode ``0600``,
overridable via ``ASAC_CONFIG_DIR`` for isolated tests).
"""

from __future__ import annotations

import contextlib
import json
import os
import time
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


@dataclass(frozen=True)
class DeviceChallenge:
    device_code: str
    user_code: str
    verification_uri: str
    verification_uri_complete: str
    expires_in: int
    interval: int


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

    def start_device_login(self) -> DeviceChallenge:
        """Initiate an enterprise OIDC-backed CLI Device Authorization Flow (R1 outbound)."""
        r = self._client.post("/api/v1/auth/device")
        if r.status_code != 200:
            raise RemoteError(f"device auth start failed (HTTP {r.status_code}): {r.text[:200]}")
        body = r.json()
        return DeviceChallenge(
            device_code=str(body["device_code"]),
            user_code=str(body["user_code"]),
            verification_uri=str(body["verification_uri"]),
            verification_uri_complete=str(body["verification_uri_complete"]),
            expires_in=int(body.get("expires_in", 600)),
            interval=int(body.get("interval", 2)),
        )

    def poll_device_login(
        self, device_code: str, *, timeout: float = 300.0, interval: float = 2.0
    ) -> RemoteProfile:
        """Poll ``/api/v1/auth/device/token`` until approved in the browser or expired."""
        deadline = time.monotonic() + timeout
        while True:
            r = self._client.post("/api/v1/auth/device/token", json={"device_code": device_code})
            if r.status_code == 200:
                body = r.json()
                prof = RemoteProfile(
                    portal_url=self.portal_url,
                    cookie=str(body["cookie"]),
                    csrf=str(body["csrf"]),
                    user_name=str(body["user_name"]),
                )
                save_profile(prof)
                return prof
            if r.status_code == 410:
                raise RemoteError("device login code expired; run `asac login` again")
            if r.status_code != 202:
                raise RemoteError(f"device login failed (HTTP {r.status_code}): {r.text[:200]}")
            if time.monotonic() >= deadline:
                raise RemoteError("timed out waiting for browser approval")
            time.sleep(max(0.05, interval))

    def _headers(self, prof: RemoteProfile) -> tuple[dict[str, str], dict[str, str]]:
        return ({"X-CSRF-Token": prof.csrf}, {"asac_session": prof.cookie})

    def _request(self, method: str, path: str, *, json_body: dict[str, Any] | None = None) -> Any:
        prof = load_profile(self.portal_url)
        headers, cookies = self._headers(prof)
        r = self._client.request(
            method,
            path,
            json=json_body,
            headers=headers if method != "GET" else {},
            cookies=cookies,
        )
        if r.status_code not in (200, 201, 202, 204):
            raise RemoteError(f"{method} {path} refused (HTTP {r.status_code}): {r.text[:200]}")
        return r.json() if r.content else None

    def list_projects(self) -> list[dict[str, Any]]:
        return list(self._request("GET", "/api/v1/projects") or [])

    def list_runs(self, project_id: str, *, limit: int = 25) -> list[dict[str, Any]]:
        page = self._request("GET", f"/api/v1/projects/{project_id}/runs?limit={limit}")
        return list((page or {}).get("items", []))

    def get_run(self, project_id: str, run_id: str) -> dict[str, Any]:
        return dict(self._request("GET", f"/api/v1/projects/{project_id}/runs/{run_id}") or {})

    def start_run(
        self,
        project_id: str,
        pipeline: str,
        *,
        request_title: str = "",
        request_body: str = "",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"pipeline": pipeline}
        if request_title:
            payload["request_title"] = request_title
        if request_body:
            payload["request_body"] = request_body
        return dict(
            self._request("POST", f"/api/v1/projects/{project_id}/runs", json_body=payload) or {}
        )

    def deliver_run(self, project_id: str, run_id: str) -> dict[str, Any]:
        return dict(
            self._request("POST", f"/api/v1/projects/{project_id}/runs/{run_id}/deliver") or {}
        )

    def decide_gate(
        self, project_id: str, gate_id: str, decision: str, *, comment: str = ""
    ) -> dict[str, Any]:
        return dict(
            self._request(
                "POST",
                f"/api/v1/projects/{project_id}/gates/{gate_id}/decision",
                json_body={"decision": decision, "comment": comment},
            )
            or {}
        )

    def list_decisions(
        self, project_id: str | None = None, *, mine: bool = True
    ) -> list[dict[str, Any]]:
        qs = f"?mine={'true' if mine else 'false'}" + (
            f"&project={project_id}" if project_id else ""
        )
        return list(self._request("GET", f"/api/v1/decisions{qs}") or [])

    def list_specs(self, project_id: str) -> list[dict[str, Any]]:
        return list(self._request("GET", f"/api/v1/projects/{project_id}/specs") or [])

    def takeover(self, project_id: str, run_id: str) -> dict[str, Any]:
        return dict(
            self._request("POST", f"/api/v1/projects/{project_id}/runs/{run_id}/takeover") or {}
        )

    def submit_remote(
        self,
        project_id: str,
        run_id: str,
        commit_sha: str,
        *,
        step_id: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        return dict(
            self._request(
                "POST",
                f"/api/v1/projects/{project_id}/runs/{run_id}/submit",
                json_body={"commit_sha": commit_sha, "step_id": step_id, "note": note},
            )
            or {}
        )


__all__ = [
    "DeviceChallenge",
    "RemoteError",
    "RemotePortalClient",
    "RemoteProfile",
    "load_profile",
    "save_profile",
]
