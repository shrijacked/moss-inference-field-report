"""Docs-as-contract runner.

claims/claims.yaml lists what the Moss docs promise (with the verbatim sentence and its URL)
and the request that tests each promise. This module sends the requests and compares.

Step verdicts:
  HOLDS         every expectation matched the live reply
  DEVIATES      at least one expectation did not match (a finding; never edit the claim to fix it)
  INCONCLUSIVE  transport error or a transient status (429/5xx) the step did not expect; run again
  OBSERVED      a probe with no expectation; the reply is recorded as-is
  SKIPPED       not run (its `when` was false, a variable was missing, or tasks were not allowed)
"""
from __future__ import annotations

import json
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from . import tasks
from .http import MISSING, RESPONSES_EVENT_TYPES, MossHTTP, Result, lookup

TRANSIENT = {0, 429, 500, 502, 503, 504}
RANK = {"DEVIATES": 4, "INCONCLUSIVE": 3, "HOLDS": 2, "OBSERVED": 1, "SKIPPED": 0}
KEPT_HEADERS = ("x-moss-request-id", "x-moss-retrieve-ms", "x-should-retry", "retry-after",
                "idempotent-replayed", "content-type")
STEP_KEYS = {"name", "quote", "doc_url", "request", "expect", "save", "when", "sleep_s", "poll",
             "reserve_usd", "worst_case_usd"}
REQUEST_KEYS = {"method", "path", "auth", "headers", "json", "burst", "new_connection"}
CLAIM_KEYS = {"id", "area", "tier", "kind", "cost", "claim", "doc_url", "quote", "explored_before_tag",
              "prediction", "note", "steps"}


def expand(value: Any, variables: dict[str, Any]) -> Any:
    """Fill {{name}} placeholders and the two generators: {"$repeat": [text, n]} and {"$names": n}."""
    if isinstance(value, str):
        return re.sub(r"\{\{(\w+)\}\}", lambda m: str(variables[m.group(1)]), value)
    if isinstance(value, dict):
        if set(value) == {"$repeat"}:
            text, count = value["$repeat"]
            return str(text) * int(count)
        if set(value) == {"$names"}:
            return ",".join(f"fr-fake-{i}" for i in range(int(value["$names"])))
        return {key: expand(item, variables) for key, item in value.items()}
    if isinstance(value, list):
        return [expand(item, variables) for item in value]
    return value


def show(value: Any) -> str:
    if value is MISSING:
        return "<absent>"
    text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else repr(value)
    return text if len(text) <= 200 else text[:200] + "..."


