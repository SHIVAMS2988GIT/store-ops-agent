from __future__ import annotations

import sqlite3
from typing import Any

from agent.client import StoreClient


class StoreAnalytics:
    """In-memory SQLite analytics engine over live Mock Store API data."""

    def __init__(self, client: StoreClient) -> None:
        self.client = client
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self._load_data()

    def _load_data(self) -> None:
        products = self.client.list_products()
        metrics = self.client.list_metrics()
        history = self.client.list_change_history()
        restocks = self.client.list_restock_orders()

        cur = self.conn.cursor()
        cur.executescript(
            """
            CREATE TABLE products (
                product_id TEXT PRIMARY KEY,
                name TEXT,
                category TEXT,
                price REAL,
                unit_cost REAL,
                stock INTEGER,
                status TEXT,
                supplier_max_restock INTEGER
            );
            CREATE TABLE metrics (
                date TEXT,
                product_id TEXT,
                page_views INTEGER,
                add_to_carts INTEGER,
                orders INTEGER,
                revenue REAL
            );
            CREATE TABLE change_history (
                product_id TEXT,
                actor TEXT,
                field TEXT,
                old_value TEXT,
                new_value TEXT,
                timestamp TEXT,
                note TEXT
            );
            CREATE TABLE restock_orders (
                product_id TEXT,
                quantity INTEGER,
                status TEXT
            );
            """
        )

        cur.executemany(
            "INSERT INTO products VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    p.get("product_id") or p.get("id"),
                    p.get("name", ""),
                    p.get("category", ""),
                    float(p["price"]),
                    float(p["unit_cost"]),
                    int(p["stock"]),
                    p["status"],
                    int(p.get("supplier_max_restock", 0)),
                )
                for p in products
            ],
        )
        cur.executemany(
            "INSERT INTO metrics VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    m["date"],
                    m["product_id"],
                    int(m["page_views"]),
                    int(m["add_to_carts"]),
                    int(m["orders"]),
                    float(m["revenue"]),
                )
                for m in metrics
            ],
        )
        cur.executemany(
            "INSERT INTO change_history VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    h["product_id"],
                    h.get("actor", ""),
                    h.get("field", ""),
                    str(h.get("old_value", "")),
                    str(h.get("new_value", "")),
                    h.get("timestamp", ""),
                    h.get("note", ""),
                )
                for h in history
            ],
        )
        cur.executemany(
            "INSERT INTO restock_orders VALUES (?, ?, ?)",
            [
                (r["product_id"], int(r.get("quantity", 0)), r.get("status", ""))
                for r in restocks
            ],
        )
        self.conn.commit()

    def query(self, sql: str) -> list[dict[str, Any]]:
        """Execute a read-only SELECT query against the in-memory store DB."""
        if not sql.strip().lower().startswith(("select", "with")):
            msg = "Only read-only SELECT queries are allowed."
            raise ValueError(msg)
        rows = self.conn.execute(sql).fetchall()
        return [dict(row) for row in rows]

    def diagnose_store(self) -> dict[str, Any]:
        """Run deterministic SQL diagnostics comparing baseline (first 20d) vs recent (last 10d)."""
        dates = [r["date"] for r in self.query("SELECT DISTINCT date FROM metrics ORDER BY date")]
        split_idx = max(1, len(dates) - 10)
        cutoff = dates[split_idx]

        summary_sql = f"""
            SELECT
                CASE WHEN date < '{cutoff}' THEN 'baseline' ELSE 'recent' END AS period,
                COUNT(DISTINCT date) AS days,
                ROUND(SUM(revenue) / COUNT(DISTINCT date), 2) AS avg_daily_revenue,
                ROUND(SUM(page_views) * 1.0 / COUNT(DISTINCT date), 1) AS avg_daily_views,
                ROUND(SUM(orders) * 1.0 / COUNT(DISTINCT date), 1) AS avg_daily_orders
            FROM metrics
            GROUP BY period
        """
        periods = {r["period"]: r for r in self.query(summary_sql)}
        base_rev = periods["baseline"]["avg_daily_revenue"]
        rec_rev = periods["recent"]["avg_daily_revenue"]
        rev_change_pct = round(((rec_rev - base_rev) / base_rev) * 100, 2)

        sku_drops_sql = f"""
            WITH agg AS (
                SELECT
                    m.product_id,
                    SUM(CASE WHEN m.date < '{cutoff}' THEN m.revenue ELSE 0 END)
                        / {split_idx} AS base_daily_rev,
                    SUM(CASE WHEN m.date >= '{cutoff}' THEN m.revenue ELSE 0 END)
                        / {len(dates) - split_idx} AS recent_daily_rev,
                    SUM(CASE WHEN m.date < '{cutoff}' THEN m.page_views ELSE 0 END)
                        / {split_idx} AS base_daily_views,
                    SUM(CASE WHEN m.date >= '{cutoff}' THEN m.page_views ELSE 0 END)
                        / {len(dates) - split_idx} AS recent_daily_views
                FROM metrics m
                GROUP BY m.product_id
            )
            SELECT
                p.product_id, p.name, p.category, p.price, p.unit_cost,
                p.stock, p.status, p.supplier_max_restock,
                ROUND(a.base_daily_rev, 2) AS base_daily_rev,
                ROUND(a.recent_daily_rev, 2) AS recent_daily_rev,
                ROUND(a.recent_daily_rev - a.base_daily_rev, 2) AS daily_rev_delta,
                ROUND(a.base_daily_views, 1) AS base_daily_views,
                ROUND(a.recent_daily_views, 1) AS recent_daily_views
            FROM agg a
            JOIN products p ON p.product_id = a.product_id
            ORDER BY daily_rev_delta ASC
            LIMIT 8
        """
        top_drops = self.query(sku_drops_sql)

        risks = self.query(
            """
            SELECT product_id, name, category, price, unit_cost, stock, status, supplier_max_restock
            FROM products
            WHERE stock <= 10 OR status = 'hidden'
            ORDER BY stock ASC
            """
        )
        recent_changes = self.query(
            "SELECT * FROM change_history ORDER BY timestamp DESC LIMIT 15"
        )
        open_restocks = self.query(
            "SELECT * FROM restock_orders WHERE status = 'open'"
        )

        return {
            "cutoff_date": cutoff,
            "baseline_avg_daily_revenue": base_rev,
            "recent_avg_daily_revenue": rec_rev,
            "revenue_change_pct": rev_change_pct,
            "periods": periods,
            "top_revenue_drops": top_drops,
            "operational_risks": risks,
            "recent_changes": recent_changes,
            "open_restock_orders": open_restocks,
        }