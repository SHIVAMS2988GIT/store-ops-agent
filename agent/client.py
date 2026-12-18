from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import httpx


@dataclass
class WriteResult:
    ok: bool
    verified: bool
    message: str
    attempts: int
    observed_value: Any = None


class StoreClient:
    """Resilient HTTP client for the Mock Store API."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8100",
        http_client: httpx.Client | None = None,
        status_poll_timeout: float = 3.5,
        status_poll_interval: float = 0.5,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = http_client or httpx.Client(base_url=self.base_url, timeout=10.0)
        self.status_poll_timeout = status_poll_timeout
        self.status_poll_interval = status_poll_interval

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """Send an HTTP request with automatic retry/backoff on 429 rate limits."""
        for attempt in range(5):
            resp = self._client.request(method, path, **kwargs)
            if resp.status_code != 429:
                return resp
            retry_after = float(resp.headers.get("Retry-After", 0.5 * (attempt + 1)))
            time.sleep(min(retry_after, 2.0))
        return resp

    # --- Read Endpoints ---

    def list_products(
        self, category: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        params = {k: v for k, v in {"category": category, "status": status}.items() if v}
        resp = self._request("GET", "/products", params=params)
        resp.raise_for_status()
        return resp.json()

    def get_product(self, product_id: str) -> dict[str, Any]:
        resp = self._request("GET", f"/products/{product_id}")
        resp.raise_for_status()
        return resp.json()

    def list_metrics(
        self,
        product_id: str | None = None,
        category: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> list[dict[str, Any]]:
        params = {
            k: v
            for k, v in {
                "product_id": product_id,
                "category": category,
                "start_date": start_date,
                "end_date": end_date,
            }.items()
            if v
        }
        resp = self._request("GET", "/metrics", params=params)
        resp.raise_for_status()
        return resp.json()

    def list_change_history(
        self, product_id: str | None = None, since: str | None = None
    ) -> list[dict[str, Any]]:
        params = {k: v for k, v in {"product_id": product_id, "since": since}.items() if v}
        resp = self._request("GET", "/change-history", params=params)
        resp.raise_for_status()
        return resp.json()

    def list_restock_orders(
        self, product_id: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        params = {k: v for k, v in {"product_id": product_id, "status": status}.items() if v}
        resp = self._request("GET", "/restock-orders", params=params)
        resp.raise_for_status()
        return resp.json()

    # --- Write Endpoints with Read-Back Verification ---

    def update_price(self, product_id: str, new_price: float, reason: str) -> WriteResult:
        """Update price and read back; retry once if the silent-write fault drops it."""
        target = round(float(new_price), 2)
        for attempt in range(1, 3):
            resp = self._request(
                "PATCH",
                f"/products/{product_id}/price",
                json={"price": target, "reason": reason},
            )
            if resp.status_code >= 400:
                return WriteResult(False, False, f"HTTP {resp.status_code}: {resp.text}", attempt)

            observed = round(float(self.get_product(product_id)["price"]), 2)
            if observed == target:
                return WriteResult(
                    True, True, f"Verified price updated to ${observed:.2f}.", attempt, observed
                )

        return WriteResult(
            False,
            False,
            f"Silent write failure: requested ${target:.2f}, but store still reports "
            f"${observed:.2f} after 2 attempts.",
            2,
            observed,
        )

    def update_status(self, product_id: str, new_status: str, reason: str) -> WriteResult:
        """Update status and poll until eventual consistency lag settles."""
        resp = self._request(
            "PATCH",
            f"/products/{product_id}/status",
            json={"status": new_status, "reason": reason},
        )
        if resp.status_code >= 400:
            return WriteResult(False, False, f"HTTP {resp.status_code}: {resp.text}", 1)

        deadline = time.perf_counter() + self.status_poll_timeout
        observed = None
        while time.perf_counter() <= deadline:
            observed = self.get_product(product_id)["status"]
            if observed == new_status:
                return WriteResult(
                    True, True, f"Verified status updated to '{observed}'.", 1, observed
                )
            time.sleep(self.status_poll_interval)

        return WriteResult(
            False,
            False,
            f"Status update not reflected within {self.status_poll_timeout}s "
            f"(requested '{new_status}', observed '{observed}').",
            1,
            observed,
        )

    def create_restock_order(self, product_id: str, quantity: int, reason: str) -> WriteResult:
        """Place a restock order and verify it appears in /restock-orders."""
        resp = self._request(
            "POST",
            "/restock-orders",
            json={"product_id": product_id, "quantity": quantity, "reason": reason},
        )
        if resp.status_code >= 400:
            return WriteResult(False, False, f"HTTP {resp.status_code}: {resp.text}", 1)

        orders = self.list_restock_orders(product_id=product_id, status="open")
        matched = any(int(o.get("quantity", 0)) == quantity for o in orders)
        if matched:
            return WriteResult(True, True, f"Verified open restock order for {quantity} units.", 1)
        return WriteResult(False, False, "Restock order not found on read-back.", 1)