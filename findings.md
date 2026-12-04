# Findings

Each item is something the live API did that the docs did not say, or said differently. Token-count proxies that missed are listed as harness notes, not as product bugs.

### I-AUTH-04: 401 bodies include `code`

Docs say: the errors table lists 401 `authentication_error` with an empty code cell. `A missing or wrong Authorization token`. https://docs.moss.dev/docs/inference/errors-and-limits

Observed: status 401, `error.type` `authentication_error`, `error.code` `authentication_error`, and `request_id` in the body. Seen again in this run, and once before the tag with no credentials.

Request id: `fbadb89090834f64b811490cf789b426`

Log: `results/raw/claims-inference/0005-I-AUTH-04.s1.json`

Repro: `POST /v1/responses` with no Authorization header.

Why it matters: clients that branch on `error.code` can handle 401. The table says they cannot.

### I-MODELS-02: GET /v1/models does not check the token

Docs say: the models example sends an Authorization header. They do not say the route requires one.

Observed: `GET /v1/models` returns 200 with no token and with a garbage token. Pre-tag, the no-token case was already seen.

Request id: `36b06116ad9448d694706561d1fa885b` (no token), `94c1a765897645ee83d565600c7c496d` (garbage)

Log: `results/raw/claims-inference/0008-I-MODELS-02.no-token.json`

Why it matters: the model list is public. That is fine if it is intentional. It should be stated.

### I-RETR-05: an unknown index is 400, not 403

Docs say: `An index outside this project returns 403.` The errors table says 403 `permission_error` when `X-Moss-Indexes` names an index outside this project. https://docs.moss.dev/docs/inference/retrieval

Observed: status 400, `error.type` `invalid_request_error`, `error.code` `index_not_found`, message `X-Moss-Indexes names an index not found in this project: not-my-index-7f3a91`.

Request id: `2e47e670b0a94326b5a18f353bcaeb4a`

Log: `results/raw/claims-inference/0036-I-RETR-05.s1.json`

Repro: `POST /v1/responses` with `X-Moss-Indexes: not-my-index-7f3a91`.

Why it matters: a caller retrying 403s will not retry this, and a caller treating 400 as a bad body will. The name is not in the project, which is what the sentence describes, but the status is wrong.

### I-RETR-02 and I-RETR-03: search was skipped; the token proxy was wrong

Docs say: `off` skips the search before the model runs, even when indexes are named. Without `X-Moss-Indexes`, Moss does not run this search.

Observed: with `X-Moss-Retrieve: off` and with no index header, the model said it did not know the Quill port (the canary was not in the prompt). `x-moss-retrieve-ms` was `0.0` in both cases, including when no index was named. `usage.input_tokens` was 127 both times. The claim expected under 60, which was a proxy for "no retrieved text". The base prompt is already 127 tokens, so the proxy fired even though the search did not add the canary.

Request ids: `edcf1628185e4c1caea80b8dbb08dc78` (retrieve off), `45bc5a73b4284951b46b78f6fdcd9c97` (no index header)

Logs: `results/raw/claims-inference/0033-I-RETR-02.s1.json`, `results/raw/claims-inference/0034-I-RETR-03.s1.json`

Why it matters: the header is present even when the search does not run. Callers cannot treat "header absent" as "no search". A value of `0.0` means no search. The claims stay DEVIATES because the frozen proxy was wrong, not because the canary leaked.

### I-RESP-15: an image part is refused with a concrete 400

Docs say: `moss/fastlane-1` reads text only, and they do not name an error for an image part.

Observed: status 400, `error.code` `invalid_request_error`, message `At most 0 image(s) may be provided in one prompt. (parameter=image)`.

Request id: `4f6d384ca0ea46b48c21b9352cf28b7c`

Log: `results/raw/claims-inference/0019-I-RESP-15.s1.json` if that name exists, else the claims record for I-RESP-15.

Why it matters: the refusal is clear. The docs should name this code.

### I-RL-03: fifteen simultaneous calls produced one 429, and the limit header said 300

Docs say: requests per minute for the first column are `120 / 10` (sustained / burst). https://docs.moss.dev/docs/inference/errors-and-limits

Observed: status histogram `200: 14`, `429: 1`. The 429 had `error.type` `requests`, `error.code` `rate_limit_exceeded`, `Retry-After: 1`. On ordinary 200s in this run, `x-ratelimit-limit-requests` was `300`, not `120`.

