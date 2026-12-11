"""Adapter selection. Adapters are looked up by name from configuration."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from asac.adapters.base import AdapterContext, HarnessError
from asac.adapters.claude_code import ClaudeCodeHarness
from asac.adapters.fake_harness import FakeHarness
from asac.adapters.file_mount import (
    AntigravityHarness,
    BobHarness,
    CodexHarness,
    CopilotHarness,
    CursorHarness,
)
from asac.adapters.state_sqlite import SqliteStateStore
from asac.ports.harness import Harness
from asac.ports.jobs import JobQueue
from asac.ports.projects import ProjectRegistry
from asac.ports.state import StateStore


class AdapterNotAvailable(Exception):
    pass


HARNESS_ADAPTERS: dict[str, Callable[[AdapterContext], Harness]] = {
    "fake": FakeHarness,
    "claude-code": ClaudeCodeHarness,
    "codex": CodexHarness,
    "antigravity": AntigravityHarness,
    "copilot": CopilotHarness,
    "cursor": CursorHarness,
    "bob": BobHarness,
}


def harness_factory(name: str, ctx: AdapterContext) -> Harness:
    factory = HARNESS_ADAPTERS.get(name)
    if factory is None:
        available = ", ".join(sorted(HARNESS_ADAPTERS))
        raise AdapterNotAvailable(
            f"harness '{name}' has no adapter in this build (available: {available}); "
            "use --harness fake or claude-code"
        )
    return factory(ctx)


def harness_available(name: str) -> bool:
    return name in HARNESS_ADAPTERS


def state_dir(project_root: Path, project: str | None = None) -> Path:
    """Where SQLite state lives. With a shared ``ASAC_STATE_DIR``, each project gets a folder."""
    env = os.environ.get("ASAC_STATE_DIR")
    if env:
        return Path(env) / project if project else Path(env)
    return project_root / ".asac-state"


def open_state(project_root: Path, project: str | None = None) -> StateStore:
    """SQLite by default; ``ASAC_STATE_URL=postgresql://...`` selects the Postgres adapter.

    ``project`` (or ``ASAC_PROJECT``) separates the data of several projects that share one
    backend: a folder per project for SQLite, a schema per project for Postgres.
    """
    project = project or os.environ.get("ASAC_PROJECT") or None
    url = os.environ.get("ASAC_STATE_URL")
    if url:
        if not url.startswith(("postgresql://", "postgres://")):
            raise AdapterNotAvailable("ASAC_STATE_URL must start with postgresql://")
        try:
            from asac.adapters.state_postgres import PostgresStateStore
        except ImportError:
            raise AdapterNotAvailable(
                "the Postgres state store needs the 'postgres' extra "
                "(pip install 'asac-cli[postgres]')"
            ) from None
        schema = "asac_" + project.replace("-", "_") if project else None
        return PostgresStateStore(url, schema)
    return SqliteStateStore(state_dir(project_root, project) / "state.db")


def open_jobs(project_root: Path, project: str | None = None) -> JobQueue:
    """Open the shared ``JobQueue`` (Postgres when ``ASAC_STATE_URL`` is set, else SQLite)."""
    project = project or os.environ.get("ASAC_PROJECT") or None
    url = os.environ.get("ASAC_STATE_URL")
    if url:
        if not url.startswith(("postgresql://", "postgres://")):
            raise AdapterNotAvailable("ASAC_STATE_URL must start with postgresql://")
        try:
            from asac.adapters.jobs_postgres import PostgresJobQueue
        except ImportError:
            raise AdapterNotAvailable(
                "the Postgres job queue needs the 'postgres' extra "
                "(pip install 'asac-cli[postgres]')"
            ) from None
        return PostgresJobQueue(url)
    from asac.adapters.jobs_sqlite import SqliteJobQueue

    folder = state_dir(project_root, project)
    folder.mkdir(parents=True, exist_ok=True)
    return SqliteJobQueue(folder / "jobs.db")


def open_projects(data_dir: Path) -> ProjectRegistry:
    """Open the shared ``ProjectRegistry`` (Postgres if ``ASAC_STATE_URL`` is set, else SQLite)."""
    url = os.environ.get("ASAC_STATE_URL")
    if url:
        if not url.startswith(("postgresql://", "postgres://")):
            raise AdapterNotAvailable("ASAC_STATE_URL must start with postgresql://")
        try:
            from asac.adapters.projects_postgres import PostgresProjectRegistry
        except ImportError:
            raise AdapterNotAvailable(
                "the Postgres project registry needs the 'postgres' extra "
                "(pip install 'asac-cli[postgres]')"
            ) from None
        return PostgresProjectRegistry(url)
    from asac.adapters.projects_sqlite import SqliteProjectRegistry

    data_dir.mkdir(parents=True, exist_ok=True)
    return SqliteProjectRegistry(data_dir / "portal-admin.db")


def _pg_dsn() -> str | None:
    url = os.environ.get("ASAC_STATE_URL")
    if not url:
        return None
    if not url.startswith(("postgresql://", "postgres://")):
        raise AdapterNotAvailable("ASAC_STATE_URL must start with postgresql://")
    return url


def open_admin(data_dir: Path) -> Any:
    """Open the shared ``AdminStore`` (Postgres HA when ``ASAC_STATE_URL`` is set, else SQLite)."""
    dsn = _pg_dsn()
    if dsn:
        from asac.adapters.postgres_portal import PostgresAdminStore

        return PostgresAdminStore(dsn)
    from asac.adapters.admin_sqlite import SqliteAdminStore

    data_dir.mkdir(parents=True, exist_ok=True)
    return SqliteAdminStore(data_dir / "portal-admin.db")


def open_products(data_dir: Path) -> Any:
    """Open the shared L5 ``ProductStore`` (Postgres HA when ``ASAC_STATE_URL`` is set)."""
    dsn = _pg_dsn()
    if dsn:
        from asac.adapters.postgres_portal import PostgresProductStore

        return PostgresProductStore(dsn)
    from asac.engine.products import SqliteProductStore

    data_dir.mkdir(parents=True, exist_ok=True)
    return SqliteProductStore(data_dir / "portal-admin.db")


def open_sdd_memory(data_dir: Path) -> Any:
    """Open the shared L9/SDD ``SddMemoryStore`` (Postgres HA when ``ASAC_STATE_URL`` is set)."""
    dsn = _pg_dsn()
    if dsn:
        from asac.adapters.postgres_portal import PostgresSddMemoryStore

        return PostgresSddMemoryStore(dsn)
    from asac.adapters.sdd_memory_sqlite import SqliteSddMemoryStore

    data_dir.mkdir(parents=True, exist_ok=True)
    return SqliteSddMemoryStore(data_dir / "portal-admin.db")


__all__ = [
    "AdapterContext",
    "AdapterNotAvailable",
    "HarnessError",
    "harness_factory",
    "open_admin",
    "open_jobs",
    "open_products",
    "open_projects",
    "open_sdd_memory",
]
