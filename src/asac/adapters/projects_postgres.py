"""PostgreSQL adapter for :class:`asac.ports.projects.ProjectRegistry`.

Shared by the portal and the dynamic multi-project worker pool when ``ASAC_STATE_URL`` is set,
so projects registered in the UI become runnable by workers immediately without restarting any
container.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import psycopg
from psycopg import errors

from asac.ports.projects import Directory, Project, ProjectError

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS projects (
        seq BIGSERIAL,
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        manifest TEXT NOT NULL,
        team TEXT,
        repo TEXT,
        access TEXT NOT NULL DEFAULT '[]',
        archived BOOLEAN NOT NULL DEFAULT FALSE
    )""",
    """CREATE TABLE IF NOT EXISTS organization (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        name TEXT NOT NULL,
        org_roles TEXT NOT NULL DEFAULT '[]'
    )""",
]

_COLS = "id, name, manifest, team, repo, access, archived"


class PostgresProjectRegistry:
    def __init__(self, dsn: str, *, conn: Any | None = None) -> None:
        self._lock = threading.RLock()
        self._db: Any = conn if conn is not None else psycopg.connect(dsn, autocommit=True)
        with self._lock:
            for stmt in SCHEMA:
                self._db.execute(stmt)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def load(self, include_archived: bool = False) -> Directory:
        with self._lock:
            where = "" if include_archived else "WHERE archived = FALSE "
            rows = self._db.execute(
                f"SELECT {_COLS} FROM projects {where}ORDER BY seq, id"
            ).fetchall()
            org = self._db.execute(
                "SELECT name, org_roles FROM organization WHERE id = 1"
            ).fetchone()
        name, roles = (
            (str(org[0]), frozenset(json.loads(str(org[1]))))
            if org
            else ("Organization", frozenset())
        )
        projects = tuple(
            Project(
                id=str(i),
                name=str(n),
                manifest=Path(str(m)),
                team=None if t is None else str(t),
                repo=None if r is None else str(r),
                access=frozenset(json.loads(str(a))),
                archived=bool(ar),
            )
            for i, n, m, t, r, a, ar in rows
        )
        return Directory(name, roles, projects)

    def create(self, project: Project) -> None:
        with self._lock:
            try:
                cur = self._db.execute(
                    "INSERT INTO projects (id, name, manifest, team, repo, access) "
                    "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING RETURNING id",
                    (
                        project.id,
                        project.name,
                        str(project.manifest),
                        project.team,
                        project.repo,
                        json.dumps(sorted(project.access)),
                    ),
                )
            except errors.UniqueViolation:
                raise ProjectError(f"project {project.id} already exists") from None
            if cur.fetchone() is None:
                raise ProjectError(f"project {project.id} already exists")

    def update(self, project: Project) -> None:
        with self._lock:
            cur = self._db.execute(
                "UPDATE projects SET name=%s, manifest=%s, team=%s, repo=%s, access=%s WHERE id=%s",
                (
                    project.name,
                    str(project.manifest),
                    project.team,
                    project.repo,
                    json.dumps(sorted(project.access)),
                    project.id,
                ),
            )
        if cur.rowcount != 1:
            raise ProjectError(f"unknown project {project.id}")

    def set_archived(self, project_id: str, archived: bool) -> None:
        with self._lock:
            cur = self._db.execute(
                "UPDATE projects SET archived=%s WHERE id=%s", (bool(archived), project_id)
            )
        if cur.rowcount != 1:
            raise ProjectError(f"unknown project {project_id}")

    def set_organization(self, name: str, org_roles: frozenset[str]) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO organization (id, name, org_roles) VALUES (1, %s, %s) "
                "ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, "
                "org_roles = EXCLUDED.org_roles",
                (name, json.dumps(sorted(org_roles))),
            )


__all__ = ["PostgresProjectRegistry", "SCHEMA"]