def check(expect: dict[str, Any], res: Result) -> list[str]:
    """Compare one reply with a step's expectations. Returns one line per mismatch."""
    diffs: list[str] = []
    body = res.final
    types = [event["type"] for event in res.events]

    def want(ok: bool, message: str) -> None:
        if not ok:
            diffs.append(message)

    for key, exp in expect.items():
        if key == "status":
            want(res.status == exp, f"status: expected {exp}, got {res.status}")
        elif key == "status_in":
            want(res.status in exp, f"status: expected one of {exp}, got {res.status}")
        elif key in ("error_type", "error_code"):
            got = lookup(body, "error." + key.split("_")[1])
            want(got == exp, f"error.{key.split('_')[1]}: expected {exp!r}, got {show(got)}")
        elif key == "error_message_contains":
            got = lookup(body, "error.message", "")
            want(isinstance(got, str) and exp.lower() in got.lower(),
                 f"error.message: expected to contain {exp!r}, got {show(got)}")
        elif key == "header_present":
            for name in exp:
                want(name.lower() in res.headers, f"header {name}: expected present, absent")
        elif key == "header_absent":
            for name in exp:
                want(name.lower() not in res.headers,
                     f"header {name}: expected absent, got {res.headers.get(name.lower())!r}")
        elif key == "header_equals":
            for name, value in exp.items():
                got = res.headers.get(name.lower(), MISSING)
                want(got is not MISSING and got.lower() == str(value).lower(),
                     f"header {name}: expected {value!r}, got {show(got)}")
        elif key == "json":
            for path, value in exp.items():
                got = lookup(body, path)
                want(got is not MISSING and got == value, f"{path}: expected {show(value)}, got {show(got)}")
        elif key == "json_exists":
            for path in exp:
                want(lookup(body, path) is not MISSING, f"{path}: expected present, absent")
        elif key == "json_absent":
            for path in exp:
                got = lookup(body, path)
                want(got is MISSING, f"{path}: expected absent, got {show(got)}")
        elif key == "json_in":
            for path, allowed in exp.items():
                got = lookup(body, path)
                want(got is not MISSING and got in allowed, f"{path}: expected one of {show(allowed)}, got {show(got)}")
        elif key in ("json_gt", "json_lt"):
            for path, bound in exp.items():
                got = lookup(body, path)
                number = isinstance(got, (int, float)) and not isinstance(got, bool)
                ok = number and (got > bound if key == "json_gt" else got < bound)
                want(ok, f"{path}: expected {'>' if key == 'json_gt' else '<'} {bound}, got {show(got)}")
        elif key == "json_regex":
            for path, pattern in exp.items():
                got = lookup(body, path)
                want(isinstance(got, str) and re.search(pattern, got) is not None,
                     f"{path}: expected to match /{pattern}/, got {show(got)}")
        elif key == "output_text_regex":
            want(re.search(exp, res.output_text) is not None,
                 f"output_text: expected to match /{exp}/, got {show(res.output_text)}")
        elif key == "output_json_keys":
            try:
                parsed = json.loads(res.output_text)
            except ValueError:
                parsed = None
            want(isinstance(parsed, dict) and all(name in parsed for name in exp),
                 f"output_text: expected a JSON object with keys {exp}, got {show(res.output_text)}")
        elif key == "output_item":
            items = lookup(body, "output", [])
            found = any(isinstance(item, dict) and all(item.get(k) == v for k, v in exp.items())
                        for item in (items if isinstance(items, list) else []))
            kinds = [item.get("type") for item in items if isinstance(item, dict)] if isinstance(items, list) else []
            want(found, f"output: expected an item with {show(exp)}, got item types {kinds}")
        elif key == "stream_final_event":
            want(bool(types) and types[-1] == exp, f"stream: expected last event {exp!r}, got {types[-1:] or '<no events>'}")
        elif key == "stream_done":
            want(("[DONE]" in types) == exp, f"stream: expected [DONE] present={exp}, got present={'[DONE]' in types}")
        elif key == "stream_types_documented":
            unknown = sorted(set(types) - RESPONSES_EVENT_TYPES)
            want(not unknown if exp else True, f"stream: undocumented event types {unknown}")
        elif key == "stream_usage_chunk":
            has = bool(lookup(body, "usage", None))
            want(has == exp, f"stream: expected a usage chunk={exp}, got {has}")
        else:
            diffs.append(f"unknown expectation key {key!r} (fix claims.yaml)")
    return diffs


def observe(res: Result) -> dict[str, Any]:
    """The parts of a reply worth keeping in claims.json."""
    body = res.final if isinstance(res.final, dict) else {}
    seen: dict[str, Any] = {
        "status": res.status,
        "request_id": res.request_id,
        "headers": {k: v for k, v in res.headers.items()
                    if k in KEPT_HEADERS or k.startswith("x-ratelimit-")},
        "timings": {k: res.timings.get(k) for k in ("t_headers_ms", "t_first_delta_ms", "t_total_ms")},
        "log_file": res.log_file,
    }
    if res.error:
        seen["transport_error"] = res.error
    if isinstance(body.get("error"), dict):
        seen["error"] = {k: (v[:300] if isinstance(v, str) else v) for k, v in body["error"].items()}
    for key in ("id", "object", "status", "model", "usage", "verification", "incomplete_details", "cancel_requested"):
        if key in body:
            seen[key] = body[key]
    if res.events:
        ordered: list[str] = []
        for event in res.events:
            if event["type"] not in ordered:
                ordered.append(event["type"])
        seen["stream_event_types"] = ordered
    if res.output_text:
        seen["output_text"] = res.output_text[:400]
    return seen


def _transient(res: Result, expect: dict[str, Any]) -> bool:
    expected = set(expect.get("status_in") or [])
    if "status" in expect:
        expected.add(expect["status"])
    return res.status in TRANSIENT and res.status not in expected


