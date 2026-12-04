"""Time-to-first-token study. One call at a time. Network floor is measured, not assumed."""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mossfr.cli import make_http

QUESTIONS = [
    "How many indexes can one Moss Inference request search at most?",
    "What is the request body size limit of POST /v1/tasks?",
    "How many tokens is the context window of moss/fastlane-1?",
    "What does Moss charge per 1,000 retrievals?",
    "Which model does a Moss task run on when no model is given?",
    "For how many days are the files of a finished Moss task kept?",
    "What is the largest allowed top_k for the moss_search tool?",
    "What is the sustained requests-per-minute limit of moss/fastlane-1?",
    "Which HTTP status does Moss Inference return for a request body over 4 MB?",
    "For how many hours is a Tasks Idempotency-Key valid?",
    "How many tasks can a Moss project have queued at once?",
    "What is the largest allowed limits.max_runtime_seconds for a Moss task?",
]
INSTRUCTIONS = "Answer in one short sentence, from the provided context only."


def percentile(values: list[float]) -> dict:
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        return {"n": 0, "min": None, "p50": None, "p90": None, "p95": None, "max": None}

    def at(p: float) -> float:
        return round(ordered[math.ceil(p / 100 * n) - 1], 1)

    return {"n": n, "min": round(ordered[0], 1), "p50": at(50), "p90": at(90), "p95": at(95), "max": round(ordered[-1], 1)}


