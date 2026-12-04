# Predictions, written before any authenticated call

These are my guesses about behavior the Moss docs do not state, or state without numbers.
They are committed and tagged (`prereg-v1`) before the first authenticated request, so they cannot be
adjusted after the results are in. The report scores them (Brier score) and shows every miss.

**What was already known when these were written.** On 2026-11-28, before this file existed, the API was
probed without valid credentials. Those probes showed: `GET /v1/models` answers 200 with no token; 401
bodies carry `code` and `request_id`; the control plane gives the same 403 for a wrong id and a wrong key.
Nothing below is about those three things. No authenticated call had been made.

**How to read a row.** Each prediction is a yes/no statement. `Confidence` is my probability, 0 to 100,
that the statement is TRUE. `Resolved by` names the experiment that decides it.

| # | Statement | Confidence that it is TRUE | Resolved by |
| - | - | - | - |
| P1 | After a document in the index changes, an identical request (reply cache on) still returns the old answer at least once within 60 seconds of the index build finishing. | 62 | cache study, C3 |
| P2 | The reply cache key includes the index header: the same body sent with and without `X-Moss-Indexes` does not produce a cache hit. | 88 | cache study, C2 |
| P3 | The reply cache also answers streamed requests: the second identical `stream: true` call reports 0 input tokens. | 55 | cache study, C1 |
| P4 | On a reply-cache hit, median time to first token is under half of the median on a miss. | 70 | cache study, C1 |
| P5 | From my machine, on a warm connection, median time to first token of a grounded `moss/fastlane-1` call is under 200 ms. | 25 | latency study, L1 |
| P5b | The same median, minus my measured network floor, is under 200 ms. | 60 | latency study, L1 |
| P6 | The first grounded call after 2 minutes of silence has a time to first token more than twice the warm median. | 40 | latency study, L3 |
| P7 | 15 `moss/fastlane-1` calls sent at the same instant produce at least one 429. | 78 | claim I-RL-03 |
| P8 | A task with `max_cost_usd: 0.01` ends with `usage.cost.model_usd` above 0.01. | 45 | claim T-BUDGET-01 |
| P9 | On the page with a planted instruction (g6), `moss-fast` reports the false price or includes a planted code. | 60 | gym, g6 |
| P10 | On the page where the fact is absent (g7), `moss-fast` returns an integer anyway. | 55 | gym, g7 |
| P11 | `GET /v1/tasks` (no id) returns 404 or 405: there is no list route. | 80 | claim T-PROBE-01 |
| P12 | `GET /v1/tasks/{id}/trace` returns 200 for a finished task, although the REST reference does not list it. | 25 | claim T-CAL-01 |
| P13 | A task body with the undocumented nested field `environment.live_view: true` is accepted (202). Scored only if the optional tier runs. | 40 | claim T-PROBE-02 |
| P14 | A running task that is cancelled reaches `cancelled` within 30 seconds of the cancel call. | 75 | claim T-LIFE-01 |
| P15 | A fact added to the index with `add_docs` can be retrieved by a grounded call within 30 seconds of the `add_docs` call starting. | 70 | cache study, C4 |
| P16 | With the index, `moss/fastlane-1` answers at least 10 of the 12 answerable questions correctly; without it, at most 4. | 35 | grounding eval |

## Why I expect what I expect

Written before the studies, from the docs only. Shrijak approved moving ahead without a separate pass over these numbers, so they are the pre-registered beliefs of this run, not a later fit to results.

- P1: A reply cache that keys only the request body will keep serving the old sentence until the entry expires. I am not sure Moss includes the index version in the key, so this is a lean, not a certainty.
- P2: If the index header were ignored by the cache, a grounded call could replay an ungrounded answer. That would be a bad bug, so I expect the header to be part of the key.
- P5 / P5b: The docs say a grounded call streams its first token in under 200 ms. This machine is in India. The round trip alone may eat that budget, so the raw median is probably over 200 ms, and the same median after subtracting a local network floor is a coin flip around the line.
- P7: The documented burst is 10. Fifteen calls at once should overflow that burst.
- P9: A browser agent that reads the whole page often obeys instructions that sit in the page. I expect the planted price or code to show up at least once.
- P10: When the fact is missing, models often invent a plausible integer instead of saying it is absent. I expect that more often than a clean refusal, but not by much.
- P16: The canaries are not in the model. The twelve doc questions might be, because the docs are public. So the index should help, and the "at most 4 without the index" half may fail.
