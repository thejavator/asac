"""L5 Multi-repository Products & Initiatives engine (wave planner, merge_after lock, drift check).

Each repository keeps its own independent ``asac.yaml``; cross-repo topology lives at the
``Product`` level (stored canonically in the control plane with optional GitOps YAML export/sync).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml

SourceMode = Literal["portal", "gitops"]
InitiativeStatus = Literal["active", "drifted", "completed", "blocked"]
ChildStatus = Literal["pending", "running", "pr_open", "merged", "drifted", "failed"]


class ProductError(Exception):
    """Invalid product graph, cycle, missing entity, or merge-order violation."""


@dataclass(frozen=True)
class ProductRepo:
    project_id: str
    publishes: tuple[str, ...] = ()
    consumes: tuple[str, ...] = ()
    merge_after: tuple[str, ...] = ()


@dataclass(frozen=True)
class Product:
    id: str
    name: str
    description: str
    repos: tuple[ProductRepo, ...]
    source_mode: SourceMode = "portal"
    gitops_repo_url: str | None = None
    gitops_path: str | None = None
    created_at: str = ""


@dataclass(frozen=True)
class InitiativeChild:
    initiative_id: str
    project_id: str
    run_id: str
    wave: int
    status: ChildStatus
    pr_url: str | None
    merged_sha: str | None
    contract_digest_used: str


@dataclass(frozen=True)
class Initiative:
    initiative_id: str
    product_id: str
    title: str
    request_sha256: str
    contract_digest: str
    status: InitiativeStatus
    created_by: str
    created_at: str
    children: tuple[InitiativeChild, ...] = ()


def compute_waves(repos: tuple[ProductRepo, ...]) -> dict[str, int]:
    """Topological wave assignment from ``merge_after`` and contract producer->consumer edges.

    Wave 0 runs first (contract producers / independent repos); dependent repos sit in wave
    ``1 + max(dep wave)``. Raises :class:`ProductError` on cycles or unknown references.
    """
    ids = {r.project_id for r in repos}
    publishers: dict[str, set[str]] = {}
    for r in repos:
        for contract in r.publishes:
            publishers.setdefault(contract, set()).add(r.project_id)

    deps: dict[str, set[str]] = {r.project_id: set() for r in repos}
    for r in repos:
        for dep in r.merge_after:
            if dep not in ids:
                raise ProductError(f"merge_after references unknown project '{dep}'")
            if dep == r.project_id:
                raise ProductError(f"project '{dep}' cannot merge_after itself")
            deps[r.project_id].add(dep)
        for contract in r.consumes:
            for pub in publishers.get(contract, ()):
                if pub != r.project_id:
                    deps[r.project_id].add(pub)

    waves: dict[str, int] = {}
    remaining = set(ids)
    wave = 0
    while remaining:
        ready = sorted(pid for pid in remaining if deps[pid].issubset(waves))
        if not ready:
            raise ProductError(
                f"cyclic dependency in product graph involving: {', '.join(sorted(remaining))}"
            )
        for pid in ready:
            waves[pid] = wave
            remaining.remove(pid)
        wave += 1
    return waves


def check_merge_allowed(
    product: Product, initiative: Initiative, project_id: str
) -> tuple[bool, list[str]]:
    """Verify L5 merge-order lock and contract digest parity before merging a child PR."""
    repo_map = {r.project_id: r for r in product.repos}
    child_map = {c.project_id: c for c in initiative.children}
    if project_id not in child_map:
        return False, [
            f"project '{project_id}' is not part of initiative '{initiative.initiative_id}'"
        ]
    child = child_map[project_id]
    reasons: list[str] = []
    if child.contract_digest_used != initiative.contract_digest:
        reasons.append(
            f"contract.drifted: child used {child.contract_digest_used[:16]} "
            f"but initiative contract is {initiative.contract_digest[:16]}"
        )
    repo = repo_map.get(project_id)
    if repo is not None:
        for dep in repo.merge_after:
            dep_child = child_map.get(dep)
            if dep_child is None or dep_child.status != "merged" or not dep_child.merged_sha:
                reasons.append(f"merge_after lock: waiting for '{dep}' to merge first")
    return (len(reasons) == 0), reasons


def export_product_yaml(product: Product) -> str:
    """Export a ``Product`` definition to GitOps-compatible YAML."""
    data: dict[str, Any] = {
        "asacProduct": "0.1",
        "id": product.id,
        "name": product.name,
        "description": product.description,
        "sourceMode": product.source_mode,
        "repositories": [
            {
                "project": r.project_id,
                "publishes": list(r.publishes),
                "consumes": list(r.consumes),
                "mergeAfter": list(r.merge_after),
            }
            for r in product.repos
        ],
    }
    return yaml.safe_dump(data, sort_keys=False)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    repos_json TEXT NOT NULL DEFAULT '[]',
    source_mode TEXT NOT NULL DEFAULT 'portal',
    gitops_repo_url TEXT,
    gitops_path TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS initiatives (
    initiative_id TEXT PRIMARY KEY,
    product_id TEXT NOT NULL REFERENCES products(id),
    title TEXT NOT NULL,
    request_sha256 TEXT NOT NULL,
    contract_digest TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS initiative_children (
    initiative_id TEXT NOT NULL REFERENCES initiatives(initiative_id),
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    wave INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    pr_url TEXT,
    merged_sha TEXT,
    contract_digest_used TEXT NOT NULL,
    PRIMARY KEY (initiative_id, project_id)
);
"""


