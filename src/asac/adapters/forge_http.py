"""GitHub and GitLab adapters for the Forge port (REST over httpx, no new dependency).

The token is a constructor argument resolved from the vault by the caller. It goes only in a
request header and never appears in an error message. Writes never force: a moved branch is
reported as ``Conflict``.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from asac.adapters.forge_git import git_checkout, git_push_branch
from asac.ports.forge import (
    Author,
    Capabilities,
    ChangeRequest,
    CommitStatus,
    Conflict,
    FileContent,
    ForgeError,
    NotFound,
    Repository,
    StatusState,
)

TokenSource = str | Callable[[], str]


def _resolve_token(token: TokenSource) -> str:
    return token() if callable(token) else token


def _basic_header(user: str, token: str) -> str:
    raw = base64.b64encode(f"{user}:{token}".encode()).decode()
    return f"Authorization: Basic {raw}"


_SHA = re.compile(r"^[0-9a-f]{40}$")
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,100}$")


def _check_path(path: str) -> str:
    parts = path.split("/")
    if not path or path.startswith("/") or ".." in parts or "\x00" in path or "" in parts:
        raise ForgeError(f"refused path: {path!r}")
    return path


def _check_branch(name: str) -> str:
    if not _BRANCH.match(name) or ".." in name or name.endswith(("/", ".lock")):
        raise ForgeError(f"refused branch name: {name!r}")
    return name


class _Http:
    def __init__(
        self,
        base: str,
        headers: dict[str, str] | Callable[[], dict[str, str]],
        client: httpx.Client | None,
    ) -> None:
        self.base = base.rstrip("/")
        self.client = client or httpx.Client(timeout=20, follow_redirects=False)
        self._headers = headers

    @property
    def headers(self) -> dict[str, str]:
        return self._headers() if callable(self._headers) else self._headers

    def call(
        self,
        method: str,
        path: str,
        *,
        ok: tuple[int, ...] = (200, 201),
        conflict_codes: tuple[int, ...] = (),
        **kw: Any,
    ) -> Any:
        try:
            r = self.client.request(method, self.base + path, headers=self.headers, **kw)
        except httpx.HTTPError as exc:
            raise ForgeError(f"forge unreachable: {type(exc).__name__}") from None
        if r.status_code == 404:
            raise NotFound(f"{method} {path.split('?')[0]}: not found")
        if r.status_code in conflict_codes:
            raise Conflict(f"{method} {path.split('?')[0]} conflict ({r.status_code})", "")
        if r.status_code not in ok:
            raise ForgeError(f"{method} {path.split('?')[0]} answered {r.status_code}")
        return r.json() if r.content else None


class GitHubForge:
    def __init__(
        self,
        repo: str,
        token: TokenSource,
        api: str = "https://api.github.com",
        client: httpx.Client | None = None,
        git_remote: str | None = None,
    ) -> None:
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            raise ForgeError("repo must look like owner/name")
        self.repo = repo
        self._token = token
        web = (
            "https://github.com"
            if api.rstrip("/") == "https://api.github.com"
            else re.sub(r"/api/v3/?$", "", api.rstrip("/"))
        )
        self._git_remote = git_remote or f"{web}/{repo}.git"
        self.h = _Http(
            api,
            lambda: {
                "Authorization": f"Bearer {_resolve_token(self._token)}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            client,
        )

    def _p(self, tail: str) -> str:
        return f"/repos/{self.repo}{tail}"

    def capabilities(self) -> Capabilities:
        return Capabilities(change_requests=True, members=True, webhooks=True)

    def default_branch(self) -> str:
        return str(self.h.call("GET", self._p(""))["default_branch"])

    def head(self, branch: str) -> str:
        ref = self.h.call("GET", self._p(f"/git/ref/heads/{quote(_check_branch(branch))}"))
        return str(ref["object"]["sha"])

    def read_file(self, path: str, branch: str | None = None) -> FileContent:
        branch = _check_branch(branch or self.default_branch())
        sha = self.head(branch)
        got = self.h.call(
            "GET", self._p(f"/contents/{quote(_check_path(path))}"), params={"ref": sha}
        )
        if not isinstance(got, dict) or got.get("type") != "file":
            raise NotFound(f"no such file: {path}")
        return FileContent(path, base64.b64decode(got["content"]).decode("utf-8"), sha)

    def create_branch(self, name: str, from_sha: str) -> None:
        _check_branch(name)
        if not _SHA.match(from_sha):
            raise ForgeError("from_sha must be a full commit id")
        try:
            self.head(name)
        except NotFound:
            self.h.call(
                "POST", self._p("/git/refs"), json={"ref": f"refs/heads/{name}", "sha": from_sha}
            )
            return
        raise ForgeError(f"branch already exists: {name}")

    def commit_files(
        self, branch: str, files: dict[str, str], message: str, author: Author, base_sha: str
    ) -> str:
        current = self.head(branch)
        if current != base_sha:
            raise Conflict(f"{branch} moved since the draft was based on it", current)
        base_commit = self.h.call("GET", self._p(f"/git/commits/{current}"))
        tree = self.h.call(
            "POST",
            self._p("/git/trees"),
            json={
                "base_tree": base_commit["tree"]["sha"],
                "tree": [
                    {"path": _check_path(p), "mode": "100644", "type": "blob", "content": c}
                    for p, c in files.items()
                ],
            },
        )
        commit = self.h.call(
            "POST",
            self._p("/git/commits"),
            json={
                "message": f"{message}\n\nAuthored-via: ASAC portal on behalf of "
                f"{author.name} <{author.email}>",
                "tree": tree["sha"],
                "parents": [current],
                "author": {"name": author.name, "email": author.email},
            },
        )
        try:  # force=false: GitHub refuses a non fast-forward update
            self.h.call(
                "PATCH",
                self._p(f"/git/refs/heads/{quote(branch)}"),
                json={"sha": commit["sha"], "force": False},
            )
        except ForgeError:
            raise Conflict(f"{branch} moved while committing", self.head(branch)) from None
        return str(commit["sha"])

    def _cr(self, d: dict[str, Any]) -> ChangeRequest:
        state = "merged" if d.get("merged_at") else str(d["state"])
        return ChangeRequest(
            str(d["number"]), d["html_url"], d["head"]["ref"], d["base"]["ref"], state,
            d["user"]["login"],
        )  # fmt: skip

    def open_change_request(
        self, source: str, target: str, title: str, description: str
    ) -> ChangeRequest:
        try:
            d = self.h.call(
                "POST",
                self._p("/pulls"),
                conflict_codes=(422,),
                json={"head": source, "base": target, "title": title, "body": description},
            )
            return self._cr(d)
        except Conflict:
            # A previous attempt may have timed out / answered 5xx after creating the PR.
            owner = self.repo.split("/", 1)[0]
            existing = self.h.call(
                "GET",
                self._p("/pulls"),
                params={"state": "open", "head": f"{owner}:{source}", "base": target},
            )
            if isinstance(existing, list) and existing:
                return self._cr(existing[0])
            raise ForgeError(f"POST {self._p('/pulls')} answered 422") from None

    def get_change_request(self, cr_id: str) -> ChangeRequest:
        if not cr_id.isdigit():
            raise NotFound("unknown change request")
        return self._cr(self.h.call("GET", self._p(f"/pulls/{cr_id}")))

    def merge_change_request(
        self, cr_id: str, expected_head_sha: str | None = None
    ) -> ChangeRequest:
        if not cr_id.isdigit():
            raise NotFound("unknown change request")
        body: dict[str, Any] = {"merge_method": "merge"}
        if expected_head_sha is not None:
            body["sha"] = expected_head_sha
        try:
            self.h.call(
                "PUT",
                self._p(f"/pulls/{cr_id}/merge"),
                ok=(200,),
                conflict_codes=(405, 409),
                json=body,
            )
        except Conflict:
            cr = self.get_change_request(cr_id)
            raise Conflict(
                f"pull request #{cr_id} cannot be merged (head moved or conflict)",
                self.head(cr.source_branch) if cr.source_branch else "",
            ) from None
        return self.get_change_request(cr_id)

    def _git_auth(self) -> tuple[str | None, str | None]:
        if not self._git_remote.startswith(("http://", "https://")):
            return None, None
        tok = _resolve_token(self._token)
        return _basic_header("x-access-token", tok), tok

    def checkout(self, dest: Path, branch: str | None = None) -> str:
        header, tok = self._git_auth()
        return git_checkout(
            self._git_remote,
            dest,
            branch or self.default_branch(),
            extra_header=header,
            secret=tok,
        )

    def push_branch(
        self, repo_dir: Path, local_branch: str, remote_branch: str | None = None
    ) -> str:
        header, tok = self._git_auth()
        return git_push_branch(
            repo_dir,
            self._git_remote,
            local_branch,
            remote_branch,
            extra_header=header,
            secret=tok,
        )

    def _status(self, sha: str, d: dict[str, Any]) -> CommitStatus:
        creator_obj = d.get("creator") or {}
        creator = (
            str(creator_obj["login"])
            if isinstance(creator_obj, dict) and creator_obj.get("login")
            else None
        )
        raw = str(d.get("state", "error"))
        state: StatusState = raw if raw in ("pending", "success", "failure", "error") else "error"  # type: ignore[assignment]
        return CommitStatus(
            sha=sha,
            context=str(d.get("context", "")),
            state=state,
            description=str(d.get("description") or ""),
            target_url=d.get("target_url"),
            creator=creator,
        )

    def set_commit_status(
        self,
        sha: str,
        context: str,
        state: StatusState,
        description: str,
        target_url: str | None = None,
    ) -> CommitStatus:
        if not _SHA.match(sha):
            raise ForgeError("sha must be a full commit id")
        body: dict[str, Any] = {
            "state": state,
            "context": context,
            "description": description[:140],
        }
        if target_url:
            body["target_url"] = target_url
        d = self.h.call("POST", self._p(f"/statuses/{sha}"), json=body)
        return self._status(sha, d)

    def list_commit_statuses(self, sha: str) -> list[CommitStatus]:
        if not _SHA.match(sha):
            raise ForgeError("sha must be a full commit id")
        rows = self.h.call("GET", self._p(f"/commits/{sha}/statuses"))
        # GitHub returns newest-first; reverse so callers always receive oldest->newest.
        return [self._status(sha, d) for d in reversed(rows)]

    def list_repositories(self, org: str | None = None) -> list[Repository]:
        """List accessible repositories (in ``org`` if set, else for the authenticated user)."""
        path = f"/orgs/{org}/repos?per_page=100" if org else "/user/repos?per_page=100"
        rows = self.h.call("GET", path)
        return [
            Repository(
                full_name=str(r["full_name"]),
                name=str(r["name"]),
                url=str(r.get("html_url") or ""),
                default_branch=str(r.get("default_branch") or "main"),
                private=bool(r.get("private", True)),
            )
            for r in rows
        ]

    def create_repository(
        self,
        name: str,
        *,
        org: str | None = None,
        description: str = "",
        private: bool = True,
    ) -> Repository:
        """Create a new GitHub repository with an initial commit so branches can be opened."""
        path = f"/orgs/{org}/repos" if org else "/user/repos"
        r = self.h.call(
            "POST",
            path,
            json={
                "name": name,
                "description": description,
                "private": private,
                "auto_init": True,
            },
        )
        return Repository(
            full_name=str(r["full_name"]),
            name=str(r["name"]),
            url=str(r.get("html_url") or ""),
            default_branch=str(r.get("default_branch") or "main"),
            private=bool(r.get("private", private)),
        )


class GitLabForge:
    def __init__(
        self,
        project: str,
        token: TokenSource,
        api: str = "https://gitlab.com/api/v4",
        client: httpx.Client | None = None,
        git_remote: str | None = None,
    ) -> None:
        self.project = project
        self.pid = quote(project, safe="")  # "group/sub/name" or a numeric id
        self._token = token
        web = re.sub(r"/api/v4/?$", "", api.rstrip("/"))
        self._git_remote = git_remote or f"{web}/{project}.git"
        self.h = _Http(api, lambda: {"PRIVATE-TOKEN": _resolve_token(self._token)}, client)

    def _p(self, tail: str) -> str:
        return f"/projects/{self.pid}{tail}"

    def capabilities(self) -> Capabilities:
        return Capabilities(change_requests=True, members=True, webhooks=True)

    def default_branch(self) -> str:
        return str(self.h.call("GET", self._p(""))["default_branch"])

    def head(self, branch: str) -> str:
        b = self.h.call(
            "GET", self._p(f"/repository/branches/{quote(_check_branch(branch), safe='')}")
        )
        return str(b["commit"]["id"])

    def read_file(self, path: str, branch: str | None = None) -> FileContent:
        branch = _check_branch(branch or self.default_branch())
        sha = self.head(branch)
        got = self.h.call(
            "GET", self._p(f"/repository/files/{quote(_check_path(path), safe='')}"),
            params={"ref": sha},
        )  # fmt: skip
        return FileContent(path, base64.b64decode(got["content"]).decode("utf-8"), sha)

    def create_branch(self, name: str, from_sha: str) -> None:
        _check_branch(name)
        if not _SHA.match(from_sha):
            raise ForgeError("from_sha must be a full commit id")
        try:
            self.head(name)
        except NotFound:
            self.h.call(
                "POST", self._p("/repository/branches"), params={"branch": name, "ref": from_sha}
            )
            return
        raise ForgeError(f"branch already exists: {name}")

    def commit_files(
        self, branch: str, files: dict[str, str], message: str, author: Author, base_sha: str
    ) -> str:
        current = self.head(branch)
        if current != base_sha:
            raise Conflict(f"{branch} moved since the draft was based on it", current)
        actions = []
        for p, c in files.items():
            _check_path(p)
            try:
                self.h.call(
                    "GET",
                    self._p(f"/repository/files/{quote(p, safe='')}"),
                    params={"ref": current},
                )
                kind = "update"
            except NotFound:
                kind = "create"
            actions.append({"action": kind, "file_path": p, "content": c})
        done = self.h.call(
            "POST",
            self._p("/repository/commits"),
            json={
                "branch": branch,
                "start_sha": current,  # GitLab refuses if the branch is not at this commit
                "commit_message": f"{message}\n\nAuthored-via: ASAC portal on behalf of "
                f"{author.name} <{author.email}>",
                "author_name": author.name,
                "author_email": author.email,
                "actions": actions,
            },
        )
        return str(done["id"])

    def _cr(self, d: dict[str, Any]) -> ChangeRequest:
        state = {"opened": "open"}.get(d["state"], d["state"])
        return ChangeRequest(
            str(d["iid"]), d["web_url"], d["source_branch"], d["target_branch"], state,
            d["author"]["username"],
        )  # fmt: skip

    def open_change_request(
        self, source: str, target: str, title: str, description: str
    ) -> ChangeRequest:
        try:
            d = self.h.call(
                "POST",
                self._p("/merge_requests"),
                conflict_codes=(409,),
                json={
                    "source_branch": source,
                    "target_branch": target,
                    "title": title,
                    "description": description,
                },
            )
            return self._cr(d)
        except Conflict:
            existing = self.h.call(
                "GET",
                self._p("/merge_requests"),
                params={"state": "opened", "source_branch": source, "target_branch": target},
            )
            if isinstance(existing, list) and existing:
                return self._cr(existing[0])
            raise ForgeError(f"POST {self._p('/merge_requests')} answered 409") from None

    def get_change_request(self, cr_id: str) -> ChangeRequest:
        if not cr_id.isdigit():
            raise NotFound("unknown change request")
        return self._cr(self.h.call("GET", self._p(f"/merge_requests/{cr_id}")))

    def merge_change_request(
        self, cr_id: str, expected_head_sha: str | None = None
    ) -> ChangeRequest:
        if not cr_id.isdigit():
            raise NotFound("unknown change request")
        body: dict[str, Any] = {}
        if expected_head_sha is not None:
            body["sha"] = expected_head_sha
        try:
            d = self.h.call(
                "PUT",
                self._p(f"/merge_requests/{cr_id}/merge"),
                ok=(200,),
                conflict_codes=(405, 406, 409),
                json=body,
            )
        except Conflict:
            cr = self.get_change_request(cr_id)
            raise Conflict(
                f"merge request !{cr_id} cannot be merged (head moved or conflict)",
                self.head(cr.source_branch) if cr.source_branch else "",
            ) from None
        return self._cr(d)

    def _git_auth(self) -> tuple[str | None, str | None]:
        if not self._git_remote.startswith(("http://", "https://")):
            return None, None
        tok = _resolve_token(self._token)
        return _basic_header("oauth2", tok), tok

    def checkout(self, dest: Path, branch: str | None = None) -> str:
        header, tok = self._git_auth()
        return git_checkout(
            self._git_remote,
            dest,
            branch or self.default_branch(),
            extra_header=header,
            secret=tok,
        )

    def push_branch(
        self, repo_dir: Path, local_branch: str, remote_branch: str | None = None
    ) -> str:
        header, tok = self._git_auth()
        return git_push_branch(
            repo_dir,
            self._git_remote,
            local_branch,
            remote_branch,
            extra_header=header,
            secret=tok,
        )

    def _gl_status(self, sha: str, d: dict[str, Any]) -> CommitStatus:
        raw = str(d.get("status", "failed"))
        mapped: dict[str, StatusState] = {
            "pending": "pending",
            "running": "pending",
            "success": "success",
            "failed": "failure",
            "canceled": "error",
        }
        author = d.get("author") or {}
        creator = (
            str(author["username"]) if isinstance(author, dict) and author.get("username") else None
        )
        return CommitStatus(
            sha=sha,
            context=str(d.get("name", "")),
            state=mapped.get(raw, "error"),
            description=str(d.get("description") or ""),
            target_url=d.get("target_url"),
            creator=creator,
        )

    def set_commit_status(
        self,
        sha: str,
        context: str,
        state: StatusState,
        description: str,
        target_url: str | None = None,
    ) -> CommitStatus:
        if not _SHA.match(sha):
            raise ForgeError("sha must be a full commit id")
        gl_map = {
            "pending": "pending",
            "success": "success",
            "failure": "failed",
            "error": "failed",
        }
        body: dict[str, Any] = {
            "state": gl_map[state],
            "name": context,
            "description": description,
        }
        if target_url:
            body["target_url"] = target_url
        d = self.h.call("POST", self._p(f"/statuses/{sha}"), json=body)
        return self._gl_status(sha, d)

    def list_commit_statuses(self, sha: str) -> list[CommitStatus]:
        if not _SHA.match(sha):
            raise ForgeError("sha must be a full commit id")
        rows = self.h.call("GET", self._p(f"/repository/commits/{sha}/statuses"))
        return [self._gl_status(sha, d) for d in rows]

    def list_repositories(self, org: str | None = None) -> list[Repository]:
        """List accessible GitLab projects (in ``org`` group if set, else membership=true)."""
        path = (
            f"/groups/{quote(org, safe='')}/projects?per_page=100"
            if org
            else "/projects?membership=true&per_page=100"
        )
        rows = self.h.call("GET", path)
        return [
            Repository(
                full_name=str(r["path_with_namespace"]),
                name=str(r["name"]),
                url=str(r.get("web_url") or ""),
                default_branch=str(r.get("default_branch") or "main"),
                private=str(r.get("visibility", "private")) != "public",
            )
            for r in rows
        ]

    def create_repository(
        self,
        name: str,
        *,
        org: str | None = None,
        description: str = "",
        private: bool = True,
    ) -> Repository:
        """Create a new GitLab project initialized with a README."""
        body: dict[str, Any] = {
            "name": name,
            "description": description,
            "visibility": "private" if private else "public",
            "initialize_with_readme": True,
        }
        if org and org.isdigit():
            body["namespace_id"] = int(org)
        r = self.h.call("POST", "/projects", json=body)
        return Repository(
            full_name=str(r["path_with_namespace"]),
            name=str(r["name"]),
            url=str(r.get("web_url") or ""),
            default_branch=str(r.get("default_branch") or "main"),
            private=str(r.get("visibility", "private")) != "public",
        )