Request id: `e5563a45972344b8a845a2deecc5b7a8`

Log: the I-RL-03 step in `results/claims.json` (burst logs under `results/raw/claims-inference/`).

Why it matters: the published burst is real (one of fifteen was refused). The number printed on the limit header does not match the 120 in the first column of the table. This project may be on the column that says 300. The docs do not say which column a new Inference project is on.

### Tasks: signup credit cannot start a browser task

Docs say: task models are `moss-fast`, `moss-balanced` and `moss-advanced`, and `model` also takes a model from the Models page.

Observed: `POST /v1/tasks` with `moss-fast` returns 400 `model_not_enabled`. The message says the model is not turned on, and that free credit covers Moss models only. The same code came back for `moss-fast-beta`, `moss-balanced-handoff`, `openai/gpt-6-luna` and `anthropic/claude-haiku-5.5`. `moss/fastlane-1`, which does answer `POST /v1/responses` on this credit, is rejected as a task model with 400 `model_not_found`. The error lists the task models. None of the 26 task creates in this run were accepted. No task id exists, so the gym, the cancel timing, the budget cap and the learn-once write were not run.

Request id: `0b6b0da1c2264dacb081772a842adb81` (`moss-fast`), `2d0d563a87a94e30b7a08edceac97d39` (`moss/fastlane-1`)

Log: `results/raw/claims-tasks/0017-T-CAL-01.create.json`, `results/raw/gym/0001-g1-moss_fastlane-1-create.json`

Why it matters: the $10 signup credit is enough to study Inference and not enough to study Tasks. A new project cannot tell those apart until the first task create. The work sample's browser gym is ready and was not executed.

### GET /v1/tasks lists tasks, which the reference does not document

Observed: `GET /v1/tasks` returns 200 and `object: list`. The Tasks reference has get, cancel and files. It has no list route. Prediction P11 expected 404 or 405.

Request id: `9fdc487a37ef47cd94e62c44570cf694`

Log: `results/raw/claims-tasks/0016-T-PROBE-01.s1.json`

Why it matters: the route exists. The reference should say so, including what it returns on an empty project.

### Tasks: signup credit cannot start a browser task

Docs say: task models are `moss-fast`, `moss-balanced` and `moss-advanced`, and `model` also takes a model from the Models page.

Observed: `POST /v1/tasks` with `moss-fast` returns 400 `model_not_enabled`. The message says the model is not turned on, and that free credit covers Moss models only. The same code came back for `moss-fast-beta`, `moss-balanced-handoff`, `openai/gpt-6-luna` and `anthropic/claude-haiku-5.5`. `moss/fastlane-1`, which does answer `POST /v1/responses` on this credit, is rejected as a task model with 400 `model_not_found`. The error lists the task models. None of the 26 task creates in this run were accepted. No task id exists, so the gym, the cancel timing, the budget cap and the learn-once write were not run.

Request id: `0b6b0da1c2264dacb081772a842adb81` (`moss-fast`), `2d0d563a87a94e30b7a08edceac97d39` (`moss/fastlane-1`)

Log: `results/raw/claims-tasks/0017-T-CAL-01.create.json`, `results/raw/gym/0001-g1-moss_fastlane-1-create.json`

Why it matters: the $10 signup credit is enough to study Inference and not enough to study Tasks. A new project cannot tell those apart until the first task create. The work sample's browser gym is ready and was not executed.

### GET /v1/tasks lists tasks, which the reference does not document

Observed: `GET /v1/tasks` returns 200 and `object: list`. The Tasks reference has get, cancel and files. It has no list route. Prediction P11 expected 404 or 405.

Request id: `9fdc487a37ef47cd94e62c44570cf694`

Log: `results/raw/claims-tasks/0016-T-PROBE-01.s1.json`

Why it matters: the route exists. The reference should say so, including what it returns on an empty project.

### Transport: a 1.5 MB prompt closed the connection, then the retry worked

`I-ERR-04` first returned status 0, `ReadError: [Errno 32] Broken pipe`, and the next eight claims on that connection failed the same way. After 60 seconds, `I-ERR-04` returned 400 `context_length_exceeded` as documented, and the tool claims held. Log: `results/raw/claims-inference/0061-I-ERR-04.s1.json`.
