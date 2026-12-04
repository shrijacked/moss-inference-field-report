"""Constants and configuration. The only place prices and budget caps live."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results"
BASE_URL = "https://inference.moss.dev"

# USD per 1M tokens: (input, cached input, output).
# Source: https://docs.moss.dev/docs/inference/models, prices as of 2026-11-05.
PRICES = {
    "moss/fastlane-1": (0.25, 0.03, 1.75),
    "openai/gpt-6-luna": (0.10, 0.01, 0.50),
    "anthropic/claude-haiku-5.5": (0.10, 0.01, 0.50),
    "google/gemini-3.5-flash-lite": (0.30, 0.03, 2.50),
}
RETRIEVAL_USD = 0.0005  # $0.50 per 1k retrievals

# The sign-up credit is $10. The harness refuses to pass $8.50 of estimated spend.
GLOBAL_CAP_USD = 8.50
PHASE_CAPS_USD = {
    "smoke": 0.05,
    "claims-inference": 0.50,
    "grounding": 0.10,
    "latency": 1.00,
    "cache": 0.30,
    "claims-tasks": 0.80,
    "gym": 3.50,
    "learn": 1.20,
    "extras": 0.60,
}


@dataclass(frozen=True)
class Config:
    project_id: str
    project_key: str
    index: str = "fieldreport"
    gym: str = "https://shrijacked.github.io/moss-inference-field-report"


def read_env_file(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines. No shell expansion. Quotes around the value are stripped."""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def load_config(env_path: Path | None = None) -> Config:
    """Read .env first, then let real environment variables override it."""
    values = read_env_file(env_path or ROOT / ".env")
    for key in ("MOSS_PROJECT_ID", "MOSS_PROJECT_KEY", "MOSSFR_INDEX", "MOSSFR_GYM"):
        if os.environ.get(key):
            values[key] = os.environ[key]
    project_id = values.get("MOSS_PROJECT_ID", "")
    project_key = values.get("MOSS_PROJECT_KEY", "")
    if not project_id or not project_key:
        raise SystemExit(
            "MOSS_PROJECT_ID and MOSS_PROJECT_KEY must both be set in .env. "
            "Moss needs two values: Authorization: Bearer <project_id>:<project_key>."
        )
    return Config(
        project_id=project_id,
        project_key=project_key,
        index=values.get("MOSSFR_INDEX") or "fieldreport",
        gym=(values.get("MOSSFR_GYM") or Config.gym).rstrip("/"),
    )