def run_claim(http: MossHTTP, claim: dict[str, Any], variables: dict[str, Any], phase: str,
              allow_tasks: bool) -> dict[str, Any]:
    record = {key: claim.get(key) for key in ("id", "area", "tier", "kind", "claim", "doc_url", "quote",
                                              "explored_before_tag", "prediction")}
    record["ran_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    steps_out: list[dict[str, Any]] = []
    record["steps"] = steps_out
    if any(step.get("reserve_usd") for step in claim["steps"]) and not allow_tasks:
        record["verdict"] = "SKIPPED"
        record["note"] = "creates a real task; run with --allow-tasks"
        return record

    local = dict(variables)
    results: dict[int, Result] = {}
    reserved: dict[str, float] = {}
    for number, step in enumerate(claim["steps"], start=1):
        name = step.get("name") or f"s{number}"
        out: dict[str, Any] = {"step": number, "name": name, "quote": step.get("quote"),
                               "doc_url": step.get("doc_url")}
        steps_out.append(out)
        when = step.get("when")
        if when:
            previous = results.get(when["step"])
            if previous is None or previous.status != when["status"]:
                out.update(verdict="SKIPPED", diffs=[f"when: step {when['step']} did not return {when['status']}"])
                continue
        try:
            request = expand(step["request"], local)
            expect = expand(step.get("expect") or {}, local)
        except KeyError as exc:
            out.update(verdict="SKIPPED", diffs=[f"missing variable {exc}"])
            continue
        if step.get("sleep_s"):
            time.sleep(step["sleep_s"])
        label = f"{claim['id']}.{name}"
        free = claim.get("cost") == "free"
        worst = float(step.get("reserve_usd") or step.get("worst_case_usd", 0.0 if free else 0.01))
        kwargs = dict(phase=phase, auth=request.get("auth", "valid"), headers=request.get("headers"),
                      json_body=request.get("json"), worst_case_usd=worst,
                      new_connection=bool(request.get("new_connection")))

        if request.get("burst"):
            count = int(request["burst"])
            with ThreadPoolExecutor(max_workers=count) as pool:
                batch = list(pool.map(
                    lambda i: http.request(request["method"], request["path"], label=f"{label}.b{i:02d}", **kwargs),
                    range(count)))
            histogram = Counter(r.status for r in batch)
            diffs = []
            for status, minimum in (expect.get("burst_min_status_count") or {}).items():
                if histogram.get(int(status), 0) < minimum:
                    diffs.append(f"burst: expected at least {minimum} replies with {status}, got {histogram.get(int(status), 0)}")
            limited = [r for r in batch if r.status == 429]
            for res in limited:
                diffs.extend(check(expect.get("burst_each_429") or {}, res))
            out["observed"] = {"status_histogram": {str(k): v for k, v in sorted(histogram.items())},
                               "sample_429": observe(limited[0]) if limited else None,
                               "sample_200": observe(next((r for r in batch if r.status == 200), batch[0]))}
            out["diffs"] = sorted(set(diffs))
            out["verdict"] = "OBSERVED" if not expect else ("DEVIATES" if diffs else "HOLDS")
            results[number] = batch[0]
            continue

        res = http.request(request["method"], request["path"], label=label, **kwargs)
        poll = step.get("poll")
        if poll and res.status == 200:
            task_id = res.get("id", None)
            if isinstance(task_id, str):
                res = tasks.wait(http, task_id, phase=phase, label=label + ".final",
                                 timeout_s=float(poll.get("timeout_s", 300)),
                                 interval_s=float(poll.get("interval_s", 3)),
                                 reserved_usd=reserved.get(task_id, 0.0))
        results[number] = res

        task_id = res.get("id", None)
        replayed = res.headers.get("idempotent-replayed", "").lower() == "true"
        if step.get("reserve_usd") and res.status in (200, 202) and isinstance(task_id, str) and not replayed:
            if task_id not in reserved:
                tasks.reserve(http.ledger, phase, task_id, float(step["reserve_usd"]))
                reserved[task_id] = float(step["reserve_usd"])
        if isinstance(res.final, dict) and res.get("status", None) in tasks.TERMINAL and res.get("object", None) == "task":
            tasks.settle(http.ledger, phase, res.final, reserved.get(str(task_id), 0.0))

        for variable, path in (step.get("save") or {}).items():
            value = res.get(path)
            if value is not MISSING:
                local[variable] = value

        out["observed"] = observe(res)
        if not expect:
            out.update(verdict="OBSERVED", diffs=[])
        elif _transient(res, expect):
            out.update(verdict="INCONCLUSIVE", diffs=[f"transient status {res.status}; run this claim again"])
        else:
            diffs = check(expect, res)
            out.update(verdict="DEVIATES" if diffs else "HOLDS", diffs=diffs)

    record["verdict"] = max((s["verdict"] for s in steps_out), key=RANK.__getitem__, default="SKIPPED")
    return record


def load_claims(path: Path) -> list[dict[str, Any]]:
    claims = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(claims, list):
        raise SystemExit(f"{path}: expected a YAML list of claims")
    return claims


def lint_claims(claims: list[dict[str, Any]], docs_text: str | None) -> list[str]:
    """Structural checks, plus: every quote must appear verbatim in the docs snapshot."""
    problems: list[str] = []
    normal = " ".join(docs_text.split()) if docs_text is not None else None
    seen: set[str] = set()

    def quote_ok(where: str, quote: Any) -> None:
        if quote is None:
            return
        if normal is not None and " ".join(str(quote).split()) not in normal:
            problems.append(f"{where}: quote not found verbatim in the docs snapshot: {str(quote)[:70]!r}")

    for claim in claims:
        cid = claim.get("id", "<no id>")
        if cid in seen:
            problems.append(f"{cid}: duplicate id")
        seen.add(cid)
        for key in set(claim) - CLAIM_KEYS:
            problems.append(f"{cid}: unknown claim key {key!r}")
        for key in ("id", "area", "tier", "kind", "cost", "claim", "steps"):
            if key not in claim:
                problems.append(f"{cid}: missing {key!r}")
        if claim.get("area") not in ("inference", "tasks"):
            problems.append(f"{cid}: area must be inference or tasks")
        if claim.get("tier") not in ("must", "should"):
            problems.append(f"{cid}: tier must be must or should")
        if claim.get("kind") not in ("claim", "probe"):
            problems.append(f"{cid}: kind must be claim or probe")
        if claim.get("cost") not in ("free", "cheap", "task"):
            problems.append(f"{cid}: cost must be free, cheap or task")
        if claim.get("kind") == "claim" and not claim.get("quote") and not all(s.get("quote") for s in claim.get("steps") or []):
            problems.append(f"{cid}: a claim needs a quote on the claim or on every step")
        if (claim.get("quote") or any(s.get("quote") for s in claim.get("steps") or [])) and not (
                claim.get("doc_url") or all(s.get("doc_url") for s in claim.get("steps") or [] if s.get("quote"))):
            problems.append(f"{cid}: a quote needs a doc_url")
        quote_ok(cid, claim.get("quote"))
        for number, step in enumerate(claim.get("steps") or [], start=1):
            where = f"{cid}.s{number}"
            for key in set(step) - STEP_KEYS:
                problems.append(f"{where}: unknown step key {key!r}")
            request = step.get("request") or {}
            for key in set(request) - REQUEST_KEYS:
                problems.append(f"{where}: unknown request key {key!r}")
            if "method" not in request or "path" not in request:
                problems.append(f"{where}: request needs method and path")
            if step.get("reserve_usd") and claim.get("cost") != "task":
                problems.append(f"{where}: reserve_usd is only for cost: task")
            quote_ok(where, step.get("quote"))
    return problems


def merge_results(path: Path, new_records: list[dict[str, Any]], run_id: str) -> dict[str, Any]:
    """Write results/claims.json, replacing the records that were run again and keeping the rest."""
    existing: dict[str, Any] = {"claims": []}
    if path.exists():
        existing = json.loads(path.read_text(encoding="utf-8"))
    by_id = {record["id"]: record for record in existing.get("claims", [])}
    for record in new_records:
        if record["verdict"] == "SKIPPED" and record["id"] in by_id:
            continue
        by_id[record["id"]] = record
    merged = {"run_id": run_id, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "claims": [by_id[key] for key in sorted(by_id)]}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(merged, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    with (path.parent / "claims-history.jsonl").open("a", encoding="utf-8") as handle:
        for record in new_records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return merged


def summarize(merged: dict[str, Any]) -> dict[str, Any]:
    """Counts for facts.json: per area and kind, how many claims got each verdict."""
    summary: dict[str, Any] = {}
    for record in merged.get("claims", []):
        bucket = summary.setdefault(record["area"], {}).setdefault(record["kind"], Counter())
        bucket[record["verdict"]] += 1
        bucket["total"] += 1
    return {area: {kind: dict(counts) for kind, counts in kinds.items()} for area, kinds in summary.items()}
