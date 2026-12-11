"""PostgreSQL HA adapters for portal-level stores: Admin, Products (L5), and SDD Memory (L9).

Enables multi-replica portal deployments on Kubernetes/Postgres when ``ASAC_STATE_URL`` is set,
while sharing the exact domain logic of the SQLite implementations with zero behavioral drift.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Sequence
from typing import Any

from asac.adapters.admin_sqlite import SqliteAdminStore
from asac.adapters.sdd_memory_sqlite import SqliteSddMemoryStore
from asac.engine.products import SqliteProductStore

_INSERT_OR_IGNORE = re.compile(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", re.IGNORECASE)
_AUTOINC = re.compile(r"\bINTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT\b", re.IGNORECASE)


class _RowProxy:
    """Supports positional ``row[0]`` and column-name ``row['col']`` access like sqlite3.Row."""

    def __init__(self, columns: Sequence[str], values: Sequence[Any]) -> None:
        self._cols = tuple(columns)
        self._vals = tuple(values)
        self._map = dict(zip(self._cols, self._vals, strict=False))

    def __getitem__(self, key: int | str) -> Any:
        if isinstance(key, int):
            return self._vals[key]
        return self._map[key]

    def __iter__(self) -> Any:
        return iter(self._vals)

    def __len__(self) -> int:
        return len(self._vals)

    def keys(self) -> tuple[str, ...]:
        return self._cols


class _PgCursorProxy:
    def __init__(
        self,
        raw: Any,
        *,
        rowcount_override: int | None = None,
        lastrowid_override: int | None = None,
    ) -> None:
        self._raw = raw
        self._rowcount_override = rowcount_override
        self._lastrowid_override = lastrowid_override
        desc = getattr(raw, "description", None) or ()
        self._cols = [str(d[0]) for d in desc]

    @property
    def rowcount(self) -> int:
        if self._rowcount_override is not None:
            return self._rowcount_override
        return int(getattr(self._raw, "rowcount", -1))

    @property
    def lastrowid(self) -> int:
        if self._lastrowid_override is not None:
            return self._lastrowid_override
        return int(getattr(self._raw, "lastrowid", 0) or 0)

    def fetchone(self) -> _RowProxy | None:
        row = self._raw.fetchone()
        if row is None:
            return None
        if isinstance(row, _RowProxy):
            return row
        if isinstance(row, dict):
            return _RowProxy(list(row.keys()), list(row.values()))
        return _RowProxy(self._cols, row)

    def fetchall(self) -> list[_RowProxy]:
        rows = self._raw.fetchall()
        out: list[_RowProxy] = []
        for row in rows:
            if isinstance(row, _RowProxy):
                out.append(row)
            elif isinstance(row, dict):
                out.append(_RowProxy(list(row.keys()), list(row.values())))
            else:
                out.append(_RowProxy(self._cols, row))
        return out


def translate_sql_for_postgres(sql: str) -> str:
    """Translate SQLite-flavored SQL used by ASAC stores into valid PostgreSQL SQL."""
    s = sql.strip()
    if not s:
        return s
    s = _AUTOINC.sub("BIGSERIAL PRIMARY KEY", s)
    if _INSERT_OR_IGNORE.search(s):
        s = _INSERT_OR_IGNORE.sub("INSERT INTO", s)
        if "ON CONFLICT" not in s.upper():
            s = s.rstrip(";") + " ON CONFLICT DO NOTHING"
    # Replace positional ? outside single-quoted string literals with %s
    out: list[str] = []
    in_quote = False
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "'":
            in_quote = not in_quote
            out.append(ch)
        elif ch == "?" and not in_quote:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


class _PgConnectionBridge:
    """Presents a sqlite3-compatible surface backed by a real ``psycopg`` PostgreSQL connection."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn
        self.row_factory: Any = None

    def execute(self, sql: str, params: Sequence[Any] = ()) -> _PgCursorProxy:
        stripped = sql.strip()
        if stripped.upper().startswith("PRAGMA "):
            low = stripped.lower()
            if low.startswith("pragma table_info("):
                tbl = stripped[stripped.find("(") + 1 : stripped.rfind(")")].strip().strip("'\"")
                raw = self._conn.execute(
                    "SELECT ordinal_position, column_name FROM information_schema.columns "
                    "WHERE table_name = %s ORDER BY ordinal_position",
                    (tbl,),
                )
                return _PgCursorProxy(raw)
            return _PgCursorProxy(_EmptyCursor())
        pg_sql = translate_sql_for_postgres(stripped)
        wants_seq = (
            pg_sql.upper().startswith("INSERT INTO SPEC_MESSAGES")
            and "RETURNING" not in pg_sql.upper()
        )
        if wants_seq:
            pg_sql = pg_sql.rstrip(";") + " RETURNING seq"
        try:
            raw = (
                self._conn.execute(pg_sql, tuple(params)) if params else self._conn.execute(pg_sql)
            )
        except Exception as exc:
            if type(exc).__name__ in ("UniqueViolation", "IntegrityError", "ForeignKeyViolation"):
                import sqlite3

                raise sqlite3.IntegrityError(str(exc)) from None
            raise
        if wants_seq:
            row = raw.fetchone()
            seq_val = int(row[0]) if row is not None else 0
            return _PgCursorProxy(raw, rowcount_override=1, lastrowid_override=seq_val)
        return _PgCursorProxy(raw)

    def executescript(self, script: str) -> None:
        for stmt in script.split(";"):
            cleaned = stmt.strip()
            if not cleaned:
                continue
            self.execute(cleaned)

    def close(self) -> None:
        self._conn.close()


