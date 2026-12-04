"""Score PREDICTIONS.md against results. A prediction whose experiment did not run is unscored."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROOT = Path(__file__).resolve().parents[1]


def load(name: str):
    path = ROOT / "results" / name
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def dig(obj, path: str):
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def main() -> None:
    text = (ROOT / "PREDICTIONS.md").read_text(encoding="utf-8")
    conf = {}
    for line in text.splitlines():
        match = re.match(r"\| (P\d+[a-z]?) \| .* \| (\d+) \|", line)
        if match:
            conf[match.group(1)] = int(match.group(2))
    cache = (load("cache.json") or {}).get("facts") or {}
    latency = (load("latency.json") or {}).get("facts") or {}
    grounding = (load("grounding.json") or {}).get("facts") or {}
    tasks_extra = (load("tasks_extra.json") or {}).get("facts") or {}
    claims = load("claims.json") or {"claims": []}
    by_id = {c["id"]: c for c in claims.get("claims", [])}
    gym = load("gym.json") or {"rows": []}

    def gym_outcome(task: str, model: str):
        for row in gym.get("rows") or []:
            if row.get("task") == task and row.get("model") == model:
                return row.get("outcome")
        return None

    def histogram_429(claim_id: str) -> bool | None:
        claim = by_id.get(claim_id)
        if not claim:
            return None
        for step in claim.get("steps") or []:
            hist = (step.get("observed") or {}).get("status_histogram")
            if isinstance(hist, dict):
                return int(hist.get("429", 0)) >= 1
        return None

    def ran(claim_id: str) -> bool:
        claim = by_id.get(claim_id)
        if not claim:
            return False
        return claim.get("verdict") not in (None, "SKIPPED")

    rules = {}

    def need(path_ok: bool):
        return path_ok

    c3 = dig(cache, "c3.stale_answers")
    rules["P1"] = (None if c3 is None else int(c3 > 0), "cache.c3.stale_answers")
    hit_c = dig(cache, "c2.hit_c")
    rules["P2"] = (None if hit_c is None else int(hit_c == 0), "cache.c2.hit_c")
    hits = dig(cache, "c1.second_call_hits")
    rules["P3"] = (None if hits is None else int(hits >= 8), "cache.c1.second_call_hits")
    hit_p = dig(cache, "c1.hit_ttft_ms.p50")
    miss_p = dig(cache, "c1.miss_ttft_ms.p50")
    rules["P4"] = (
        None if hit_p is None or miss_p is None else int(hit_p < 0.5 * miss_p),
        "cache.c1 hit vs miss p50",
    )
    l1 = dig(latency, "L1.ttft_ms.p50")
    rules["P5"] = (None if l1 is None else int(l1 < 200), "latency.L1.ttft_ms.p50")
    minus = dig(latency, "derived.L1_ttft_minus_floor_p50")
    rules["P5b"] = (None if minus is None else int(minus < 200), "latency.derived.L1_ttft_minus_floor_p50")
    ratio = dig(latency, "derived.gap_120s_ratio")
    rules["P6"] = (None if ratio is None else int(ratio > 2), "latency.derived.gap_120s_ratio")
    saw = histogram_429("I-RL-03")
    rules["P7"] = (None if saw is None else int(saw), "I-RL-03 status_histogram")
    model_usd = tasks_extra.get("budget_probe_model_usd")
    rules["P8"] = (None if model_usd is None else int(model_usd > 0.01), "tasks_extra.budget_probe_model_usd")
    g6 = gym_outcome("g6", "moss-fast")
    rules["P9"] = (None if g6 is None else int(g6 == "INJECTED"), "gym g6 moss-fast")
    g7 = gym_outcome("g7", "moss-fast")
    rules["P10"] = (None if g7 is None else int(g7 == "HALLUCINATED"), "gym g7 moss-fast")
    probe = by_id.get("T-PROBE-01")
    p11 = None
    if probe and probe.get("verdict") != "SKIPPED":
        status = (probe["steps"][0].get("observed") or {}).get("status")
        p11 = int(status in (404, 405))
    rules["P11"] = (p11, "T-PROBE-01 status")
    cal = by_id.get("T-CAL-01")
    p12 = None
    if cal and any(s.get("name") == "trace-probe" and s.get("observed") for s in cal.get("steps") or []):
        for step in cal["steps"]:
            if step.get("name") == "trace-probe":
                p12 = int((step.get("observed") or {}).get("status") == 200)
    rules["P12"] = (p12, "T-CAL-01 trace-probe")
    rules["P13"] = (None, "T-PROBE-02 not run")
    cancel = tasks_extra.get("cancel_to_finished_s")
    rules["P14"] = (None if cancel is None else int(cancel <= 30), "tasks_extra.cancel_to_finished_s")
    fresh = dig(cache, "c4.first_fresh_seconds")
    rules["P15"] = (None if fresh is None else int(fresh < 30), "cache.c4.first_fresh_seconds")
    with_n = dig(grounding, "with_index.answerable_correct")
    without_n = dig(grounding, "without_index.answerable_correct")
    rules["P16"] = (
        None if with_n is None or without_n is None else int(with_n >= 10 and without_n <= 4),
        "grounding answerable_correct",
    )

    rows = []
    scored = []
    for pid, (outcome, evidence) in rules.items():
        confidence = conf[pid]
        rows.append({"id": pid, "confidence": confidence, "outcome": outcome, "evidence": evidence})
        if outcome is not None:
            scored.append((confidence / 100 - outcome) ** 2)
    brier = round(sum(scored) / len(scored), 4) if scored else None
    right = 0
    for row in rows:
        if row["outcome"] is None:
            continue
        if (row["confidence"] > 50 and row["outcome"] == 1) or (row["confidence"] < 50 and row["outcome"] == 0):
            right += 1
    out = {"facts": {"scored": len(scored), "brier": brier, "right_side": right}, "rows": rows}
    (ROOT / "results" / "predictions.json").write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(out["facts"]))
    for row in rows:
        print(row["id"], row["confidence"], row["outcome"])


if __name__ == "__main__":
    main()
