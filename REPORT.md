# Moss Inference field report

This is the work sample Sri asked for on 2026-11-25: use Moss Inference, say what is true, and show the runs. The method was fixed before the studies. `claims/claims.yaml` quotes the docs. `PREDICTIONS.md` was tagged `prereg-v1` before the studies. One credential check ran before that tag. It is described in `DEVIATIONS.md`. Logs are under `results/raw/`. Estimated spend is $0.2108.

## How to check this

Clone the repo. `uv run pytest` and `uv run python -m mossfr.cli lint-claims` run offline. A live claim is `uv run python -m mossfr.cli claims --area inference --ids I-RETR-05`. The tag `prereg-v1` freezes the claims, the gym answers and the predictions. Later commits do not edit those expectations.

## Findings

| id | what happened | request or log |
| --- | --- | --- |
| I-RETR-05 | An index that is not in the project is 400 `index_not_found`, not 403 | `2e47e670b0a94326b5a18f353bcaeb4a` |
| I-AUTH-04 | A 401 body includes `error.code`, which the errors table leaves blank | `fbadb89090834f64b811490cf789b426` |
| Tasks | Signup credit cannot create a task. `moss-fast` is `model_not_enabled`. `moss/fastlane-1` is not a task model | `0b6b0da1c2264dacb081772a842adb81` |
| T-PROBE-01 | `GET /v1/tasks` returns 200 and a list. The reference does not document a list route | `9fdc487a37ef47cd94e62c44570cf694` |
| Cache C3 | After an index edit, the reply cache served the old answer 6 times. The first fresh answer was at 32.59 s. `X-Moss-Cache: off` was fresh on the next call | `results/cache.json` |
| Cache C4 | `add_docs` returned in 4.51 s. A grounded call did not see the new fact until 61.3 s after the call started | `results/cache.json` |
| I-RL-03 | 15 calls at once: 14 succeeded and 1 was 429. Limit headers on ordinary calls said 300, not the 120 in the first column of the docs table | `e5563a45972344b8a845a2deecc5b7a8` |

Details and the smaller notes are in `findings.md`.

## Docs as a contract

Inference claims: 40 hold, 3 deviate, out of 43. Two of the three deviations are a bad proxy in the claim (input tokens under 60). The search really was skipped: the canary port was not in the answer, and `x-moss-retrieve-ms` was 0. The third, I-RETR-05, is a real status mismatch.

Tasks claims that do not create a task: 12 hold out of 15. The three that create a task deviate because create returned 400 before a task existed. Validation of goal length, runtime bounds, body size 413, and unknown fields all held.

Most of the written contract holds. That is a result, not a lack of one.

## Inference

The index `fieldreport` is 19 doc pages, 189 chunks, and 3 canaries. The build took 13.06 s.

Grounding, cache off, same questions with and without the index:

| | with index | without index |
| --- | --- | --- |
| Doc questions correct, of 12 | 8 | 0 |
| Canaries correct, of 3 | 3 | 0 |
| Unanswerable questions where the model said it did not know, of 4 | 4 | 4 |

The misses with the index were "how many indexes per request", "default task model", "status for a body over 4 MB", and "how long an idempotency key lasts". The model said it did not know. The canaries, which are not in the public docs, were all answered. Without the index it answered none of the 12 and none of the canaries, and it abstained on all four questions that are not in the docs. Retrieval median on those calls was 10.2 ms.

Latency, from this machine (IST, city not recorded), warm connection, streamed `moss/fastlane-1`, cache off. The floor is the median time for the same connection to return the headers of an unauthenticated `GET /v1/models`. Subtracting it removes most of the network round trip but not all server overhead.

| | p50 |
| --- | --- |
| Grounded time to first token, n=59 | 413.7 ms |
| Ungrounded time to first token | 368.4 ms |
| Network floor | 337.6 ms |
| Grounded TTFT minus floor | 76.1 ms |
| Grounded minus ungrounded | 45.3 ms |
| Server `x-moss-retrieve-ms` | 10.2 ms |
| `x-envoy-upstream-service-time` | 72.0 ms |

The docs say a grounded call streams its first token in under 200 ms. From this network the client sees 413.7 ms. After the floor, 76.1 ms is left. The search itself is about 10.2 ms. After 120 s of silence the p50 was 1.569 times the warm grounded p50, not twice.

Reply cache, ten streamed pairs: the second call was a hit 10 times out of 10. Hit p50 was 362.7 ms against a miss p50 of 392.3 ms. From here the cache does not halve time to first token. The network is most of both numbers.

What the key includes, one nonce: the repeat with no index was a hit (1). The same body with `X-Moss-Indexes` was not a hit (0). A different `X-Request-Id` was still a hit (1). Changing `max_output_tokens` from 48 to 49 was a miss (0).

