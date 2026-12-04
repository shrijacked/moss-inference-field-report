"""Helpers for the Tasks API: create with a reserve, poll to the end, settle the cost.

A task bills while it runs, and the harness cannot see the bill until the task reports it.
So money is reserved in the ledger when a task is created and released when it ends.
"""
from __future__ import annotations

import time
from typing import Any

from .http import MossHTTP, Result, lookup
from .ledger import Ledger

TERMINAL = ("completed", "failed", "cancelled")


def reserve(ledger: Ledger, phase: str, task_id: str, usd: float) -> None:
    ledger.append({"kind": "reserve", "phase": phase, "key": task_id, "usd": float(usd)})


def task_cost(task: dict[str, Any]) -> float | None:
    """The cost a task reports, or None when it reports none."""
    total = lookup(task, "usage.cost.total_usd")
    if isinstance(total, (int, float)) and not isinstance(total, bool):
        return float(total)
    parts = [lookup(task, f"usage.cost.{name}") for name in ("model_usd", "browser_usd", "traffic_usd")]
    numbers = [float(p) for p in parts if isinstance(p, (int, float)) and not isinstance(p, bool)]
    if numbers:
        return sum(numbers)
    legacy = lookup(task, "usage.cost_usd")
    if isinstance(legacy, (int, float)) and not isinstance(legacy, bool):
        return float(legacy)
    return None


def settle(ledger: Ledger, phase: str, task: dict[str, Any], reserved_usd: float = 0.0) -> None:
    """Record a finished task's cost once and drop its reserve."""
    task_id = task.get("id")
    if not task_id or ledger.settled(task_id):
        return
    cost = task_cost(task)
    flags = []
    if cost is None:
        cost = reserved_usd            # no cost reported: keep the conservative reserve as the estimate
        flags.append("cost_missing")
    ledger.append({"kind": "release", "phase": phase, "key": task_id})
    ledger.append({
        "kind": "task", "phase": phase, "key": task_id, "status": task.get("status"),
        "model": task.get("model"), "error": task.get("error"), "usage": task.get("usage"),
        "est_cost_usd": round(cost, 6), "flags": flags,
    })


def create(http: MossHTTP, *, phase: str, label: str, body: dict[str, Any], idempotency_key: str,
           reserve_usd: float) -> Result:
    """POST /v1/tasks. The budget check uses reserve_usd; a created task gets a ledger reserve."""
    result = http.request(
        "POST", "/v1/tasks", phase=phase, label=label, json_body=body,
        headers={"Idempotency-Key": idempotency_key}, worst_case_usd=reserve_usd,
    )
    task_id = result.get("id", None)
    replayed = result.headers.get("idempotent-replayed", "").lower() == "true"
    if result.status in (200, 202) and isinstance(task_id, str) and not replayed:
        reserve(http.ledger, phase, task_id, reserve_usd)
    return result


def wait(http: MossHTTP, task_id: str, *, phase: str, label: str, timeout_s: float = 600.0,
         interval_s: float = 3.0, reserved_usd: float = 0.0) -> Result:
    """Poll GET /v1/tasks/{id} until the task ends or timeout_s passes. Returns the last poll.

    Only the last poll is logged. On a timeout the reserve stays in the ledger on purpose.
    """
    deadline = time.monotonic() + timeout_s
    while True:
        last = time.monotonic() >= deadline
        probe = http.request("GET", f"/v1/tasks/{task_id}", phase=phase, label=label,
                             worst_case_usd=0.0, record=False)
        status = probe.get("status", None)
        if status in TERMINAL or last:
            final = http.request("GET", f"/v1/tasks/{task_id}", phase=phase, label=label, worst_case_usd=0.0)
            if final.get("status", None) in TERMINAL and isinstance(final.final, dict):
                settle(http.ledger, phase, final.final, reserved_usd)
            return final
        time.sleep(interval_s)
