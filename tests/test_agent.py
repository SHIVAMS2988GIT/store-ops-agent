from __future__ import annotations

from fastapi.testclient import TestClient

from agent.analytics import StoreAnalytics
from agent.client import StoreClient
from agent.policy import check_price_update
from store_api.app import app


def _make_client() -> tuple[TestClient, StoreClient]:
    raw = TestClient(app)
    raw.post("/admin/reset")
    return raw, StoreClient(http_client=raw, status_poll_timeout=2.5, status_poll_interval=0.1)


def test_policy_blocks_invalid_writes() -> None:
    """Test 1: Policy layer blocks below-cost, >30% jump, and out-of-stock discount."""
    product_in_stock = {"price": 100.0, "unit_cost": 60.0, "stock": 25}
    product_oos = {"price": 100.0, "unit_cost": 40.0, "stock": 0}

    # Below unit_cost
    d1 = check_price_update(product_in_stock, 50.0)
    assert not d1.allowed and d1.decision == "block"

    # >30% single-step change
    d2 = check_price_update(product_in_stock, 135.0)
    assert not d2.allowed and d2.decision == "block"

    # Discounting out-of-stock product
    d3 = check_price_update(product_oos, 90.0)
    assert not d3.allowed and d3.decision == "block"

    # Valid price change requires human approval ("ask")
    d4 = check_price_update(product_in_stock, 110.0)
    assert d4.allowed and d4.decision == "ask"


def test_silent_price_failure_retry_and_honest_failure() -> None:
    """Test 2: Read-back catches silent price failure and never reports success on 'always'."""
    raw, client = _make_client()

    # Default mode ('first_write'): 1st write silently drops, retry succeeds
    product = client.get_product("SKU-001")
    target_price = round(float(product["price"]) + 1.0, 2)
    res_retry = client.update_price("SKU-001", target_price, "test retry")
    assert res_retry.ok is True
    assert res_retry.verified is True
    assert res_retry.attempts == 2
    assert res_retry.observed_value == target_price

    # Force 'always' silent failure: must return ok=False and verified=False
    raw.post("/admin/reset")
    raw.post("/admin/faults", json={"silent_price_fail_mode": "always"})
    product_after_reset = client.get_product("SKU-001")
    new_target = round(float(product_after_reset["price"]) + 2.0, 2)

    res_fail = client.update_price("SKU-001", new_target, "test always fail")
    assert res_fail.ok is False
    assert res_fail.verified is False
    assert "Silent write failure" in res_fail.message


def test_sql_diagnosis_flags_planted_revenue_drop() -> None:
    """Test 3: Deterministic SQL analysis flags the ~20% revenue drop and affected SKUs."""
    _, client = _make_client()
    analytics = StoreAnalytics(client)
    report = analytics.diagnose_store()

    # Seed data has a ~20% daily revenue drop in the final 10 days
    assert report["revenue_change_pct"] <= -15.0
    assert report["recent_avg_daily_revenue"] < report["baseline_avg_daily_revenue"]
    assert len(report["top_revenue_drops"]) > 0
    assert report["top_revenue_drops"][0]["daily_rev_delta"] < 0
    assert len(report["operational_risks"]) > 0