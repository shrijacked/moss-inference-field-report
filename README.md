# Moss Inference field report

A work sample for Moss. The docs are treated as a contract: each claim in `claims/claims.yaml` quotes one sentence and names the request that tests it. Predictions in `PREDICTIONS.md` were written before the studies. Logs and numbers live under `results/`.

## Run the offline checks

```bash
export UV_PROJECT_ENVIRONMENT=venv-mossfr
uv sync --python 3.12 --group dev
uv run pytest -q
uv run python -m mossfr.cli lint-claims
```

Live studies need `MOSS_PROJECT_ID` and `MOSS_PROJECT_KEY` in a gitignored `.env` (`Authorization: Bearer <project_id>:<project_key>`). Do not commit that file.

## Layout

| Path | What it is |
| --- | --- |
| `mossfr/` | HTTP harness: budget, redaction, timing, ledger |
| `claims/claims.yaml` | Docs claims, frozen by the tag `prereg-v1` |
| `gym/tasks.yaml` | Tasks gym: known answers, one obstacle per page |
| `docs/` | Gym pages (GitHub Pages) |
| `PREDICTIONS.md` | Yes/no predictions, frozen by the same tag |
| `scripts/` | Studies (written as they are run) |
| `results/` | Raw logs, ledger, measured facts |
| `REPORT.md` | Findings, every measured number tied to a log |

## How this was made

The experiments were designed up front and pre-registered. The harness was written and run with AI coding agents. The one-pager, when it is sent, is Shrijak Kumar's own writing from the evidence. One credential probe (`GET` of a task id of all zeros) was logged before the `prereg-v1` tag; it only checked that the key was accepted and that Tasks answered 404. No claim, gym answer, or prediction was edited after a study result.
