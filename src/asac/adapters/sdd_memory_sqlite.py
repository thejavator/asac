"""SQLite persistence for L9 Governed Memory and SDD Spec Studio sessions (portal-admin.db).

Thread-safe (RLock, WAL mode). All writes are explicit and audited by the portal API.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

MemoryStatus = Literal["pending", "approved", "dismissed"]
MemoryScope = Literal["project", "org"]
SpecStatus = Literal["grilling", "needs_dev", "ready", "in_run", "archived"]
QuestionStatus = Literal["open", "escalated", "resolved"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_proposals (
    memory_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT 'project',
    category TEXT NOT NULL DEFAULT 'convention',
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    source_run_id TEXT,
    source_step TEXT,
    source_sha TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    decided_by TEXT,
    decided_at TEXT,
    review_due_at TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS spec_sessions (
    spec_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_ref TEXT,
    title TEXT NOT NULL,
    spec_level INTEGER NOT NULL DEFAULT 3,
    active_skills_json TEXT NOT NULL DEFAULT '["grill-me","write-a-prd","vertical-slice"]',
    status TEXT NOT NULL DEFAULT 'grilling',
    spec_sha256 TEXT,
    intent_md TEXT NOT NULL DEFAULT '',
    spec_md TEXT NOT NULL DEFAULT '',
    plan_md TEXT NOT NULL DEFAULT '',
    run_id TEXT,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS spec_messages (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    spec_id TEXT NOT NULL REFERENCES spec_sessions(spec_id),
    author TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS spec_questions (
    question_id TEXT PRIMARY KEY,
    spec_id TEXT NOT NULL REFERENCES spec_sessions(spec_id),
    code TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    owner_role TEXT NOT NULL,
    recommendation TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    decision TEXT,
    decided_by TEXT,
    decided_at TEXT,
    message_seq INTEGER,
    escalated_by TEXT
);
"""


@dataclass(frozen=True)
class MemoryProposal:
    memory_id: str
    project_id: str
    scope: MemoryScope
    category: str
    title: str
    body: str
    source_run_id: str | None
    source_step: str | None
    source_sha: str | None
    status: MemoryStatus
    decided_by: str | None
    decided_at: str | None
    review_due_at: str | None
    created_at: str


@dataclass(frozen=True)
class SpecMessage:
    seq: int
    spec_id: str
    author: str
    role: str
    content: str
    at: str


@dataclass(frozen=True)
class SpecQuestion:
    question_id: str
    spec_id: str
    code: str
    title: str
    body: str
    owner_role: str
    recommendation: str
    status: QuestionStatus
    decision: str | None
    decided_by: str | None
    decided_at: str | None
    message_seq: int | None = None
    escalated_by: str | None = None


@dataclass(frozen=True)
class EscalatedQuestion:
    question: SpecQuestion
    project_id: str
    spec_title: str
    updated_at: str


@dataclass(frozen=True)
class SpecSession:
    spec_id: str
    project_id: str
    source_ref: str | None
    title: str
    spec_level: int
    active_skills: tuple[str, ...]
    status: SpecStatus
    spec_sha256: str | None
    intent_md: str
    spec_md: str
    plan_md: str
    run_id: str | None
    cost_usd: float
    created_by: str
    created_at: str
    updated_at: str


def _spec_digest(intent_md: str, spec_md: str, plan_md: str) -> str:
    payload = f"{intent_md}\n---\n{spec_md}\n---\n{plan_md}".encode()
    return f"sha256:{hashlib.sha256(payload).hexdigest()}"