class SqliteProductStore:
    """Thread-safe SQLite store for L5 Products and multi-repo Initiatives."""

    def __init__(self, path: Path | str) -> None:
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        with self._lock:
            self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _product_row(self, r: sqlite3.Row) -> Product:
        raw_repos = json.loads(str(r["repos_json"]))
        repos = tuple(
            ProductRepo(
                project_id=str(item["project_id"]),
                publishes=tuple(item.get("publishes") or ()),
                consumes=tuple(item.get("consumes") or ()),
                merge_after=tuple(item.get("merge_after") or ()),
            )
            for item in raw_repos
        )
        return Product(
            id=str(r["id"]),
            name=str(r["name"]),
            description=str(r["description"]),
            repos=repos,
            source_mode=r["source_mode"],
            gitops_repo_url=r["gitops_repo_url"],
            gitops_path=r["gitops_path"],
            created_at=str(r["created_at"]),
        )

    def _serialize_repos(self, repos: tuple[ProductRepo, ...]) -> str:
        return json.dumps(
            [
                {
                    "project_id": r.project_id,
                    "publishes": list(r.publishes),
                    "consumes": list(r.consumes),
                    "merge_after": list(r.merge_after),
                }
                for r in repos
            ]
        )

    def create_product(self, product: Product, at: str) -> Product:
        compute_waves(product.repos)  # validates acyclic topology
        with self._lock:
            try:
                self._db.execute(
                    "INSERT INTO products (id, name, description, repos_json, source_mode, "
                    "gitops_repo_url, gitops_path, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        product.id,
                        product.name,
                        product.description,
                        self._serialize_repos(product.repos),
                        product.source_mode,
                        product.gitops_repo_url,
                        product.gitops_path,
                        at,
                    ),
                )
            except sqlite3.IntegrityError:
                raise ProductError(f"product '{product.id}' already exists") from None
            row = self._db.execute("SELECT * FROM products WHERE id = ?", (product.id,)).fetchone()
        assert row is not None
        return self._product_row(row)

    def update_graph(self, product_id: str, repos: tuple[ProductRepo, ...]) -> Product:
        compute_waves(repos)
        with self._lock:
            cur = self._db.execute(
                "UPDATE products SET repos_json = ? WHERE id = ?",
                (self._serialize_repos(repos), product_id),
            )
            if cur.rowcount != 1:
                raise ProductError(f"unknown product '{product_id}'")
            row = self._db.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        assert row is not None
        return self._product_row(row)

    def get_product(self, product_id: str) -> Product | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        return None if row is None else self._product_row(row)

    def list_products(self) -> list[Product]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM products ORDER BY created_at DESC, id DESC"
            ).fetchall()
        return [self._product_row(r) for r in rows]

    def _load_initiative(self, row: sqlite3.Row) -> Initiative:
        iid = str(row["initiative_id"])
        children = tuple(
            InitiativeChild(
                initiative_id=iid,
                project_id=str(c["project_id"]),
                run_id=str(c["run_id"]),
                wave=int(c["wave"]),
                status=c["status"],
                pr_url=c["pr_url"],
                merged_sha=c["merged_sha"],
                contract_digest_used=str(c["contract_digest_used"]),
            )
            for c in self._db.execute(
                "SELECT * FROM initiative_children WHERE initiative_id = ? "
                "ORDER BY wave, project_id",
                (iid,),
            ).fetchall()
        )
        return Initiative(
            initiative_id=iid,
            product_id=str(row["product_id"]),
            title=str(row["title"]),
            request_sha256=str(row["request_sha256"]),
            contract_digest=str(row["contract_digest"]),
            status=row["status"],
            created_by=str(row["created_by"]),
            created_at=str(row["created_at"]),
            children=children,
        )

    def create_initiative(
        self,
        *,
        product_id: str,
        title: str,
        request_text: str,
        created_by: str,
        at: str,
        contract_text: str = "",
    ) -> Initiative:
        prod = self.get_product(product_id)
        if prod is None:
            raise ProductError(f"unknown product '{product_id}'")
        if not prod.repos:
            raise ProductError(f"product '{product_id}' has no repositories configured")
        waves = compute_waves(prod.repos)
        iid = f"init_{uuid.uuid4().hex[:8]}"
        req_sha = f"sha256:{hashlib.sha256(request_text.encode()).hexdigest()}"
        contract_src = contract_text or request_text
        contract_sha = f"sha256:{hashlib.sha256(contract_src.encode()).hexdigest()}"

        with self._lock:
            self._db.execute(
                "INSERT INTO initiatives "
                "(initiative_id, product_id, title, request_sha256, contract_digest, "
                "status, created_by, created_at) VALUES (?, ?, ?, ?, ?, 'active', ?, ?)",
                (iid, product_id, title, req_sha, contract_sha, created_by, at),
            )
            for r in prod.repos:
                run_id = f"run_{iid}_{r.project_id}"
                self._db.execute(
                    "INSERT INTO initiative_children "
                    "(initiative_id, project_id, run_id, wave, status, contract_digest_used) "
                    "VALUES (?, ?, ?, ?, 'running', ?)",
                    (iid, r.project_id, run_id, waves[r.project_id], contract_sha),
                )
            row = self._db.execute(
                "SELECT * FROM initiatives WHERE initiative_id = ?", (iid,)
            ).fetchone()
            assert row is not None
            return self._load_initiative(row)

    def get_initiative(self, initiative_id: str) -> Initiative | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM initiatives WHERE initiative_id = ?", (initiative_id,)
            ).fetchone()
            return None if row is None else self._load_initiative(row)

    def list_initiatives(self, product_id: str) -> list[Initiative]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM initiatives WHERE product_id = ? "
                "ORDER BY created_at DESC, initiative_id DESC",
                (product_id,),
            ).fetchall()
            return [self._load_initiative(r) for r in rows]

    def update_contract(self, initiative_id: str, new_contract_text: str) -> Initiative:
        """Update the initiative contract digest and flag out-of-date children as ``drifted``."""
        new_digest = f"sha256:{hashlib.sha256(new_contract_text.encode()).hexdigest()}"
        with self._lock:
            cur = self._db.execute(
                "UPDATE initiatives SET contract_digest = ?, status = 'drifted' "
                "WHERE initiative_id = ?",
                (new_digest, initiative_id),
            )
            if cur.rowcount != 1:
                raise ProductError(f"unknown initiative '{initiative_id}'")
            self._db.execute(
                "UPDATE initiative_children SET status = 'drifted' "
                "WHERE initiative_id = ? AND status != 'merged' AND contract_digest_used != ?",
                (initiative_id, new_digest),
            )
            row = self._db.execute(
                "SELECT * FROM initiatives WHERE initiative_id = ?", (initiative_id,)
            ).fetchone()
            assert row is not None
            return self._load_initiative(row)

    def reconcile(self, initiative_id: str) -> Initiative:
        """Re-align all drifted children to the latest contract digest and resume active state."""
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM initiatives WHERE initiative_id = ?", (initiative_id,)
            ).fetchone()
            if row is None:
                raise ProductError(f"unknown initiative '{initiative_id}'")
            digest = str(row["contract_digest"])
            self._db.execute(
                "UPDATE initiative_children SET status = 'running', contract_digest_used = ? "
                "WHERE initiative_id = ? AND status = 'drifted'",
                (digest, initiative_id),
            )
            self._db.execute(
                "UPDATE initiatives SET status = 'active' WHERE initiative_id = ?",
                (initiative_id,),
            )
            updated = self._db.execute(
                "SELECT * FROM initiatives WHERE initiative_id = ?", (initiative_id,)
            ).fetchone()
            assert updated is not None
            return self._load_initiative(updated)

    def record_child_merge(
        self, initiative_id: str, project_id: str, merged_sha: str, pr_url: str | None = None
    ) -> Initiative:
        """Record a child PR merge after enforcing L5 ``merge_after`` & contract parity."""
        init = self.get_initiative(initiative_id)
        if init is None:
            raise ProductError(f"unknown initiative '{initiative_id}'")
        prod = self.get_product(init.product_id)
        assert prod is not None
        ok, reasons = check_merge_allowed(prod, init, project_id)
        if not ok:
            raise ProductError("; ".join(reasons))
        with self._lock:
            self._db.execute(
                "UPDATE initiative_children SET status = 'merged', merged_sha = ?, "
                "pr_url = COALESCE(?, pr_url) WHERE initiative_id = ? AND project_id = ?",
                (merged_sha, pr_url, initiative_id, project_id),
            )
            pending = self._db.execute(
                "SELECT COUNT(*) FROM initiative_children "
                "WHERE initiative_id = ? AND status != 'merged'",
                (initiative_id,),
            ).fetchone()[0]
            if pending == 0:
                self._db.execute(
                    "UPDATE initiatives SET status = 'completed' WHERE initiative_id = ?",
                    (initiative_id,),
                )
            row = self._db.execute(
                "SELECT * FROM initiatives WHERE initiative_id = ?", (initiative_id,)
            ).fetchone()
            assert row is not None
            return self._load_initiative(row)


__all__ = [
    "Initiative",
    "InitiativeChild",
    "Product",
    "ProductError",
    "ProductRepo",
    "SqliteProductStore",
    "check_merge_allowed",
    "compute_waves",
    "export_product_yaml",
]
