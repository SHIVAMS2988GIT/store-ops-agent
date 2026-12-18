from __future__ import annotations

import json
import os
import sys
import time
from typing import Any

from dotenv import load_dotenv
from google import genai
from google.genai import types

from agent.analytics import StoreAnalytics
from agent.client import StoreClient, WriteResult
from agent.policy import (
    PolicyDecision,
    check_price_update,
    check_restock_order,
    check_status_update,
)
from agent.tracer import RunTracer

SYSTEM_PROMPT = """You are a Store Operations AI Agent.
You are given verified SQL analytics from the store database.
Rules:
1. Cite ONLY exact product IDs and numbers present in the SQL data. Never invent numbers.
2. Propose concrete, safe actions to fix the revenue drop and urgent stock/visibility risks.
3. Return ONLY valid JSON with this exact schema:
{
  "diagnosis": "Concise summary of root causes with exact SKU IDs and verified numbers.",
  "proposed_actions": [
    {
      "action": "update_price" | "update_status" | "create_restock_order",
      "product_id": "SKU-XXX",
      "value": 99.99 or "active" or 50,
      "reason": "Evidence-backed reason citing SQL numbers"
    }
  ]
}
"""


def evaluate_policy(
    client: StoreClient, action: dict[str, Any]
) -> tuple[PolicyDecision, dict[str, Any]]:
    product = client.get_product(action["product_id"])
    kind = action["action"]
    val = action["value"]

    if kind == "update_price":
        return check_price_update(product, float(val)), product
    if kind == "update_status":
        return check_status_update(product, str(val)), product
    if kind == "create_restock_order":
        return check_restock_order(product, int(val)), product
    return PolicyDecision(False, "block", f"Unknown action type: {kind}"), product


def execute_action(client: StoreClient, action: dict[str, Any]) -> WriteResult:
    kind = action["action"]
    pid = action["product_id"]
    val = action["value"]
    reason = action["reason"]

    if kind == "update_price":
        return client.update_price(pid, float(val), reason)
    if kind == "update_status":
        return client.update_status(pid, str(val), reason)
    if kind == "create_restock_order":
        return client.create_restock_order(pid, int(val), reason)
    return WriteResult(False, False, f"Unknown action: {kind}", 0)


def run_agent(prompt: str) -> None:
    load_dotenv()
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        print("Error: GEMINI_API_KEY not found in .env")
        sys.exit(1)

    base_url = os.getenv("STORE_API_URL") or "http://127.0.0.1:8100"
    tracer = RunTracer(prompt=prompt)
    store = StoreClient(base_url=base_url)

    # 1. Deterministic SQL investigation
    t0 = time.perf_counter()
    analytics = StoreAnalytics(store)
    diagnosis_data = analytics.diagnose_store()
    tracer.log_event(
        "tool_call",
        "diagnose_store_sql",
        {"revenue_change_pct": diagnosis_data["revenue_change_pct"]},
        latency_ms=(time.perf_counter() - t0) * 1000,
    )

    # 2. LLM reasoning over verified SQL output
    llm = genai.Client(api_key=api_key)
    t1 = time.perf_counter()
    response = llm.models.generate_content(
        model="gemini-2.5-flash",
        contents=f"User request: {prompt}\n\nVerified SQL Data:\n{json.dumps(diagnosis_data)}",
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
            temperature=0.1,
        ),
    )
    usage = response.usage_metadata
    if usage:
        tracer.add_tokens(usage.prompt_token_count or 0, usage.candidates_token_count or 0)

    plan = json.loads(response.text)
    tracer.log_event("llm_plan", "gemini-2.5-flash", plan, (time.perf_counter() - t1) * 1000)

    print("\n=== DIAGNOSIS ===")
    print(plan["diagnosis"])
    print("\n=== PROPOSED ACTIONS ===")

    results: list[dict[str, Any]] = []
    any_failed = False

    for idx, action in enumerate(plan.get("proposed_actions", []), start=1):
        decision, _ = evaluate_policy(store, action)
        tracer.log_event(
            "policy_check",
            action["action"],
            {"action": action, "decision": decision.decision, "reason": decision.reason},
        )

        print(f"\n[{idx}] {action['action']} on {action['product_id']} -> {action['value']}")
        print(f"    Reason: {action['reason']}")
        print(f"    Policy: {decision.decision.upper()} — {decision.reason}")

        if not decision.allowed:
            results.append({"action": action, "status": "blocked", "detail": decision.reason})
            continue

        choice = input("    Approve this write? [y/N]: ").strip().lower()
        tracer.log_event("human_approval", action["product_id"], {"approved": choice == "y"})
        if choice != "y":
            results.append({"action": action, "status": "rejected_by_human"})
            continue

        t_write = time.perf_counter()
        res = execute_action(store, action)
        tracer.log_event(
            "write_execution",
            action["action"],
            {"ok": res.ok, "verified": res.verified, "attempts": res.attempts, "msg": res.message},
            latency_ms=(time.perf_counter() - t_write) * 1000,
        )
        print(f"    Result: {'OK' if res.ok else 'FAILED'} — {res.message}")
        if not res.ok:
            any_failed = True
        results.append({"action": action, "status": "applied" if res.ok else "failed", "detail": res.message})

    final_status = "completed_with_failures" if any_failed else "completed"
    trace_path = tracer.save(final_status)
    print(f"\n=== RUN COMPLETE ({final_status}) ===")
    print(f"Trace saved to: {trace_path}")


if __name__ == "__main__":
    default_prompt = (
        "Revenue is down about 20% recently even though traffic is roughly flat. "
        "Find out why and propose fixes."
    )
    user_prompt = " ".join(sys.argv[1:]) or default_prompt
    run_agent(user_prompt)