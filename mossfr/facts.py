"""Number lint: no measured number reaches a published page unless results/facts.json backs it.

In a draft, every measured number is followed at once by a tag naming its fact:

    Median time to first token was 412[f:latency.grounded_warm.ttft_ms.p50] ms.

lint() checks that each tag resolves to a number in facts.json and that the number written
equals the fact, rounded to the decimals shown. strip() removes the tags for publishing.
Fact keys must not contain dots, because a dot separates path parts.
"""
from __future__ import annotations

import re
from typing import Any

from .http import MISSING, lookup

TAGGED = re.compile(r"(?P<num>-?\d[\d,]*(?:\.\d+)?)\[f:(?P<path>[\w.\-/]+)\]")
ANY_TAG = re.compile(r"\[f:[^\]]*\]")
BARE = re.compile(r"(?<![\w.\-/\[:])\d[\d,]*(?:\.\d+)?(?![\w\[])")


def lint(markdown: str, facts: dict[str, Any]) -> list[str]:
    """Return one line per tag that is malformed, unresolved or disagrees with facts.json."""
    errors: list[str] = []
    good_spans = set()
    for match in TAGGED.finditer(markdown):
        good_spans.add(match.end())
        shown = match["num"].replace(",", "")
        decimals = len(shown.split(".")[1]) if "." in shown else 0
        value = lookup(facts, match["path"])
        if value is MISSING or isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append(f"{match[0]}: no numeric fact at {match['path']}")
        elif abs(float(value) - float(shown)) > 0.5 * 10 ** (-decimals) + 1e-9:
            errors.append(f"{match[0]}: page says {shown}, facts.json says {value}")
    for match in ANY_TAG.finditer(markdown):
        if match.end() not in good_spans:
            errors.append(f"{match[0]}: tag is not directly after a number")
    return errors


def strip(markdown: str) -> str:
    """Remove every [f:...] tag."""
    return ANY_TAG.sub("", markdown)


def untagged_numbers(markdown: str) -> list[str]:
    """Numbers with no tag, each with a little context, for a human to review."""
    cleaned = TAGGED.sub("", markdown)
    found = []
    for match in BARE.finditer(cleaned):
        start, end = max(match.start() - 30, 0), min(match.end() + 30, len(cleaned))
        found.append(cleaned[start:end].replace("\n", " "))
    return found
