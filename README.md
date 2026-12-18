# Store Operations Agent (Express Analytics Intern Assignment)

A lightweight, deterministic-first AI agent that investigates store revenue drops via SQL, enforces hardcoded safety guardrails, requires human approval before writes, and verifies every mutation via read-back against the Mock Store API.

## Architecture

- **Deterministic Code (`agent/analytics.py`, `agent/policy.py`, `agent/client.py`):**
  - Loads `/products`, `/metrics`, `/change-history`, and `/restock-orders` into an in-memory SQLite database so all revenue, traffic, and SKU-delta math is computed in SQL.
  - Enforces write guardrails in Python (no price below `unit_cost`, no >30% single-step price change, no discounting when `stock == 0`).
  - Handles HTTP `429` rate limits with backoff, catches silent price-update failures via read-back + 1 retry, and polls for ~2s status propagation lag.
- **LLM Layer (`agent/runner.py`):**
  - Uses Gemini (`gemini-2.5-flash`) strictly to synthesize the verified SQL findings and propose structured JSON actions.
  - Pauses for explicit human `y/n` approval before executing any policy-approved write.
- **Observability (`agent/tracer.py`):**
  - Writes a structured JSON trace per run to `traces/run_<timestamp>.json` with tool calls, policy decisions, approvals, latency, and token usage.

## Setup & Run

```cmd
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
pip install google-genai python-dotenv
```

Create a `.env` file in the project root:
```env
GEMINI_API_KEY=your_key_here
STORE_API_URL=[http://127.0.0.1:8100](http://127.0.0.1:8100)
```

**1. Start the Mock Store API (Terminal 1):**
```cmd
store-api
```

**2. Run the Agent (Terminal 2):**
```cmd
python -m agent.runner
```

**3. Run All Automated Tests (One Command):**
```cmd
pytest
```

## Example Run Output

```text
=== DIAGNOSIS ===
Revenue dropped by 18.24% (from 16113.1 to 13173.4 avg daily revenue) primarily driven by SKU-001 (AeroPod Pro Wireless Earbuds) whose daily revenue fell by 2090.2 due to a price increase from 99.00 to 139.00, SKU-014 (ErgoStand Aluminum Laptop Riser) whose daily revenue fell by 1577.6 due to its status being incorrectly set to 'hidden' during a bulk catalog import (dropping daily views from 366.0 to 35.0), and SKU-019 (Braided USB-C Cable 2m) which is out of stock with 0 inventory.

=== PROPOSED ACTIONS ===

[1] update_price on SKU-001 -> 99.0
    Reason: Revert price increase from 139.0 back to previous baseline of 99.0 to recover lost daily revenue of 2090.2.
    Policy: ASK — Policy passed ($139.00 -> $99.00); requires human approval.
    Approve this write? [y/N]: y
    Result: OK — Verified price updated to $99.00.

[2] update_status on SKU-014 -> active
    Reason: Unhide SKU-014 which was accidentally hidden during catalog_import_v2, restoring daily views and recovering daily revenue delta of -1577.6.
    Policy: ASK — Policy passed (status 'hidden' -> 'active'); requires human approval.
    Approve this write? [y/N]: y
    Result: OK — Verified status updated to 'active'.

[3] create_restock_order on SKU-019 -> 600
    Reason: SKU-019 is completely out of stock with 0 inventory, and current open restock orders of 300 are insufficient to meet demand; restock up to the supplier max of 600.
    Policy: ASK — Policy passed (restock 600 units); requires human approval.
    Approve this write? [y/N]: y
    Result: OK — Verified open restock order for 600 units.

=== RUN COMPLETE (completed) ===
Trace saved to: traces\run_20261218T121023Z.json
```

## Design Choices & What I'd Improve Next
- **Why SQLite + custom loop:** Keeps the core small, auditable, and free of LLM arithmetic hallucinations.
- **Next steps:** Add durable SQLite state for pausing/resuming HITL approvals across restarts, expose FastAPI endpoints (`/runs`, `/review`, `/report`), and add automatic rollback if a multi-step batch partially fails.