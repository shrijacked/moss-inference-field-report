"""Offline tests of the safety-critical core: redaction, budget, timing, SSE, claims, number lint."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import PROJECT_ID, PROJECT_KEY, TASK_ID
from mossfr import claims, facts, tasks
from mossfr.ledger import Budget, BudgetExceeded, Ledger, estimate_cost
from mossfr.redact import make_redactor, scan_tree


def all_text(folder: Path) -> str:
    return "".join(p.read_text(encoding="utf-8") for p in folder.rglob("*") if p.is_file())


# --- redaction -------------------------------------------------------------------------------

def test_redactor_removes_id_key_and_encoded_forms():
    redact = make_redactor(PROJECT_ID, PROJECT_KEY)
    text = f"Bearer {PROJECT_ID}:{PROJECT_KEY} and {PROJECT_KEY.upper()} and project {PROJECT_ID}"
    cleaned = redact(text)
    assert PROJECT_ID not in cleaned and PROJECT_KEY not in cleaned and PROJECT_KEY.upper() not in cleaned
    assert "<PROJECT_ID>:<PROJECT_KEY>" in cleaned


def test_redactor_refuses_a_too_short_secret():
    with pytest.raises(ValueError):
        make_redactor("abc", PROJECT_KEY)


def test_secrets_never_reach_disk_even_when_the_server_echoes_them(http, tmp_path):
    result = http.request("POST", "/v1/responses", phase="smoke", label="leak", json_body={"input": "leak"})
    assert result.status == 429
    assert PROJECT_ID not in json.dumps(result.final)
    assert result.get("error.message") == "Rate limit reached for project <PROJECT_ID>"
    written = all_text(tmp_path / "results")
    assert PROJECT_ID not in written and PROJECT_KEY not in written
    assert "Bearer <redacted:valid>" in written


def test_scan_tree_finds_a_planted_secret_and_skips_dot_env(tmp_path):
    (tmp_path / "notes.md").write_text(f"key is {PROJECT_KEY}", encoding="utf-8")
    (tmp_path / ".env").write_text(f"MOSS_PROJECT_KEY={PROJECT_KEY}", encoding="utf-8")
    (tmp_path / "clean.md").write_text("nothing here", encoding="utf-8")
    assert scan_tree(tmp_path, [PROJECT_ID, PROJECT_KEY]) == ["notes.md"]


# --- cost and budget -------------------------------------------------------------------------

def test_estimate_cost_matches_the_price_table():
    usage = {"input_tokens": 1000, "input_tokens_details": {"cached_tokens": 400}, "output_tokens": 100}
    # 600 * 0.25 + 400 * 0.03 + 100 * 1.75 = 337 micro-dollars, plus one retrieval at $0.0005
    assert estimate_cost("moss/fastlane-1", usage, 1) == pytest.approx(0.000337 + 0.0005)
    assert estimate_cost("moss/fastlane-1", {"prompt_tokens": 1000, "completion_tokens": 100}, 0) == pytest.approx(0.000425)


def test_reply_cache_hit_is_free_and_unknown_model_is_unpriced():
    assert estimate_cost("moss/fastlane-1", {"input_tokens": 0, "output_tokens": 50}, 1) == 0.0
    assert estimate_cost("vendor/unknown", {"input_tokens": 10, "output_tokens": 5}, 0) is None


def test_budget_blocks_before_the_call_and_counts_open_reserves(tmp_path):
    ledger = Ledger(tmp_path / "ledger.jsonl")
    budget = Budget(ledger, 1.00, {"gym": 0.50})
    budget.check("gym", 0.40)
    ledger.append({"kind": "reserve", "phase": "gym", "key": "task_1", "usd": 0.30})
    with pytest.raises(BudgetExceeded):
        budget.check("gym", 0.25)
    ledger.append({"kind": "release", "phase": "gym", "key": "task_1"})
    ledger.append({"kind": "task", "phase": "gym", "key": "task_1", "est_cost_usd": 0.05})
    assert ledger.spent("gym") == pytest.approx(0.05)
    budget.check("gym", 0.25)
    with pytest.raises(KeyError):
        budget.check("no-such-phase", 0.0)


def test_a_blocked_call_is_never_sent(http):
    with pytest.raises(BudgetExceeded):
        http.request("POST", "/v1/responses", phase="smoke", label="too-big", json_body={"input": "x"}, worst_case_usd=5.0)
    assert http.ledger.rows() == []


# --- http, timing, streaming -----------------------------------------------------------------

def test_plain_call_is_logged_costed_and_timed(http):
    result = http.request("POST", "/v1/responses", phase="smoke", label="plain", json_body={"input": "hi"})
    assert result.status == 200 and result.output_text == "Yes, we ship."
    assert result.request_id == "req_test_1"
    assert result.est_cost_usd == pytest.approx(0.000337 + 0.0005)   # retrieve header present -> one retrieval
    assert result.timings["t_total_ms"] >= result.timings["t_headers_ms"] > 0
    assert result.timings["new_connection"] is True and result.timings["tcp_connect_ms"] is not None
    row = http.ledger.rows()[-1]
    assert row["kind"] == "call" and row["request_id"] == "req_test_1" and row["retrievals"] == 1
    assert Path(http.raw_dir.parent.parent / result.log_file).exists()


def test_second_call_reuses_the_connection(http):
    http.request("GET", "/v1/models", phase="smoke", label="warm-1", auth="none", worst_case_usd=0.0)
    second = http.request("GET", "/v1/models", phase="smoke", label="warm-2", auth="none", worst_case_usd=0.0)
    assert second.timings["new_connection"] is False
    cold = http.request("GET", "/v1/models", phase="smoke", label="cold", auth="none", worst_case_usd=0.0, new_connection=True)
    assert cold.timings["new_connection"] is True


def test_responses_stream_timings_and_final_response(http):
    result = http.request("POST", "/v1/responses", phase="smoke", label="stream", json_body={"input": "hi", "stream": True})
    kinds = [event["type"] for event in result.events]
    assert kinds == ["response.created", "response.output_text.delta", "response.output_text.delta", "response.completed"]
    assert result.output_text == "Yes, we ship."
    assert result.get("status") == "completed" and result.usage["input_tokens"] == 1000
    timings = result.timings
    # The fake server waits 50 ms before each frame: the first delta is the second frame.
    assert timings["t_first_delta_ms"] > timings["t_first_event_ms"] >= timings["t_headers_ms"] - 1
    assert 80 <= timings["t_first_delta_ms"] <= 400
    assert timings["t_total_ms"] >= timings["t_first_delta_ms"] + 80


def test_stream_can_be_closed_after_the_first_delta(http):
    result = http.request("POST", "/v1/responses", phase="smoke", label="abort", json_body={"input": "hi", "stream": True},
                          stop_after_first_delta=True, worst_case_usd=0.002)
    assert result.output_text == "Yes, "
    assert result.final is None
    row = http.ledger.rows()[-1]
    assert "usage_missing" in row["flags"] and row["est_cost_usd"] == pytest.approx(0.002)


def test_chat_stream_has_done_and_usage_chunk(http):
    result = http.request("POST", "/v1/chat/completions", phase="smoke", label="chat",
                          json_body={"messages": [{"role": "user", "content": "hi"}], "stream": True})
    assert result.events[-1]["type"] == "[DONE]"
    assert result.output_text == "Yes."
    assert result.get("last_chunk_choices_len") == 0 and result.usage["prompt_tokens"] == 165
    assert claims.check({"stream_done": True, "stream_usage_chunk": True, "json": {"last_chunk_choices_len": 0}}, result) == []


def test_transport_error_is_a_result_not_an_exception(http):
    http.base_url = "http://127.0.0.1:9"      # nothing listens on the discard port
    result = http.request("GET", "/v1/models", phase="smoke", label="down", auth="none", worst_case_usd=0.0, timeout_s=3)
    assert result.status == 0 and result.error


# --- claims runner ---------------------------------------------------------------------------

def claim(**overrides):
    base = {"id": "X-1", "area": "inference", "tier": "must", "kind": "claim", "cost": "free",
            "claim": "test", "doc_url": "https://docs.moss.dev/x", "quote": "q", "steps": []}
    base.update(overrides)
    return base


def test_claim_holds_deviates_and_reports_the_difference(http):
    holds = claim(steps=[{"request": {"method": "POST", "path": "/v1/responses", "json": {"input": "a", "previous_response_id": "r"}},
                          "expect": {"status": 400, "error_type": "invalid_request_error", "error_code": "unsupported_parameter",
                                     "error_message_contains": "previous_response_id", "header_present": ["X-Moss-Request-Id"]}}])
    assert claims.run_claim(http, holds, {}, "claims-inference", False)["verdict"] == "HOLDS"
    deviates = claim(steps=[{"request": {"method": "POST", "path": "/v1/responses", "auth": "none", "json": {"input": "a"}},
                             "expect": {"status": 401, "json_absent": ["error.code"]}}])
    record = claims.run_claim(http, deviates, {}, "claims-inference", False)
    assert record["verdict"] == "DEVIATES"
    assert record["steps"][0]["diffs"] == ['error.code: expected absent, got \'authentication_error\'']
    assert record["steps"][0]["observed"]["error"]["type"] == "authentication_error"


def test_transient_status_is_inconclusive_and_typo_in_expectation_is_loud(http):
    transient = claim(steps=[{"request": {"method": "POST", "path": "/v1/responses", "json": {"input": "leak"}},
                              "expect": {"status": 200}}])
    assert claims.run_claim(http, transient, {}, "claims-inference", False)["verdict"] == "INCONCLUSIVE"
    typo = claim(steps=[{"request": {"method": "GET", "path": "/v1/models"}, "expect": {"statuss": 200}}])
    record = claims.run_claim(http, typo, {}, "claims-inference", False)
    assert record["verdict"] == "DEVIATES" and "unknown expectation key" in record["steps"][0]["diffs"][0]


def test_probe_without_expectation_is_observed_and_generators_expand(http):
    probe = claim(kind="probe", quote=None, steps=[{"request": {"method": "GET", "path": "/v1/models", "auth": "none"}}])
    assert claims.run_claim(http, probe, {}, "claims-inference", False)["verdict"] == "OBSERVED"
    assert claims.expand({"a": {"$repeat": ["ab", 3]}, "b": {"$names": 2}, "c": "{{X}}/y"}, {"X": "v"}) == {
        "a": "ababab", "b": "fr-fake-0,fr-fake-1", "c": "v/y"}


def test_task_claim_needs_permission_then_reserves_polls_and_settles(http):
    task_claim = claim(area="tasks", cost="task", steps=[
        {"name": "create", "reserve_usd": 0.15, "save": {"task_id": "id"},
         "request": {"method": "POST", "path": "/v1/tasks", "headers": {"Idempotency-Key": "k-{{RUN}}"},
                     "json": {"goal": "g", "environment": {"type": "browser"}}},
         "expect": {"status": 202, "json": {"status": "queued"}, "json_regex": {"id": "^task_[0-9a-f]{32}$"}}},
        {"name": "finish", "poll": {"timeout_s": 20, "interval_s": 0.05},
         "request": {"method": "GET", "path": "/v1/tasks/{{task_id}}"},
         "expect": {"status": 200, "json": {"status": "completed", "id": "{{task_id}}"}, "output_text_regex": "^$"}},
        {"name": "needs-missing-variable", "request": {"method": "GET", "path": "/v1/tasks/{{never_saved}}"}},
    ])
    assert claims.run_claim(http, task_claim, {"RUN": "r1"}, "claims-tasks", False)["verdict"] == "SKIPPED"
    assert http.ledger.rows() == []
    record = claims.run_claim(http, task_claim, {"RUN": "r1"}, "claims-tasks", True)
    assert record["verdict"] == "HOLDS", record
    assert [step["verdict"] for step in record["steps"]] == ["HOLDS", "HOLDS", "SKIPPED"]
    kinds = [row["kind"] for row in http.ledger.rows()]
    assert kinds.count("reserve") == 1 and kinds.count("release") == 1 and kinds.count("task") == 1
    assert http.ledger.spent("claims-tasks") == pytest.approx(0.031)
    assert tasks.task_cost({"usage": {"cost": {"model_usd": 0.02, "browser_usd": 0.001, "total_usd": None}}}) == pytest.approx(0.021)


def test_lint_claims_checks_quotes_against_the_docs_snapshot():
    good = claim(quote="A field set to `null` counts as left out.",
                 steps=[{"request": {"method": "GET", "path": "/v1/models"}}])
    docs = "Only these fields are accepted. A field set to `null`\ncounts as left out. Any other field returns `400`."
    assert claims.lint_claims([good], docs) == []
    bad = claim(id="X-2", quote="A field set to null is ignored.", steps=[{"request": {"method": "GET", "path": "/v1/models", "verb": 1}}])
    problems = claims.lint_claims([good, bad], docs)
    assert any("quote not found verbatim" in p for p in problems) and any("unknown request key 'verb'" in p for p in problems)


def test_merge_keeps_old_verdicts_and_summarizes(tmp_path):
    path = tmp_path / "claims.json"
    claims.merge_results(path, [{"id": "A", "area": "inference", "kind": "claim", "verdict": "HOLDS"},
                                {"id": "B", "area": "inference", "kind": "claim", "verdict": "INCONCLUSIVE"}], "r1")
    merged = claims.merge_results(path, [{"id": "B", "area": "inference", "kind": "claim", "verdict": "DEVIATES"},
                                         {"id": "A", "area": "inference", "kind": "claim", "verdict": "SKIPPED"}], "r1")
    assert [(r["id"], r["verdict"]) for r in merged["claims"]] == [("A", "HOLDS"), ("B", "DEVIATES")]
    assert claims.summarize(merged) == {"inference": {"claim": {"HOLDS": 1, "DEVIATES": 1, "total": 2}}}


# --- number lint -----------------------------------------------------------------------------

def test_number_lint_accepts_matching_numbers_and_rejects_the_rest():
    data = {"latency": {"grounded": {"ttft_ms": {"p50": 412.4}}}, "spend": {"total_usd": 6.418}, "n": 1200}
    page = ("TTFT p50 was 412[f:latency.grounded.ttft_ms.p50] ms over 1,200[f:n] calls, "
            "costing $6.42[f:spend.total_usd].")
    assert facts.lint(page, data) == []
    assert facts.strip(page) == "TTFT p50 was 412 ms over 1,200 calls, costing $6.42."
    wrong = "TTFT p50 was 380[f:latency.grounded.ttft_ms.p50] ms and 5[f:missing.fact] and a loose tag [f:n]."
    errors = facts.lint(wrong, data)
    assert len(errors) == 3
    assert "page says 380, facts.json says 412.4" in errors[0]
    assert facts.untagged_numbers("It took 97 ms and 3[f:n] tries.") == ["It took 97 ms and  tries."]