class _EmptyCursor:
    description: tuple[Any, ...] = ()
    rowcount: int = 0
    lastrowid: int = 0

    def fetchone(self) -> None:
        return None

    def fetchall(self) -> list[Any]:
        return []


def _connect_pg(dsn: str, conn: Any | None) -> _PgConnectionBridge:
    if conn is not None:
        return _PgConnectionBridge(conn)
    import psycopg

    return _PgConnectionBridge(psycopg.connect(dsn, autocommit=True))


class PostgresAdminStore(SqliteAdminStore):
    """PostgreSQL HA adapter implementing :class:`asac.ports.admin.AdminStore`."""

    def __init__(self, dsn: str, *, conn: Any | None = None) -> None:
        self._lock = threading.Lock()
        self._db: Any = _connect_pg(dsn, conn)
        with self._lock:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    subject TEXT PRIMARY KEY, name TEXT, claims TEXT, last_login TEXT);
                CREATE TABLE IF NOT EXISTS group_role_map (
                    claim TEXT, project_id TEXT, role TEXT,
                    PRIMARY KEY (claim, project_id, role));
                CREATE TABLE IF NOT EXISTS admin_audit (
                    seq BIGSERIAL PRIMARY KEY, at TEXT, actor TEXT,
                    action TEXT, detail TEXT);
                CREATE TABLE IF NOT EXISTS org_floors (
                    tenant_id TEXT PRIMARY KEY, floor_json TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS project_gate_profiles (
                    project_id TEXT PRIMARY KEY, profile_json TEXT NOT NULL);
                """
            )


class PostgresProductStore(SqliteProductStore):
    """PostgreSQL HA adapter for L5 multi-repo Products & Initiatives."""

    def __init__(self, dsn: str, *, conn: Any | None = None) -> None:
        from asac.engine.products import _SCHEMA as PRODUCT_SCHEMA

        self._lock = threading.RLock()
        self._db: Any = _connect_pg(dsn, conn)
        with self._lock:
            self._db.executescript(PRODUCT_SCHEMA)


class PostgresSddMemoryStore(SqliteSddMemoryStore):
    """PostgreSQL HA adapter for L9 Governed Memory & Conversational SDD Spec Studio."""

    def __init__(self, dsn: str, *, conn: Any | None = None) -> None:
        from asac.adapters.sdd_memory_sqlite import _SCHEMA as SDD_SCHEMA

        self._lock = threading.RLock()
        self._db: Any = _connect_pg(dsn, conn)
        with self._lock:
            self._db.executescript(SDD_SCHEMA)
            self._db.execute(
                "ALTER TABLE spec_questions ADD COLUMN IF NOT EXISTS message_seq INTEGER"
            )
            self._db.execute(
                "ALTER TABLE spec_questions ADD COLUMN IF NOT EXISTS escalated_by TEXT"
            )


__all__ = [
    "PostgresAdminStore",
    "PostgresProductStore",
    "PostgresSddMemoryStore",
    "translate_sql_for_postgres",
]
