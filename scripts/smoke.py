"""Two paid calls: one plain response, one stream. Prints status and timings only."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mossfr.cli import make_http


def main() -> None:
    http = make_http()
    body = {
        "model": "moss/fastlane-1",
        "input": "Reply with the single word: ok",
        "max_output_tokens": 16,
    }
    first = http.request(
        "POST", "/v1/responses", phase="smoke", label="smoke-1", json_body=body, worst_case_usd=0.02
    )
    print(
        "smoke-1",
        first.status,
        first.request_id,
        first.usage,
        first.est_cost_usd,
        first.timings,
        first.output_text[:80],
    )
    second = http.request(
        "POST",
        "/v1/responses",
        phase="smoke",
        label="smoke-2",
        json_body={**body, "stream": True},
        worst_case_usd=0.02,
    )
    print("smoke-2", second.status, second.request_id, [e.get("type") for e in second.events])
    http.close()


if __name__ == "__main__":
    main()