class SqliteSddMemoryStore:
    """Unified thread-safe SQLite store for L9 Memory proposals and SDD Spec Studio sessions."""

    def __init__(self, path: Path | str) -> None:
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        with self._lock:
            self._db.executescript(_SCHEMA)
            cols = {
                str(r["name"])
                for r in self._db.execute("PRAGMA table_info(spec_questions)").fetchall()
            }
            if "message_seq" not in cols:
                self._db.execute("ALTER TABLE spec_questions ADD COLUMN message_seq INTEGER")
            if "escalated_by" not in cols:
                self._db.execute("ALTER TABLE spec_questions ADD COLUMN escalated_by TEXT")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # -- L9 Memory Governance ----------------------------------------------------------------

    def _memory_row(self, r: sqlite3.Row) -> MemoryProposal:
        return MemoryProposal(
            memory_id=str(r["memory_id"]),
            project_id=str(r["project_id"]),
            scope=r["scope"],
            category=str(r["category"]),
            title=str(r["title"]),
            body=str(r["body"]),
            source_run_id=r["source_run_id"],
            source_step=r["source_step"],
            source_sha=r["source_sha"],
            status=r["status"],
            decided_by=r["decided_by"],
            decided_at=r["decided_at"],
            review_due_at=r["review_due_at"],
            created_at=str(r["created_at"]),
        )

    def propose_memory(
        self,
        *,
        project_id: str,
        title: str,
        body: str,
        at: str,
        scope: MemoryScope = "project",
        category: str = "convention",
        source_run_id: str | None = None,
        source_step: str | None = None,
        source_sha: str | None = None,
        review_due_at: str | None = None,
    ) -> MemoryProposal:
        mid = f"mem_{uuid.uuid4().hex[:10]}"
        with self._lock:
            self._db.execute(
                "INSERT INTO memory_proposals "
                "(memory_id, project_id, scope, category, title, body, source_run_id, "
                "source_step, source_sha, status, review_due_at, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
                (
                    mid,
                    project_id,
                    scope,
                    category,
                    title,
                    body,
                    source_run_id,
                    source_step,
                    source_sha,
                    review_due_at,
                    at,
                ),
            )
            row = self._db.execute(
                "SELECT * FROM memory_proposals WHERE memory_id = ?", (mid,)
            ).fetchone()
        assert row is not None
        return self._memory_row(row)

    def get_memory(self, memory_id: str) -> MemoryProposal | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM memory_proposals WHERE memory_id = ?", (memory_id,)
            ).fetchone()
        return None if row is None else self._memory_row(row)

    def list_memory(
        self,
        *,
        project_id: str | None = None,
        status: MemoryStatus | None = None,
    ) -> list[MemoryProposal]:
        clauses: list[str] = []
        args: list[str] = []
        if project_id is not None:
            clauses.append("(project_id = ? OR scope = 'org')")
            args.append(project_id)
        if status is not None:
            clauses.append("status = ?")
            args.append(status)
        where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
        with self._lock:
            rows = self._db.execute(
                f"SELECT * FROM memory_proposals {where}ORDER BY created_at DESC, memory_id DESC",
                tuple(args),
            ).fetchall()
        return [self._memory_row(r) for r in rows]

    def decide_memory(
        self, memory_id: str, status: Literal["approved", "dismissed"], decided_by: str, at: str
    ) -> MemoryProposal | None:
        with self._lock:
            cur = self._db.execute(
                "UPDATE memory_proposals SET status = ?, decided_by = ?, decided_at = ? "
                "WHERE memory_id = ?",
                (status, decided_by, at, memory_id),
            )
            if cur.rowcount != 1:
                return None
            row = self._db.execute(
                "SELECT * FROM memory_proposals WHERE memory_id = ?", (memory_id,)
            ).fetchone()
        return None if row is None else self._memory_row(row)

    # -- SDD Spec Studio Sessions ------------------------------------------------------------

    def _session_row(self, r: sqlite3.Row) -> SpecSession:
        return SpecSession(
            spec_id=str(r["spec_id"]),
            project_id=str(r["project_id"]),
            source_ref=r["source_ref"],
            title=str(r["title"]),
            spec_level=int(r["spec_level"]),
            active_skills=tuple(json.loads(str(r["active_skills_json"]))),
            status=r["status"],
            spec_sha256=r["spec_sha256"],
            intent_md=str(r["intent_md"]),
            spec_md=str(r["spec_md"]),
            plan_md=str(r["plan_md"]),
            run_id=r["run_id"],
            cost_usd=float(r["cost_usd"]),
            created_by=str(r["created_by"]),
            created_at=str(r["created_at"]),
            updated_at=str(r["updated_at"]),
        )

    def _question_row(self, r: sqlite3.Row) -> SpecQuestion:
        keys = r.keys()
        mseq = r["message_seq"] if "message_seq" in keys else None
        esc_by = r["escalated_by"] if "escalated_by" in keys else None
        return SpecQuestion(
            question_id=str(r["question_id"]),
            spec_id=str(r["spec_id"]),
            code=str(r["code"]),
            title=str(r["title"]),
            body=str(r["body"]),
            owner_role=str(r["owner_role"]),
            recommendation=str(r["recommendation"]),
            status=r["status"],
            decision=r["decision"],
            decided_by=r["decided_by"],
            decided_at=r["decided_at"],
            message_seq=int(mseq) if mseq is not None else None,
            escalated_by=str(esc_by) if esc_by else None,
        )

    def create_spec(
        self,
        *,
        project_id: str,
        title: str,
        request_text: str,
        created_by: str,
        at: str,
        source_ref: str | None = None,
        spec_level: int = 3,
        active_skills: tuple[str, ...] = ("grill-me", "write-a-prd", "vertical-slice"),
        seed_defaults: bool = True,
    ) -> SpecSession:
        sid = f"spec_{uuid.uuid4().hex[:8]}"
        intent_md = (
            f"# Intent: {title}\n\n"
            f"## Goal\n{request_text.strip()}\n\n"
            "## Non-Goals\n- Changes outside the requested vertical slice.\n"
        )
        spec_md = (
            f"# {title}\n\n"
            f"{request_text.strip()}\n\n"
            "## Acceptance criteria\n"
            "- Pending resolution of open grill-me questions.\n\n"
            "## Flagged concerns\n"
            "- Initial analysis in progress.\n"
        )
        plan_md = (
            f"# Vertical Plan: {title}\n\n"
            "1. Lock failing acceptance tests matching `SPEC.md` (`specLevel: 3`).\n"
            "2. Implement minimal vertical slice.\n"
            "3. Verify full test suite & independent readonly review.\n"
        )
        with self._lock:
            self._db.execute(
                "INSERT INTO spec_sessions "
                "(spec_id, project_id, source_ref, title, spec_level, active_skills_json, "
                "status, intent_md, spec_md, plan_md, created_by, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'grilling', ?, ?, ?, ?, ?, ?)",
                (
                    sid,
                    project_id,
                    source_ref,
                    title,
                    spec_level,
                    json.dumps(list(active_skills)),
                    intent_md,
                    spec_md,
                    plan_md,
                    created_by,
                    at,
                    at,
                ),
            )
            self._db.execute(
                "INSERT INTO spec_messages (spec_id, author, role, content, at) "
                "VALUES (?, ?, 'user', ?, ?)",
                (sid, created_by, request_text.strip(), at),
            )
            if seed_defaults:
                cur_msg = self._db.execute(
                    "INSERT INTO spec_messages (spec_id, author, role, content, at) "
                    "VALUES (?, 'SDD Analyst (readonly)', 'agent', ?, ?)",
                    (
                        sid,
                        "Round 1 ready. I drafted `INTENT.md`, `SPEC.md`, and `PLAN.md`. "
                        "Resolve Q1 (business) and Q2 (technical) to freeze the spec digest.",
                        at,
                    ),
                )
                msg_seq = cur_msg.lastrowid
                q1_id = f"{sid}_q1"
                q2_id = f"{sid}_q2"
                self._db.execute(
                    "INSERT INTO spec_questions "
                    "(question_id, spec_id, code, title, body, owner_role, recommendation, "
                    "status, message_seq) VALUES (?, ?, 'Q1', ?, ?, 'product_owner', ?, 'open', ?)",
                    (
                        q1_id,
                        sid,
                        "Business acceptance criteria & edge cases",
                        f"Confirm expected nominal and invalid-input behavior for '{title}'.",
                        "Reject invalid inputs with explicit validation errors; "
                        "preserve existing API.",
                        msg_seq,
                    ),
                )
                self._db.execute(
                    "INSERT INTO spec_questions "
                    "(question_id, spec_id, code, title, body, owner_role, recommendation, "
                    "status, message_seq) VALUES (?, ?, 'Q2', ?, ?, 'tech_lead', ?, 'open', ?)",
                    (
                        q2_id,
                        sid,
                        "Technical design & test contract",
                        "Confirm module boundaries, backwards compatibility, "
                        "and required unit tests.",
                        "Keep changes isolated to the vertical slice with full unit test coverage.",
                        msg_seq,
                    ),
                )
            row = self._db.execute(
                "SELECT * FROM spec_sessions WHERE spec_id = ?", (sid,)
            ).fetchone()
        assert row is not None
        return self._session_row(row)

    def list_specs(self, project_id: str | None = None) -> list[SpecSession]:
        with self._lock:
            if project_id is None:
                rows = self._db.execute(
                    "SELECT * FROM spec_sessions "
                    "ORDER BY updated_at DESC, created_at DESC, spec_id DESC"
                ).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT * FROM spec_sessions WHERE project_id = ? "
                    "ORDER BY updated_at DESC, created_at DESC, spec_id DESC",
                    (project_id,),
                ).fetchall()
        return [self._session_row(r) for r in rows]

    def get_spec(
        self, spec_id: str
    ) -> tuple[SpecSession, list[SpecMessage], list[SpecQuestion]] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM spec_sessions WHERE spec_id = ?", (spec_id,)
            ).fetchone()
            if row is None:
                return None
            msgs = [
                SpecMessage(
                    seq=int(m["seq"]),
                    spec_id=str(m["spec_id"]),
                    author=str(m["author"]),
                    role=str(m["role"]),
                    content=str(m["content"]),
                    at=str(m["at"]),
                )
                for m in self._db.execute(
                    "SELECT * FROM spec_messages WHERE spec_id = ? ORDER BY seq", (spec_id,)
                ).fetchall()
            ]
            qs = [
                self._question_row(q)
                for q in self._db.execute(
                    "SELECT * FROM spec_questions WHERE spec_id = ? "
                    "ORDER BY COALESCE(message_seq, 0) ASC, code ASC, question_id ASC",
                    (spec_id,),
                ).fetchall()
            ]
        return self._session_row(row), msgs, qs

    def add_spec_message(
        self,
        spec_id: str,
        *,
        author: str,
        role: str,
        content: str,
        at: str,
        spec_md: str | None = None,
        intent_md: str | None = None,
        plan_md: str | None = None,
    ) -> SpecSession | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM spec_sessions WHERE spec_id = ?", (spec_id,)
            ).fetchone()
            if row is None:
                return None
            self._db.execute(
                "INSERT INTO spec_messages (spec_id, author, role, content, at) "
                "VALUES (?, ?, ?, ?, ?)",
                (spec_id, author, role, content.strip(), at),
            )
            new_intent = intent_md if intent_md is not None else str(row["intent_md"])
            new_spec = spec_md if spec_md is not None else str(row["spec_md"])
            new_plan = plan_md if plan_md is not None else str(row["plan_md"])
            digest = (
                _spec_digest(new_intent, new_spec, new_plan)
                if row["status"] == "ready"
                else row["spec_sha256"]
            )
            self._db.execute(
                "UPDATE spec_sessions SET intent_md=?, spec_md=?, plan_md=?, "
                "spec_sha256=?, updated_at=? WHERE spec_id=?",
                (new_intent, new_spec, new_plan, digest, at, spec_id),
            )
            updated = self._db.execute(
                "SELECT * FROM spec_sessions WHERE spec_id = ?", (spec_id,)
            ).fetchone()
        assert updated is not None
        return self._session_row(updated)

    def _recompute_spec_status(
        self, spec_id: str, at: str, *, rebuild_spec_md: bool = True
    ) -> SpecSession:
        row = self._db.execute(
            "SELECT * FROM spec_sessions WHERE spec_id = ?", (spec_id,)
        ).fetchone()
        assert row is not None
        qs = self._db.execute(
            "SELECT * FROM spec_questions WHERE spec_id = ? "
            "ORDER BY COALESCE(message_seq, 0) ASC, code ASC, question_id ASC",
            (spec_id,),
        ).fetchall()
        statuses = [str(q["status"]) for q in qs]
        if row["status"] == "in_run":
            next_status: SpecStatus = "in_run"
        elif any(s == "escalated" for s in statuses):
            next_status = "needs_dev"
        elif qs and all(s == "resolved" for s in statuses):
            next_status = "ready"
        else:
            next_status = "grilling"

        if rebuild_spec_md:
            # Refresh SPEC.md acceptance criteria & concerns from resolved questions
            resolved_lines = [
                f"- **{q['code']} ({q['title']}):** {q['decision']} *(signed by {q['decided_by']})*"
                for q in qs
                if q["status"] == "resolved"
            ]
            open_lines = [
                f"- **{q['code']} ({q['owner_role']}):** {q['title']} [{q['status']}]"
                for q in qs
                if q["status"] != "resolved"
            ]
            spec_md = (
                f"# {row['title']}\n\n"
                "## Acceptance criteria\n"
                + (
                    "\n".join(resolved_lines)
                    if resolved_lines
                    else "- Pending decision resolution."
                )
                + "\n\n## Flagged concerns\n"
                + ("\n".join(open_lines) if open_lines else "- None (all branches resolved).")
                + "\n"
            )
        else:
            spec_md = str(row["spec_md"])
        digest = (
            _spec_digest(str(row["intent_md"]), spec_md, str(row["plan_md"]))
            if next_status in ("ready", "in_run")
            else None
        )
        self._db.execute(
            "UPDATE spec_sessions SET status=?, spec_md=?, spec_sha256=?, updated_at=? "
            "WHERE spec_id=?",
            (next_status, spec_md, digest, at, spec_id),
        )
        updated = self._db.execute(
            "SELECT * FROM spec_sessions WHERE spec_id = ?", (spec_id,)
        ).fetchone()
        assert updated is not None
        return self._session_row(updated)

    def apply_grill_turn(
        self,
        spec_id: str,
        *,
        author: str,
        reply: str,
        questions: tuple[tuple[str, str, str, str, str], ...],
        at: str,
        intent_md: str | None = None,
        spec_md: str | None = None,
        plan_md: str | None = None,
        cost_usd: float = 0.0,
        resolved_questions: tuple[tuple[str, str], ...] = (),
        resolved_by: str | None = None,
        resolver_roles: frozenset[str] = frozenset(),
    ) -> SpecSession | None:
        """Persist one AI grill-me analyst turn (reply, inline questions, auto-resolutions)."""
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM spec_sessions WHERE spec_id = ?", (spec_id,)
            ).fetchone()
            if row is None:
                return None

            # Apply natural chat resolutions attributed to the human message author (D3 + D4 RBAC)
            any_resolved = False
            if resolved_questions and resolved_by:
                for code, decision in resolved_questions:
                    qrow = self._db.execute(
                        "SELECT * FROM spec_questions WHERE spec_id = ? AND UPPER(code) = UPPER(?)",
                        (spec_id, code.strip()),
                    ).fetchone()
                    if qrow is None or str(qrow["status"]) == "resolved":
                        continue
                    if str(qrow["status"]) == "escalated" and not (
                        resolver_roles & {str(qrow["owner_role"]), "admin", "owner"}
                    ):
                        continue
                    self._db.execute(
                        "UPDATE spec_questions SET status='resolved', decision=?, decided_by=?, "
                        "decided_at=? WHERE question_id=?",
                        (decision.strip(), resolved_by, at, qrow["question_id"]),
                    )
                    self._db.execute(
                        "INSERT INTO spec_messages (spec_id, author, role, content, at) "
                        "VALUES (?, ?, 'decision', ?, ?)",
                        (spec_id, resolved_by, f"Resolved {qrow['code']}: {decision.strip()}", at),
                    )
                    any_resolved = True

            cur_msg = self._db.execute(
                "INSERT INTO spec_messages (spec_id, author, role, content, at) "
                "VALUES (?, ?, 'agent', ?, ?)",
                (spec_id, author, reply.strip(), at),
            )
            msg_seq = cur_msg.lastrowid
            for code, title, body, owner_role, recommendation in questions:
                qid = f"{spec_id}_{code.lower()}_{uuid.uuid4().hex[:4]}"
                self._db.execute(
                    "INSERT INTO spec_questions "
                    "(question_id, spec_id, code, title, body, owner_role, recommendation, "
                    "status, message_seq) VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?)",
                    (qid, spec_id, code, title, body, owner_role, recommendation, msg_seq),
                )
            new_intent = intent_md if intent_md is not None else str(row["intent_md"])
            new_spec = spec_md if spec_md is not None else str(row["spec_md"])
            new_plan = plan_md if plan_md is not None else str(row["plan_md"])
            new_cost = round(float(row["cost_usd"]) + max(0.0, float(cost_usd)), 6)
            self._db.execute(
                "UPDATE spec_sessions SET intent_md=?, spec_md=?, plan_md=?, "
                "cost_usd=?, updated_at=? WHERE spec_id=?",
                (new_intent, new_spec, new_plan, new_cost, at, spec_id),
            )
            return self._recompute_spec_status(
                spec_id, at, rebuild_spec_md=(spec_md is None and (bool(questions) or any_resolved))
            )

    def get_question(self, spec_id: str, question_id: str) -> SpecQuestion | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM spec_questions WHERE spec_id = ? AND question_id = ?",
                (spec_id, question_id),
            ).fetchone()
        return None if row is None else self._question_row(row)

    def list_escalated_questions(
        self, project_ids: set[str] | None = None
    ) -> list[EscalatedQuestion]:
        with self._lock:
            rows = self._db.execute(
                "SELECT q.*, s.project_id AS s_project_id, s.title AS s_title, "
                "s.updated_at AS s_updated_at "
                "FROM spec_questions q "
                "JOIN spec_sessions s ON s.spec_id = q.spec_id "
                "WHERE q.status = 'escalated' AND s.status != 'archived' "
                "ORDER BY s.updated_at ASC, COALESCE(q.message_seq, 0) ASC, "
                "q.code ASC, q.question_id ASC"
            ).fetchall()
        out: list[EscalatedQuestion] = []
        for r in rows:
            pid = str(r["s_project_id"])
            if project_ids is not None and pid not in project_ids:
                continue
            out.append(
                EscalatedQuestion(
                    question=self._question_row(r),
                    project_id=pid,
                    spec_title=str(r["s_title"]),
                    updated_at=str(r["s_updated_at"]),
                )
            )
        return out

    def resolve_question(
        self, spec_id: str, question_id: str, decision: str, decided_by: str, at: str
    ) -> SpecSession | None:
        with self._lock:
            cur = self._db.execute(
                "UPDATE spec_questions SET status='resolved', decision=?, decided_by=?, "
                "decided_at=? WHERE spec_id=? AND question_id=?",
                (decision.strip(), decided_by, at, spec_id, question_id),
            )
            if cur.rowcount != 1:
                return None
            q = self._db.execute(
                "SELECT code FROM spec_questions WHERE question_id=?", (question_id,)
            ).fetchone()
            code = str(q["code"]) if q else question_id
            self._db.execute(
                "INSERT INTO spec_messages (spec_id, author, role, content, at) "
                "VALUES (?, ?, 'decision', ?, ?)",
                (spec_id, decided_by, f"Resolved {code}: {decision.strip()}", at),
            )
            return self._recompute_spec_status(spec_id, at)

    def escalate_question(
        self, spec_id: str, question_id: str, target_role: str, by: str, at: str
    ) -> SpecSession | None:
        with self._lock:
            cur = self._db.execute(
                "UPDATE spec_questions SET status='escalated', owner_role=?, escalated_by=? "
                "WHERE spec_id=? AND question_id=?",
                (target_role, by, spec_id, question_id),
            )
            if cur.rowcount != 1:
                return None
            q = self._db.execute(
                "SELECT code, title FROM spec_questions WHERE question_id=?", (question_id,)
            ).fetchone()
            code = str(q["code"]) if q else question_id
            self._db.execute(
                "INSERT INTO spec_messages (spec_id, author, role, content, at) "
                "VALUES (?, ?, 'escalation', ?, ?)",
                (spec_id, by, f"Escalated {code} to {target_role} (visible in Inbox).", at),
            )
            return self._recompute_spec_status(spec_id, at)

    def reopen_question(
        self, spec_id: str, question_id: str, by: str, at: str
    ) -> SpecSession | None:
        """Reopen a resolved question for challenge, invalidating spec_sha256 (D5)."""
        with self._lock:
            srow = self._db.execute(
                "SELECT status FROM spec_sessions WHERE spec_id = ?", (spec_id,)
            ).fetchone()
            if srow is None:
                return None
            if str(srow["status"]) == "in_run":
                raise ValueError("cannot reopen a question once the spec is in_run")
            cur = self._db.execute(
                "UPDATE spec_questions SET status='open', decision=NULL, decided_by=NULL, "
                "decided_at=NULL, escalated_by=NULL WHERE spec_id=? AND question_id=?",
                (spec_id, question_id),
            )
            if cur.rowcount != 1:
                return None
            q = self._db.execute(
                "SELECT code FROM spec_questions WHERE question_id=?", (question_id,)
            ).fetchone()
            code = str(q["code"]) if q else question_id
            self._db.execute(
                "INSERT INTO spec_messages (spec_id, author, role, content, at) "
                "VALUES (?, ?, 'reopen', ?, ?)",
                (spec_id, by, f"Reopened {code} for challenge (spec digest invalidated).", at),
            )
            return self._recompute_spec_status(spec_id, at)

    def update_documents(
        self,
        spec_id: str,
        *,
        by: str,
        at: str,
        intent_md: str | None = None,
        spec_md: str | None = None,
        plan_md: str | None = None,
    ) -> SpecSession | None:
        """Directly edit INTENT.md / SPEC.md / PLAN.md and recompute spec_sha256 if ready (D5)."""
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM spec_sessions WHERE spec_id = ?", (spec_id,)
            ).fetchone()
            if row is None:
                return None
            if str(row["status"]) == "in_run":
                raise ValueError("cannot edit documents once the spec is in_run")
            new_intent = intent_md if intent_md is not None else str(row["intent_md"])
            new_spec = spec_md if spec_md is not None else str(row["spec_md"])
            new_plan = plan_md if plan_md is not None else str(row["plan_md"])
            changed_docs = [
                label
                for label, val in (
                    ("INTENT.md", intent_md),
                    ("SPEC.md", spec_md),
                    ("PLAN.md", plan_md),
                )
                if val is not None
            ]
            digest = (
                _spec_digest(new_intent, new_spec, new_plan)
                if str(row["status"]) == "ready"
                else None
            )
            self._db.execute(
                "UPDATE spec_sessions SET intent_md=?, spec_md=?, plan_md=?, "
                "spec_sha256=?, updated_at=? WHERE spec_id=?",
                (new_intent, new_spec, new_plan, digest, at, spec_id),
            )
            if changed_docs:
                self._db.execute(
                    "INSERT INTO spec_messages (spec_id, author, role, content, at) "
                    "VALUES (?, ?, 'edit', ?, ?)",
                    (spec_id, by, f"Edited {', '.join(changed_docs)} directly.", at),
                )
            updated = self._db.execute(
                "SELECT * FROM spec_sessions WHERE spec_id = ?", (spec_id,)
            ).fetchone()
        assert updated is not None
        return self._session_row(updated)

    def mark_spec_launched(self, spec_id: str, run_id: str, at: str) -> SpecSession | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM spec_sessions WHERE spec_id = ?", (spec_id,)
            ).fetchone()
            if row is None:
                return None
            digest = row["spec_sha256"] or _spec_digest(
                str(row["intent_md"]), str(row["spec_md"]), str(row["plan_md"])
            )
            self._db.execute(
                "UPDATE spec_sessions SET status='in_run', run_id=?, spec_sha256=?, updated_at=? "
                "WHERE spec_id=?",
                (run_id, digest, at, spec_id),
            )
            updated = self._db.execute(
                "SELECT * FROM spec_sessions WHERE spec_id = ?", (spec_id,)
            ).fetchone()
        assert updated is not None
        return self._session_row(updated)


__all__ = [
    "EscalatedQuestion",
    "MemoryProposal",
    "SpecMessage",
    "SpecQuestion",
    "SpecSession",
    "SqliteSddMemoryStore",
]
