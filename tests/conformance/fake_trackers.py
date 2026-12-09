"""In-memory fakes of the Jira, GitHub, GitLab and Confluence REST subsets (no sockets)."""

from __future__ import annotations

import httpx

SEEN: list[httpx.Request] = []


def _ok(body: object) -> httpx.Response:
    return httpx.Response(200, json=body)


def jira() -> httpx.MockTransport:
    def handle(req: httpx.Request) -> httpx.Response:
        SEEN.append(req)
        if req.url.path.endswith("/issue/PAY-139") and req.method == "GET":
            return _ok(
                {
                    "key": "PAY-139",
                    "fields": {
                        "summary": "Split refund and chargeback flows",
                        "description": "Separate the two payment paths.",
                        "status": {"name": "In Progress"},
                        "issuetype": {"name": "Story"},
                        "labels": ["asac-enabled"],
                    },
                }
            )
        if req.url.path.endswith("/issue/PAY-139/comment") and req.method == "POST":
            return httpx.Response(201, json={"id": "101"})
        if req.url.path.endswith("/issue/PAY-139/transitions"):
            if req.method == "GET":
                return _ok(
                    {
                        "transitions": [
                            {"id": "31", "name": "Done", "to": {"name": "Done"}},
                            {"id": "21", "name": "In Review", "to": {"name": "In Review"}},
                        ]
                    }
                )
            return httpx.Response(204)
        return httpx.Response(404, json={})

    return httpx.MockTransport(handle)


def github_issues() -> httpx.MockTransport:
    def handle(req: httpx.Request) -> httpx.Response:
        SEEN.append(req)
        if req.url.path == "/repos/o/r/issues/12":
            if req.method == "PATCH":
                return _ok({"number": 12, "state": "closed"})
            return _ok(
                {
                    "number": 12,
                    "title": "Refunds",
                    "body": "Handle partial refunds.",
                    "state": "open",
                    "labels": [{"name": "bug"}],
                }
            )
        if req.url.path == "/repos/o/r/issues/12/comments" and req.method == "POST":
            return httpx.Response(201, json={"id": 1})
        if req.url.path == "/repos/o/r/issues/12/labels" and req.method == "POST":
            return _ok([{"name": "in_review"}])
        return httpx.Response(404, json={})

    return httpx.MockTransport(handle)


def gitlab_issues() -> httpx.MockTransport:
    def handle(req: httpx.Request) -> httpx.Response:
        SEEN.append(req)
        raw = req.url.raw_path.decode()
        if raw == "/api/v4/projects/g%2Fp/issues/12":
            if req.method == "PUT":
                return _ok({"iid": 12, "state": "closed"})
            return _ok(
                {
                    "iid": 12,
                    "title": "Refunds",
                    "description": "Handle partial refunds.",
                    "state": "opened",
                    "labels": ["bug"],
                }
            )
        if raw == "/api/v4/projects/g%2Fp/issues/12/notes" and req.method == "POST":
            return httpx.Response(201, json={"id": 1})
        return httpx.Response(404, json={})

    return httpx.MockTransport(handle)


def confluence() -> httpx.MockTransport:
    page = {"id": "42", "title": "Refund policy", "_links": {"webui": "/spaces/PAY/pages/42"}}

    def handle(req: httpx.Request) -> httpx.Response:
        SEEN.append(req)
        if req.url.path == "/wiki/rest/api/content/search":
            text = req.url.params["cql"]
            return _ok({"results": [page] if "refund" in text.lower() else []})
        if req.url.path == "/wiki/rest/api/content/42":
            return _ok(page)
        return httpx.Response(404, json={})

    return httpx.MockTransport(handle)


def gitlab_wiki() -> httpx.MockTransport:
    pages = [{"slug": "refund-policy", "title": "Refund policy"}, {"slug": "home", "title": "Home"}]

    def handle(req: httpx.Request) -> httpx.Response:
        SEEN.append(req)
        path = req.url.raw_path.decode()
        if path == "/api/v4/projects/g%2Fp/wikis":
            return _ok(pages)
        if path == "/api/v4/projects/g%2Fp/wikis/refund-policy":
            return _ok(pages[0])
        return httpx.Response(404, json={})

    return httpx.MockTransport(handle)
