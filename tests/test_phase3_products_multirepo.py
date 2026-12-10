"""Phase 3 tests: L5 Products, wave planner, merge_after lock, contract.drifted, and portal API."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from asac.engine.products import (
    ProductError,
    ProductRepo,
    SqliteProductStore,
    compute_waves,
)
from asac.portal.app import PortalSettings, create_app
from asac.portal.oidc import Identity
from tests.seed import seed_single

PERSONAS = {
    "admin": Identity("adm-sub", "Admin", frozenset({"admin"})),
    "po": Identity("po-sub", "Product Owner", frozenset({"product_owner"})),
}


def test_compute_waves_orders_producers_before_consumers_and_rejects_cycles() -> None:
    repos = (
        ProductRepo("front", consumes=("openapi-billing",), merge_after=("back",)),
        ProductRepo("back", publishes=("openapi-billing",)),
        ProductRepo("mobile", consumes=("openapi-billing",), merge_after=("back",)),
    )
    waves = compute_waves(repos)
    assert waves == {"back": 0, "front": 1, "mobile": 1}

    cyclic = (
        ProductRepo("a", merge_after=("b",)),
        ProductRepo("b", merge_after=("a",)),
    )
    with pytest.raises(ProductError, match="cyclic"):
        compute_waves(cyclic)


def test_portal_product_initiative_merge_lock_and_contract_drift_reconcile(
    sandbox_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAC_ENV", "dev")
    monkeypatch.setenv("ASAC_FIXED_TIME", "2026-01-15T12:00:00Z")
    data_dir = seed_single(tmp_path / "portal-data", sandbox_project / "asac.yaml")
    settings = PortalSettings(
        data_dir=data_dir,
        dev_personas=PERSONAS,
        harness="fake",
        secure_cookie=False,
    )
    client = TestClient(create_app(settings), follow_redirects=False)

    assert client.get("/login?persona=admin").status_code == 303
    csrf = client.get("/api/v1/me").json()["csrf"]

    # 1. Create a 2-repo Product (back -> front)
    prod = client.post(
        "/api/v1/products",
        json={
            "id": "billing-suite",
            "name": "Billing Suite",
            "description": "API + Web front-end",
            "repos": [
                {"project_id": "back", "publishes": ["openapi-billing"]},
                {"project_id": "front", "consumes": ["openapi-billing"], "merge_after": ["back"]},
            ],
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert prod.status_code == 201, prod.text
    assert prod.json()["waves"] == {"back": 0, "front": 1}

    # Export GitOps YAML
    exp = client.get("/api/v1/products/billing-suite/export.yaml")
    assert exp.status_code == 200 and "asacProduct" in exp.text and "mergeAfter" in exp.text

    # 2. Launch a multi-repo Initiative
    init = client.post(
        "/api/v1/products/billing-suite/initiatives",
        json={"title": "VAT v2", "request": "Expose VAT rate in API and display in checkout UI"},
        headers={"X-CSRF-Token": csrf},
    )
    assert init.status_code == 201, init.text
    iid = init.json()["initiative_id"]
    children = {c["project_id"]: c for c in init.json()["children"]}
    assert children["back"]["can_merge"] is True
    assert children["front"]["can_merge"] is False
    assert any("merge_after" in b for b in children["front"]["merge_blockers"])

    # 3. Merging front before back is refused (409)
    early_front = client.post(
        f"/api/v1/products/billing-suite/initiatives/{iid}/children/front/record-merge",
        json={"merged_sha": "aaaaaaa1111111"},
        headers={"X-CSRF-Token": csrf},
    )
    assert early_front.status_code == 409

    # 4. Simulate contract drift -> blocks merge until reconciled
    store = SqliteProductStore(data_dir / "portal-admin.db")
    store.update_contract(iid, "Updated OpenAPI v2.1 contract")
    store.close()
    drifted_merge = client.post(
        f"/api/v1/products/billing-suite/initiatives/{iid}/children/back/record-merge",
        json={"merged_sha": "bbbbbbb2222222"},
        headers={"X-CSRF-Token": csrf},
    )
    assert drifted_merge.status_code == 409

    # 5. Reconcile -> merge back -> front unlocks -> merge front -> initiative completed
    rec = client.post(
        f"/api/v1/products/billing-suite/initiatives/{iid}/reconcile",
        headers={"X-CSRF-Token": csrf},
    )
    assert rec.status_code == 200 and rec.json()["status"] == "active"

    m_back = client.post(
        f"/api/v1/products/billing-suite/initiatives/{iid}/children/back/record-merge",
        json={"merged_sha": "bbbbbbb2222222", "pr_url": "https://gh/acme/back/pull/1"},
        headers={"X-CSRF-Token": csrf},
    )
    assert m_back.status_code == 200
    after_back = {c["project_id"]: c for c in m_back.json()["children"]}
    assert after_back["front"]["can_merge"] is True

    m_front = client.post(
        f"/api/v1/products/billing-suite/initiatives/{iid}/children/front/record-merge",
        json={"merged_sha": "ccccccc3333333", "pr_url": "https://gh/acme/front/pull/2"},
        headers={"X-CSRF-Token": csrf},
    )
    assert m_front.status_code == 200
    assert m_front.json()["status"] == "completed"