def num(value) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def main() -> None:
    http = make_http()
    rows: list[dict] = []
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    def gap() -> None:
        time.sleep(0.7)

    def grounded_body(question: str, stream: bool) -> dict:
        body = {
            "model": "moss/fastlane-1",
            "max_output_tokens": 48,
            "instructions": INSTRUCTIONS,
            "input": question,
        }
        if stream:
            body["stream"] = True
        return body

    def call(label: str, method_path: tuple[str, str], *, auth="valid", headers=None, body=None,
             new_connection=False, worst=0.01) -> dict:
        res = http.request(
            method_path[0], method_path[1], phase="latency", label=label, auth=auth,
            headers=headers, json_body=body, new_connection=new_connection, worst_case_usd=worst,
        )
        row = {
            "label": label,
            "status": res.status,
            "request_id": res.request_id,
            "t_headers_ms": res.timings.get("t_headers_ms"),
            "t_first_event_ms": res.timings.get("t_first_event_ms"),
            "t_first_delta_ms": res.timings.get("t_first_delta_ms"),
            "t_total_ms": res.timings.get("t_total_ms"),
            "tcp_connect_ms": res.timings.get("tcp_connect_ms"),
            "tls_ms": res.timings.get("tls_ms"),
            "new_connection": res.timings.get("new_connection"),
            "retrieve_ms": num(res.headers.get("x-moss-retrieve-ms")),
            "upstream_ms": num(res.headers.get("x-envoy-upstream-service-time")),
            "usage": res.usage,
            "log_file": res.log_file,
        }
        rows.append(row)
        return row

    # L0 floor
    for i in range(30):
        call(f"L0-warm-{i}", ("GET", "/v1/models"), auth="none", worst=0.0)
        gap()
    for i in range(10):
        call(f"L0-cold-{i}", ("GET", "/v1/models"), auth="none", new_connection=True, worst=0.0)
        gap()

    def series(prefix: str, n: int, grounded: bool, stream: bool = True, new_connection: bool = False) -> None:
        for i in range(n):
            q = QUESTIONS[i % len(QUESTIONS)]
            headers = {"X-Moss-Cache": "off"}
            if grounded:
                headers["X-Moss-Indexes"] = "fieldreport"
            call(
                f"{prefix}-{i}",
                ("POST", "/v1/responses"),
                headers=headers,
                body=grounded_body(q, stream),
                new_connection=new_connection,
            )
            gap()

    series("L1", 60, True)
    series("L2", 60, False)
    for i in range(5):
        time.sleep(30)
        series(f"L3-30-{i}", 1, True)
    for i in range(5):
        time.sleep(120)
        series(f"L3-120-{i}", 1, True)
    series("L4", 15, True, new_connection=True)
    series("L5", 30, True, stream=False)

    def vals(prefix: str, key: str, skip_first: bool = False) -> list[float]:
        picked = [r for r in rows if r["label"].startswith(prefix) and r["status"] == 200 and r.get(key) is not None]
        if skip_first and picked:
            picked = picked[1:]
        return [float(r[key]) for r in picked]

    def failed(prefix: str) -> int:
        return sum(1 for r in rows if r["label"].startswith(prefix) and (r["status"] != 200 or r.get("t_first_delta_ms") is None))

    l0_warm = [r for r in rows if r["label"].startswith("L0-warm")][1:]
    l0_cold = [r for r in rows if r["label"].startswith("L0-cold")]
    l1 = percentile(vals("L1-", "t_first_delta_ms", skip_first=True))
    l2 = percentile(vals("L2-", "t_first_delta_ms", skip_first=True))
    floor = percentile([float(r["t_headers_ms"]) for r in l0_warm if r["t_headers_ms"] is not None])
    gap30 = [r for r in rows if r["label"].startswith("L3-30")]
    gap120 = [r for r in rows if r["label"].startswith("L3-120")]

    def block(items, key):
        return percentile([float(r[key]) for r in items if r.get(key) is not None and r["status"] == 200])

    facts = {
        "L0": {
            "warm_headers_ms": floor,
            "cold_tcp_ms": percentile([float(r["tcp_connect_ms"]) for r in l0_cold if r.get("tcp_connect_ms") is not None]),
            "cold_tls_ms": percentile([float(r["tls_ms"]) for r in l0_cold if r.get("tls_ms") is not None]),
            "cold_headers_ms": percentile([float(r["t_headers_ms"]) for r in l0_cold if r.get("t_headers_ms") is not None]),
        },
        "L1": {
            "ttft_ms": l1,
            "headers_ms": percentile(vals("L1-", "t_headers_ms", True)),
            "total_ms": percentile(vals("L1-", "t_total_ms", True)),
            "retrieve_ms": percentile([float(r["retrieve_ms"]) for r in rows if r["label"].startswith("L1-") and r.get("retrieve_ms") is not None][1:]),
            "upstream_ms": percentile([float(r["upstream_ms"]) for r in rows if r["label"].startswith("L1-") and r.get("upstream_ms") is not None][1:]) or None,
            "failed": sum(1 for r in rows if r["label"].startswith("L1-") and r["status"] != 200),
            "rate_limited": sum(1 for r in rows if r["label"].startswith("L1-") and r["status"] == 429),
        },
        "L2": {
            "ttft_ms": l2,
            "headers_ms": percentile(vals("L2-", "t_headers_ms", True)),
            "total_ms": percentile(vals("L2-", "t_total_ms", True)),
            "failed": sum(1 for r in rows if r["label"].startswith("L2-") and r["status"] != 200),
            "rate_limited": sum(1 for r in rows if r["label"].startswith("L2-") and r["status"] == 429),
        },
        "L3": {
            "gap_30s": {
                "ttft_ms": block(gap30, "t_first_delta_ms"),
                "new_connections": sum(1 for r in gap30 if r.get("new_connection")),
            },
            "gap_120s": {
                "ttft_ms": block(gap120, "t_first_delta_ms"),
                "new_connections": sum(1 for r in gap120 if r.get("new_connection")),
            },
        },
        "L4": {
            "ttft_ms": percentile(vals("L4-", "t_first_delta_ms")),
            "tcp_ms": percentile(vals("L4-", "tcp_connect_ms")),
            "tls_ms": percentile(vals("L4-", "tls_ms")),
        },
        "L5": {"total_ms": percentile(vals("L5-", "t_total_ms"))},
    }
    # upstream_ms key should be null when no samples, not a percentile of empty if we want null
    if facts["L1"]["upstream_ms"]["n"] == 0:
        facts["L1"]["upstream_ms"] = None
    floor_p50 = facts["L0"]["warm_headers_ms"]["p50"] or 0
    l1_p50 = facts["L1"]["ttft_ms"]["p50"] or 0
    l2_p50 = facts["L2"]["ttft_ms"]["p50"] or 0
    gap_p50 = facts["L3"]["gap_120s"]["ttft_ms"]["p50"] or 0
    facts["derived"] = {
        "floor_ms": floor_p50,
        "L1_ttft_minus_floor_p50": round(l1_p50 - floor_p50, 1),
        "grounding_cost_ms_p50": round(l1_p50 - l2_p50, 1),
        "gap_120s_ratio": round(gap_p50 / l1_p50, 3) if l1_p50 else None,
    }
    facts["context"] = {
        "started_at": started,
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "http_version": "HTTP/1.1",
        "client": "httpx",
        "location_note": "India, residential or campus network, city not confirmed",
    }
    # context has strings. Plan says facts hold numbers and strings go in notes.
    # The plan explicitly puts context inside facts with location_note as a string.
    # Keep it: the plan's schema for this file includes that string.
    http.close()
    Path("results/latency.json").write_text(
        json.dumps({"facts": facts, "rows": rows}, indent=1) + "\n", encoding="utf-8"
    )
    print(json.dumps({k: facts[k] for k in ("L1", "L2", "derived")}, indent=1))
    print("L1 n", facts["L1"]["ttft_ms"]["n"], "L2 n", facts["L2"]["ttft_ms"]["n"])


if __name__ == "__main__":
    main()
