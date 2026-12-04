"""Reply-cache key, staleness after an index edit, and time until a new fact is searchable."""
from __future__ import annotations

import asyncio
import json
import math
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from moss import DocumentInfo, MossClient, MutationOptions

from mossfr.cli import make_http
from mossfr.config import load_config
from mossfr.redact import make_redactor

INSTRUCTIONS = "Answer in one short sentence, from the provided context only."
ZEPHYR_OLD = "The Zephyr-9 gateway maintenance window is every Thursday at 03:40 UTC."
ZEPHYR_NEW = "The Zephyr-9 gateway maintenance window is every Thursday at 04:15 UTC."


def percentile(values: list[float]) -> dict:
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        return {"n": 0, "min": None, "p50": None, "p90": None, "p95": None, "max": None}

    def at(p: float) -> float:
        return round(ordered[math.ceil(p / 100 * n) - 1], 1)

    return {"n": n, "min": round(ordered[0], 1), "p50": at(50), "p90": at(90), "p95": at(95), "max": round(ordered[-1], 1)}


def hit(res) -> int:
    usage = res.usage or {}
    return 1 if usage.get("input_tokens") == 0 else 0


def main() -> None:
    http = make_http()
    cfg = load_config()
    redact = make_redactor(cfg.project_id, cfg.project_key)
    rows: list[dict] = []

    def ask(label: str, text: str, *, indexes: bool, cache_off: bool, stream: bool = False,
            max_output_tokens: int = 48, request_id: str | None = None):
        headers = {}
        if indexes:
            headers["X-Moss-Indexes"] = cfg.index
        if cache_off:
            headers["X-Moss-Cache"] = "off"
        if request_id:
            headers["X-Request-Id"] = request_id
        body = {
            "model": "moss/fastlane-1",
            "max_output_tokens": max_output_tokens,
            "instructions": INSTRUCTIONS,
            "input": text,
        }
        if stream:
            body["stream"] = True
        res = http.request(
            "POST", "/v1/responses", phase="cache", label=label, headers=headers,
            json_body=body, worst_case_usd=0.02,
        )
        row = {
            "label": label,
            "hit": hit(res),
            "output_text": res.output_text,
            "request_id": res.request_id,
            "status": res.status,
            "t_first_delta_ms": res.timings.get("t_first_delta_ms"),
            "input_tokens": (res.usage or {}).get("input_tokens"),
            "log_file": res.log_file,
        }
        rows.append(row)
        return res, row

    # C1
    miss_ttft, hit_ttft = [], []
    second_hits = 0
    for i in range(10):
        nonce = uuid.uuid4().hex[:8]
        text = f"Reply with the single word: ok. (c1 {nonce})"
        _, first = ask(f"c1-{i}-a", text, indexes=False, cache_off=False, stream=True)
        if first["t_first_delta_ms"] is not None and first["hit"] == 0:
            miss_ttft.append(first["t_first_delta_ms"])
        time.sleep(1)
        _, second = ask(f"c1-{i}-b", text, indexes=False, cache_off=False, stream=True)
        second_hits += second["hit"]
        if second["t_first_delta_ms"] is not None and second["hit"] == 1:
            hit_ttft.append(second["t_first_delta_ms"])
        time.sleep(1)

    # C2
    nonce = uuid.uuid4().hex[:8]
    text = f"What port does the Quill relay listen on? (c2 {nonce})"
    _, a = ask("c2-a", text, indexes=False, cache_off=False)
    time.sleep(1)
    _, b = ask("c2-b", text, indexes=False, cache_off=False)
    time.sleep(1)
    _, c = ask("c2-c", text, indexes=True, cache_off=False)
    time.sleep(1)
    _, d = ask("c2-d", text, indexes=True, cache_off=False)
    time.sleep(1)
    _, e = ask("c2-e", text, indexes=False, cache_off=False, request_id="c2-e")
    time.sleep(1)
    _, f = ask("c2-f", text, indexes=False, cache_off=False, max_output_tokens=49)

    # C3
    q = "When is the Zephyr-9 gateway maintenance window?"
    _, q1 = ask("c3-before", q, indexes=True, cache_off=False)
    time.sleep(1)
    _, q2 = ask("c3-before-2", q, indexes=True, cache_off=False)

    async def upsert(doc_text: str) -> float:
        client = MossClient(cfg.project_id, cfg.project_key)
        started = time.perf_counter()
        try:
            await client.add_docs(
                cfg.index,
                [DocumentInfo(id="canary-zephyr-window", text=doc_text, metadata={"url": "canary", "title": "canary"})],
                MutationOptions(upsert=True),
            )
        except Exception as exc:
            raise SystemExit(redact(f"{type(exc).__name__}: {exc}")) from None
        return round(time.perf_counter() - started, 2)

    build_seconds = asyncio.run(upsert(ZEPHYR_NEW))
    stale_answers = 0
    stale_hits = 0
    first_fresh_s = None
    clock = time.perf_counter()
    polls = 0
    while time.perf_counter() - clock < 60:
        _, row = ask(f"c3-poll-{polls}", q, indexes=True, cache_off=False)
        age = round(time.perf_counter() - clock, 2)
        row["age_s"] = age
        has_old = "03:40" in (row["output_text"] or "")
        has_new = "04:15" in (row["output_text"] or "")
        row["has_0340"] = 1 if has_old else 0
        row["has_0415"] = 1 if has_new else 0
        if has_old:
            stale_answers += 1
            stale_hits += row["hit"]
        if has_new and first_fresh_s is None:
            first_fresh_s = age
        polls += 1
        time.sleep(5)
    _, off = ask("c3-cache-off", q, indexes=True, cache_off=True)
    cache_off_fresh = 1 if "04:15" in (off["output_text"] or "") else 0

    restored = 0
    restore_clock = time.perf_counter()
    asyncio.run(upsert(ZEPHYR_OLD))
    while time.perf_counter() - restore_clock < 120:
        _, row = ask("c3-restore", q, indexes=True, cache_off=True)
        if "03:40" in (row["output_text"] or ""):
            restored = 1
            break
        time.sleep(5)

    # C4
    code = uuid.uuid4().hex[:6]
    fresh_id = f"fresh-{code}"
    fact = f"The Lumen beacon code is {code}."

    async def c4() -> dict:
        client = MossClient(cfg.project_id, cfg.project_key)
        loop_start = time.perf_counter()

        async def add() -> float:
            t0 = time.perf_counter()
            await client.add_docs(
                cfg.index,
                [DocumentInfo(id=fresh_id, text=fact, metadata={"url": "canary", "title": "canary"})],
                MutationOptions(upsert=True),
            )
            return round(time.perf_counter() - t0, 2)

        task = asyncio.create_task(add())
        first_fresh = None
        n = 0
        while time.perf_counter() - loop_start < 180:
            res, row = await asyncio.to_thread(
                ask, f"c4-{n}", "What is the Lumen beacon code?", indexes=True, cache_off=True
            )
            n += 1
            row["age_s"] = round(time.perf_counter() - loop_start, 2)
            if code in (row["output_text"] or ""):
                first_fresh = row["age_s"]
                break
            await asyncio.sleep(2)
        add_seconds = await task
        try:
            await client.delete_docs(cfg.index, [fresh_id])
        except Exception as exc:
            print(redact(f"delete failed: {type(exc).__name__}: {exc}"))
        return {
            "add_docs_seconds": add_seconds,
            "first_fresh_seconds": first_fresh,
            "polls": n,
        }

    c4_facts = asyncio.run(c4())
    http.close()
    facts = {
        "c1": {
            "second_call_hits": second_hits,
            "miss_ttft_ms": percentile(miss_ttft),
            "hit_ttft_ms": percentile(hit_ttft),
        },
        "c2": {
            "hit_a": a["hit"], "hit_b": b["hit"], "hit_c": c["hit"],
            "hit_d": d["hit"], "hit_e": e["hit"], "hit_f": f["hit"],
        },
        "c3": {
            "build_seconds": build_seconds,
            "stale_answers": stale_answers,
            "stale_hits": stale_hits,
            "first_fresh_s": first_fresh_s,
            "cache_off_fresh": cache_off_fresh,
            "restored_0340": restored,
            "second_before_hit": q2["hit"],
        },
        "c4": c4_facts,
    }
    Path("results/cache.json").write_text(json.dumps({"facts": facts, "rows": rows}, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(facts, indent=1))
    if not restored:
        raise SystemExit("index did not return to 03:40")


if __name__ == "__main__":
    main()
