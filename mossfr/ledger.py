"""Append-only cost ledger and the budget guard that reads it.

Row kinds:
  call     one Responses or Chat Completions call, with est_cost_usd
  reserve  money set aside for a task that is still running (key = task id)
  release  the reserve of a finished task is dropped (key = task id)
  task     the final cost a finished task reported (key = task id)
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import PRICES, RETRIEVAL_USD


class BudgetExceeded(RuntimeError):
    """Raised before a call that could push estimated spend over a cap."""


def usage_tokens(usage: dict | None) -> tuple[int, int, int]:
    """(input, cached input, output) from a Responses or Chat Completions usage object."""
    usage = usage or {}
    inp = usage.get("input_tokens", usage.get("prompt_tokens")) or 0
    details = usage.get("input_tokens_details") or usage.get("prompt_tokens_details") or {}
    cached = details.get("cached_tokens") or 0
    out = usage.get("output_tokens", usage.get("completion_tokens")) or 0
    return int(inp), int(cached), int(out)


def estimate_cost(model: str, usage: dict | None, retrievals: int) -> float | None:
    """Estimated USD for one call. None when the model has no price in config.PRICES.

    A reply-cache hit reports 0 input tokens and is free, retrieval included
    (docs: "A reply-cache hit is free." and "A reply-cache hit is not a retrieval.").
    """
    inp, cached, out = usage_tokens(usage)
    if inp == 0 and out > 0:
        return 0.0
    if model not in PRICES:
        return None
    p_in, p_cached, p_out = PRICES[model]
    tokens = (max(inp - cached, 0) * p_in + cached * p_cached + out * p_out) / 1_000_000
    return round(tokens + retrievals * RETRIEVAL_USD, 8)


class Ledger:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def append(self, row: dict[str, Any]) -> None:
        row = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), **row}
        with self._lock, self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    def rows(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        with self.path.open(encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def spent(self, phase: str | None = None) -> float:
        """Estimated spend: finished calls and tasks, plus reserves of tasks still running."""
        total = 0.0
        reserves: dict[str, tuple[str, float]] = {}
        for row in self.rows():
            kind = row.get("kind")
            if kind == "reserve":
                reserves[row["key"]] = (row.get("phase", ""), float(row["usd"]))
            elif kind == "release":
                reserves.pop(row["key"], None)
            elif kind in ("call", "task") and (phase is None or row.get("phase") == phase):
                total += float(row.get("est_cost_usd") or 0.0)
        total += sum(usd for row_phase, usd in reserves.values() if phase is None or row_phase == phase)
        return round(total, 6)

    def settled(self, key: str) -> bool:
        return any(row.get("kind") == "task" and row.get("key") == key for row in self.rows())


class Budget:
    def __init__(self, ledger: Ledger, global_cap: float, phase_caps: dict[str, float]):
        self.ledger = ledger
        self.global_cap = global_cap
        self.phase_caps = phase_caps

    def check(self, phase: str, worst_case_usd: float) -> None:
        """Raise BudgetExceeded when this call's worst case would cross a cap."""
        if phase not in self.phase_caps:
            raise KeyError(f"unknown phase {phase!r}; add it to config.PHASE_CAPS_USD")
        total = self.ledger.spent()
        in_phase = self.ledger.spent(phase)
        if total + worst_case_usd > self.global_cap:
            raise BudgetExceeded(
                f"global cap: spent ${total:.4f} + worst case ${worst_case_usd:.4f} > ${self.global_cap:.2f}"
            )
        if in_phase + worst_case_usd > self.phase_caps[phase]:
            raise BudgetExceeded(
                f"phase {phase}: spent ${in_phase:.4f} + worst case ${worst_case_usd:.4f} "
                f"> ${self.phase_caps[phase]:.2f}"
            )
