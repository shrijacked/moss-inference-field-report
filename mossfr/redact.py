"""Secret redaction. Everything read from the network passes through here before it is
parsed, stored or printed, so no later code can leak the project id or key."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Callable
from urllib.parse import quote

MIN_SECRET_LEN = 6
SKIP_DIRS = {".git", ".venv", "venv-mossfr", "node_modules", "__pycache__", ".pytest_cache"}
SKIP_FILES = {".env"}
# Two UUIDs joined by a colon: the shape of a Moss bearer token when both parts are UUIDs.
GENERIC_BEARER = re.compile(rb"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)


def _variants(value: str) -> list[str]:
    seen: list[str] = []
    for candidate in (value, value.lower(), value.upper(), quote(value, safe="")):
        if candidate not in seen:
            seen.append(candidate)
    return seen


def make_redactor(project_id: str, project_key: str) -> Callable[[str], str]:
    """Return a function that replaces the project id and key with placeholders."""
    for name, value in (("project id", project_id), ("project key", project_key)):
        if len(value) < MIN_SECRET_LEN:
            raise ValueError(f"{name} is shorter than {MIN_SECRET_LEN} characters; refusing to build a redactor")
    pairs: list[tuple[str, str]] = []
    # Key first: if the id happened to be a substring of the key, the key must still vanish whole.
    for value, tag in ((project_key, "<PROJECT_KEY>"), (project_id, "<PROJECT_ID>")):
        for variant in _variants(value):
            pairs.append((variant, tag))

    def redact(text: str) -> str:
        for value, tag in pairs:
            if value in text:
                text = text.replace(value, tag)
        return text

    return redact


def scan_tree(root: Path, secrets: list[str]) -> list[str]:
    """Return the files under root that contain a secret or a bearer-shaped token."""
    needles = [v.encode() for s in secrets if s for v in _variants(s)]
    hits: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name in SKIP_FILES:
            continue
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        data = path.read_bytes()
        if any(n in data for n in needles) or GENERIC_BEARER.search(data):
            hits.append(str(path.relative_to(root)))
    return hits


def scan_git_history(root: Path, secrets: list[str]) -> bool:
    """True when any commit on any branch contains a secret or a bearer-shaped token."""
    proc = subprocess.run(["git", "log", "-p", "--all"], cwd=root, capture_output=True, check=False)
    data = proc.stdout
    needles = [v.encode() for s in secrets if s for v in _variants(s)]
    return any(n in data for n in needles) or bool(GENERIC_BEARER.search(data))
