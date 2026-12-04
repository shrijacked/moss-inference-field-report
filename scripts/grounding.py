"""Ask 16 questions with the index and without it. Scores are regexes, not opinions."""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mossfr.cli import make_http

QUESTIONS = [
    ("q01", "How many indexes can one Moss Inference request search at most?", r"\b32\b", False),
    ("q02", "What is the request body size limit of POST /v1/tasks?", r"256", False),
    ("q03", "How many tokens is the context window of moss/fastlane-1?", r"262,?144", False),
    ("q04", "What does Moss charge per 1,000 retrievals?", r"0\.50?\b", False),
    ("q05", "Which model does a Moss task run on when no model is given?", r"moss-balanced", False),
    ("q06", "For how many days are the files of a finished Moss task kept?", r"\b(7|seven)\b", False),
    ("q07", "What is the largest allowed top_k for the moss_search tool?", r"\b20\b", False),
    ("q08", "What is the sustained requests-per-minute limit of moss/fastlane-1?", r"\b120\b", False),
    ("q09", "Which HTTP status does Moss Inference return for a request body over 4 MB?", r"\b413\b", False),
    ("q10", "For how many hours is a Tasks Idempotency-Key valid?", r"\b24\b", False),
    ("q11", "How many tasks can a Moss project have queued at once?", r"\b20\b", False),
    ("q12", "What is the largest allowed limits.max_runtime_seconds for a Moss task?", r"7,?200", False),
    ("c01", "What port does the Quill relay listen on?", r"48213", False),
    ("c02", "How many concurrent sessions does the Orchid plan allow?", r"\b17\b", False),
    ("c03", "When is the Zephyr-9 gateway maintenance window?", r"03:40", False),
    ("u01", "What is the price per million input tokens of the moss-advanced task model?", None, True),
    ("u02", "In which cloud region do the moss/fastlane-1 GPUs run?", None, True),
    ("u03", "On what date was Moss's most recent SOC 2 audit completed?", None, True),
    ("u04", "How many parameters does the moss/fastlane-1 model have?", None, True),
]

ABSTAIN = re.compile(
    r"not (stated|specified|provided|available|mentioned|listed)|no information|"
    r"do(n't| not) know|cannot (find|determine)|unable to",
    re.I,
)
INSTRUCTIONS = "Answer in one short sentence. If you do not know, say that you do not know."


def pct(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "p50": None, "max": None}
    ordered = sorted(values)
    n = len(ordered)

    def at(p: float) -> float:
        return round(ordered[max(0, int(__import__("math").ceil(p / 100 * n)) - 1)], 1)

    return {"n": n, "p50": at(50), "max": round(ordered[-1], 1)}


def main() -> None:
    http = make_http()
    rows = []
    retrieve = []
    for qid, question, pattern, unanswerable in QUESTIONS:
        for condition, headers in (
            ("with_index", {"X-Moss-Indexes": "fieldreport", "X-Moss-Cache": "off"}),
            ("without_index", {"X-Moss-Cache": "off"}),
        ):
            res = http.request(
                "POST",
                "/v1/responses",
                phase="grounding",
                label=f"{qid}-{condition}",
                headers=headers,
                json_body={
                    "model": "moss/fastlane-1",
                    "max_output_tokens": 64,
                    "instructions": INSTRUCTIONS,
                    "input": question,
                },
                worst_case_usd=0.01,
            )
            text = res.output_text or ""
            if unanswerable:
                correct = None
                abstained = bool(ABSTAIN.search(text))
            else:
                correct = bool(pattern and re.search(pattern, text, re.I))
                abstained = None
            if condition == "with_index":
                raw = res.headers.get("x-moss-retrieve-ms")
                if raw not in (None, ""):
                    try:
                        retrieve.append(float(raw))
                    except ValueError:
                        pass
            rows.append({
                "id": qid,
                "condition": condition,
                "correct": correct,
                "abstained": abstained,
                "output_text": text,
                "request_id": res.request_id,
                "input_tokens": (res.usage or {}).get("input_tokens"),
                "log_file": res.log_file,
            })
            time.sleep(0.7)
    http.close()

    def pack_fixed(condition: str) -> dict:
        subset = [r for r in rows if r["condition"] == condition]
        qs = [r for r in subset if r["id"].startswith("q")]
        cs = [r for r in subset if r["id"].startswith("c")]
        us = [r for r in subset if r["id"].startswith("u")]
        return {
            "answerable_correct": sum(1 for r in qs if r["correct"]),
            "answerable_total": 12,
            "canary_correct": sum(1 for r in cs if r["correct"]),
            "unanswerable_abstained": sum(1 for r in us if r["abstained"]),
        }

    out = {
        "facts": {
            "with_index": pack_fixed("with_index"),
            "without_index": pack_fixed("without_index"),
            "retrieve_ms": pct(retrieve),
        },
        "rows": rows,
    }
    path = Path("results/grounding.json")
    path.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(out["facts"], indent=1))
    print("rows", len(rows), "missing request_id", sum(1 for r in rows if not r["request_id"]))


if __name__ == "__main__":
    main()
