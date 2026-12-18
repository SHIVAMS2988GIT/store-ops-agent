from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class RunTracer:
    """Records structured events for a single agent run and writes them to JSON."""

    def __init__(self, prompt: str, trace_dir: str = "traces") -> None:
        self.trace_dir = Path(trace_dir)
        self.trace_dir.mkdir(parents=True, exist_ok=True)
        self.run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        self._start = time.perf_counter()
        self.data: dict[str, Any] = {
            "run_id": self.run_id,
            "prompt": prompt,
            "started_at": datetime.now(UTC).isoformat(),
            "events": [],
            "token_usage": {"input_tokens": 0, "output_tokens": 0},
        }

    def log_event(
        self,
        event_type: str,
        name: str,
        payload: dict[str, Any],
        latency_ms: float | None = None,
    ) -> None:
        entry: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "type": event_type,
            "name": name,
            "payload": payload,
        }
        if latency_ms is not None:
            entry["latency_ms"] = round(latency_ms, 2)
        self.data["events"].append(entry)

    def add_tokens(self, input_tokens: int, output_tokens: int) -> None:
        self.data["token_usage"]["input_tokens"] += input_tokens
        self.data["token_usage"]["output_tokens"] += output_tokens

    def save(self, final_status: str) -> Path:
        self.data["final_status"] = final_status
        self.data["total_latency_ms"] = round((time.perf_counter() - self._start) * 1000, 2)
        path = self.trace_dir / f"run_{self.run_id}.json"
        path.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        return path