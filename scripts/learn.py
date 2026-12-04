"""Learn-once: a grounded miss should create a browser task, then the fact should be searchable.

On this account the task models are refused, so the loop records that refusal and does not write.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mossfr.cli import make_http, run_id
from mossfr.config import load_config
from mossfr.tasks import create

INSTRUCTIONS = (
    "Answer only from the provided context, in one short sentence. "
    "If the context does not contain the answer, reply with exactly: MISS"
)

CASES = [
    ("zephyr", "When was Zephyr-9 firmware 4.2.1 released?", "/kb/zephyr.html", "2026-03-14"),
    ("halcyon", "What is the default admin port of the Halcyon router?", "/kb/halcyon.html", "8443"),
]


def main() -> None:
    http = make_http()
    cfg = load_config()
    facts = {}
    rows = []
    for name, question, path, right in CASES:
        res = http.request(
            "POST",
            "/v1/responses",
            phase="learn",
            label=f"{name}-first",
            headers={"X-Moss-Indexes": cfg.index, "X-Moss-Cache": "off"},
            json_body={
                "model": "moss/fastlane-1",
                "stream": True,
                "max_output_tokens": 48,
                "instructions": INSTRUCTIONS,
                "input": question,
            },
            worst_case_usd=0.02,
        )
        missed = 1 if "MISS" in (res.output_text or "") else 0
        rows.append({
            "case": name, "step": "first_ask", "output_text": res.output_text,
            "request_id": res.request_id, "ttft_ms": res.timings.get("t_first_delta_ms"),
            "log_file": res.log_file,
        })
        created = create(
            http,
            phase="learn",
            label=f"{name}-task",
            body={
                "goal": (
                    f"Open the start URL and answer this question: {question} "
                    "Give the answer, the URL of the page where you found it, "
                    "and the exact sentence from the page that states it."
                ),
                "environment": {"type": "browser", "start_url": cfg.gym + path},
                "model": "moss-fast",
                "effort": "medium",
                "limits": {"max_runtime_seconds": 180, "max_cost_usd": 0.25},
                "output_schema": {
                    "type": "object",
                    "properties": {
                        "answer": {"type": "string"},
                        "source_url": {"type": "string"},
                        "quote": {"type": "string"},
                    },
                    "required": ["answer", "source_url", "quote"],
                    "additionalProperties": False,
                },
            },
            idempotency_key=f"fr-{run_id()}-learn-{name}",
            reserve_usd=0.40,
        )
        err = created.get("error", None)
        code = err.get("code") if isinstance(err, dict) else created.get("error.code", None)
        rows.append({
            "case": name, "step": "task", "status": created.status,
            "error_code": code if isinstance(code, str) else None,
            "request_id": created.request_id, "log_file": created.log_file,
        })
        facts[name] = {
            "first_ask_missed": missed,
            "first_ask_ttft_ms": res.timings.get("t_first_delta_ms"),
            "task_status": created.status,
            "task_accepted": 1 if created.status in (200, 202) else 0,
            "written": 0,
            "gate_passed": 0,
            "answer_correct": 0,
            "poisoned": 0,
        }
        print(name, "miss", missed, "task", created.status, code)
    http.close()
    Path("results/learn.json").write_text(
        json.dumps({"facts": facts, "rows": rows, "notes": {
            "stopped": "moss-fast returned model_not_enabled on signup credit, so nothing was written to the index",
        }}, indent=1) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