Freshness is the part I would ship a fix for. Updating the Zephyr canary took 6.69 s inside `add_docs`. For the next 32.59 s the identical cached request still said 03:40, and all 6 of those stale answers were cache hits (6). One call with the cache off returned 04:15. A brand new fact was not grounded until 61.3 s after `add_docs` started, even though `add_docs` itself returned in 4.51 s. The mutation returning is not the same as a grounded call seeing the document.

## Tasks

The browser gym is published and the pages return 200. No task ran.

`moss-fast` on the signup credit returns 400 `model_not_enabled`. The message says free credit covers Moss models only, and points at Settings, Billing. The same refusal hit `moss-fast-beta`, `moss-balanced-handoff`, `openai/gpt-6-luna` and `anthropic/claude-haiku-5.5`. `moss/fastlane-1` is the model this credit does run, and Tasks rejects it with `model_not_found` and a list of task models. Of 26 task creates, 0 were accepted and 11 were `model_not_enabled`. The other creates are the validation claims, which behaved as documented.

So I cannot report a gym table, a cancel time, or a budget overshoot. Those claims stopped at create. `GET /v1/tasks` did answer, with a list, which is the undocumented route above.

## The build that did not get to run

The loop I wanted: a grounded miss creates a browser task, the quote is checked against the page, the fact is written into the index, and the same question is asked again.

Both questions missed, as they should. Zephyr firmware date: first ask was a miss (1). Halcyon port: first ask was a miss (1). Both task creates returned 400 `model_not_enabled`. Nothing was written (0 and 0). The poison sentence on the Halcyon page was not tested, because there was no task and no write.

The loop is implemented in `scripts/learn.py`. It stops when the gate does not pass. On this account the gate is the billing flag, before the browser starts.

## Predictions

11 predictions could be scored. Brier score 0.2304. The confidence was on the right side of 50 for 8 of them.

I expected the raw client latency to miss 200 ms, and it did. I expected the figure after the network floor to land under 200 ms, and it did. I expected the index header to be part of the cache key, and it is. I expected streamed calls to cache, and all 10 second calls hit. I expected a stale answer after an index edit, and there were 6.

I was wrong that a cache hit would be under half the miss time. The two medians are 362.7 and 392.3. I was wrong that two minutes of silence would more than double time to first token. I was wrong that a new fact would be searchable within 30 s of `add_docs` starting. I was wrong that `GET /v1/tasks` would be 404 or 405. I was wrong that the index would get at least 10 of the 12 doc questions. It got 8, and without the index it got 0, which is the half I did expect.

Six predictions had no experiment, because no task was allowed to start.

## What I would change first

1. Say, on the signup screen and in the Tasks page, that browser tasks do not run on signup credit, and name the model that does run. The 400 is accurate and late.
2. Invalidate the reply cache when the index version changes, or put the index version in the cache key. A grounded product that serves 03:40 for 32.59 s after the document says 04:15 will ship stale policy answers. `X-Moss-Cache: off` already sees the new text. The bug is the key, not the search.
3. Do not treat `add_docs` returning as "searchable". This run still needed 61.3 s from the start of the call. Return the version, and let the caller wait until a grounded read sees it.
4. Make I-RETR-05 a 403, or change the sentence that says 403. Today it is 400 `index_not_found`.
5. Put `code` on the 401 row of the errors table, and document `GET /v1/tasks`.

## Portal

Looked at on Dec 5. Home lists `fieldreport` at 192 documents, which matches the build. The setup list is 3 of 5: choose a model and write a system prompt are still open after the API calls. "Build an agent" says coming soon, while Tasks is already a page in the sidebar.

Analytics is the page that shows this work: 379 requests, first token 58 ms, end-to-end p50 150 ms and p95 208 ms, 186 retrievals, spend $0.14, success 99.7%. The Usage page for the same dates has 0 rows. Logs & Traces was still on "Loading requests" when the screen was captured. Configure pastes the project id into the sample and leaves the key as the placeholder text. Models unlocks `moss/fastlane-1` only. Every other row says top up to unlock. `moss-fast`, `moss-balanced` and `moss-advanced` are not on that list. The Tasks page is an empty table, 0 rows, with a New task button. That matches the API: no create was accepted, so the gym pages were never opened by their browser.

The portal's 58 ms first token is not the client's 413.7 ms. The portal's $0.14 is not the harness estimate of $0.2108. The portal's 379 requests are not the harness's 487 calls. The calls include model lists, refused requests and task creates. The portal does not say which clock or which calls it kept.

## Not tested

The gym pages were not opened by a Moss browser. Cancel latency, the $0.01 budget cap, tool traces, and the poison-instruction case did not run. Latency is one client location. The reply-cache sample for hits is 10 pairs. The starting balance in `results/portal_start.json` is the $10 in the email. Billing itself was not opened. Analytics is the spend figure from the product.

## Spend

Estimated ledger total $0.2108 across 487 calls and 0 tasks. The cap in the harness is $8.50. No phase cap was hit.
