"""Command line entry point. Run from the repo root:  uv run python -m mossfr.cli <command>

Commands:
  doctor        check the environment and the credentials (free)
  lint-claims   check claims/claims.yaml, including every quote against the docs snapshot
  claims        run claims against the live API
  spent         print estimated spend by phase
  scan          look for the project id or key in the working tree (and git history)
  facts         build results/facts.json from results/*.json and the ledger
  lint-report   check the [f:...] number tags in a markdown file against results/facts.json
  strip-report  write a copy of a markdown file with the [f:...] tags removed
"""
from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

from . import claims as claims_mod
from . import facts as facts_mod
from .config import GLOBAL_CAP_USD, PHASE_CAPS_USD, RESULTS, ROOT, load_config
from .http import MossHTTP
from .ledger import Budget, Ledger
from .redact import scan_git_history, scan_tree

DOCS_SNAPSHOT = ROOT / ".research" / "llms-full.txt"
CLAIMS_FILE = ROOT / "claims" / "claims.yaml"


def make_http() -> MossHTTP:
    cfg = load_config()
    ledger = Ledger(RESULTS / "ledger.jsonl")
    return MossHTTP(cfg, ledger, Budget(ledger, GLOBAL_CAP_USD, PHASE_CAPS_USD), RESULTS / "raw")


def run_id() -> str:
    """One id per project checkout, so Idempotency-Keys repeat across reruns and never duplicate a task."""
    path = RESULTS / "run_id.txt"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(uuid.uuid4().hex[:10] + "\n", encoding="utf-8")
    return path.read_text(encoding="utf-8").strip()


def cmd_doctor(_args: argparse.Namespace) -> int:
    failures = 0

    def report(ok: bool, text: str) -> None:
        nonlocal failures
        failures += 0 if ok else 1
        print(("ok    " if ok else "FAIL  ") + text)

    report(sys.version_info[:2] == (3, 12), f"python 3.12 (running {sys.version.split()[0]})")
    gitignore = ROOT / ".gitignore"
    report(gitignore.exists() and ".env" in gitignore.read_text(encoding="utf-8").split(), ".gitignore lists .env")
    cfg = load_config()
    report(True, f"credentials loaded (project id: {len(cfg.project_id)} chars, project key: {len(cfg.project_key)} chars)")
    http = make_http()
    models = http.request("GET", "/v1/models", phase="smoke", label="doctor-models", auth="none", worst_case_usd=0.0)
    report(models.status == 200, f"network: GET /v1/models -> {models.status} {models.error or ''}")
    probe = http.request("GET", "/v1/tasks/task_" + "0" * 32, phase="smoke", label="doctor-auth", worst_case_usd=0.0)
    code = probe.get("error.code", None) or probe.get("error.type", None)
    if probe.status == 404:
        report(True, "credentials accepted and Tasks reachable (unknown task id -> 404)")
    elif probe.status == 403:
        report(False, f"credentials accepted but Tasks refused: {code}. Tasks is not enabled on this project.")
    elif probe.status == 401:
        report(False, "credentials rejected (401). Check MOSS_PROJECT_ID and MOSS_PROJECT_KEY in .env.")
    else:
        report(False, f"unexpected reply to the auth probe: {probe.status} {code} {probe.error or ''}")
    print(f"spent so far (estimate): ${http.ledger.spent():.4f} of ${GLOBAL_CAP_USD:.2f}")
    http.close()
    return 1 if failures else 0


def cmd_lint_claims(_args: argparse.Namespace) -> int:
    docs = DOCS_SNAPSHOT.read_text(encoding="utf-8") if DOCS_SNAPSHOT.exists() else None
    if docs is None:
        print(f"warning: {DOCS_SNAPSHOT} not found, quotes were not checked")
    all_claims = claims_mod.load_claims(CLAIMS_FILE)
    problems = claims_mod.lint_claims(all_claims, docs)
    for problem in problems:
        print("FAIL  " + problem)
    print(f"{len(all_claims)} claims, {len(problems)} problems")
    return 1 if problems else 0


def cmd_claims(args: argparse.Namespace) -> int:
    all_claims = claims_mod.load_claims(CLAIMS_FILE)
    problems = claims_mod.lint_claims(all_claims, None)
    if problems:
        print("claims.yaml has problems; run lint-claims")
        return 1
    results_path = RESULTS / "claims.json"
    done = {}
    if results_path.exists():
        done = {r["id"]: r["verdict"] for r in json.loads(results_path.read_text(encoding="utf-8"))["claims"]}
    wanted = set(args.ids.split(",")) if args.ids else None
    selected = [c for c in all_claims
                if c["area"] == args.area
                and (wanted is None or c["id"] in wanted)
                and (wanted is not None or args.tier == "all" or c["tier"] == args.tier)
                and (args.force or done.get(c["id"]) not in ("HOLDS", "DEVIATES", "OBSERVED"))]
    http = make_http()
    cfg = http.cfg
    variables = {"INDEX": cfg.index, "GYM": cfg.gym, "RUN": run_id(), "NONCE": uuid.uuid4().hex[:12],
                 "ZERO_TASK": "task_" + "0" * 32}
    phase = "claims-inference" if args.area == "inference" else "claims-tasks"
    records = []
    for claim in selected:
        record = claims_mod.run_claim(http, claim, variables, phase, args.allow_tasks)
        records.append(record)
        print(f"{record['verdict']:<13}{record['id']:<16}{claim['claim'][:70]}")
        for step in record["steps"]:
            for diff in step.get("diffs") or []:
                print(f"{'':13}{step['name']}: {diff}")
    merged = claims_mod.merge_results(results_path, records, variables["RUN"])
    print(json.dumps(claims_mod.summarize(merged), indent=1))
    print(f"spent so far (estimate): ${http.ledger.spent():.4f} of ${GLOBAL_CAP_USD:.2f}")
    http.close()
    return 0


def cmd_spent(_args: argparse.Namespace) -> int:
    ledger = Ledger(RESULTS / "ledger.jsonl")
    for phase, cap in PHASE_CAPS_USD.items():
        print(f"{phase:<18}${ledger.spent(phase):>8.4f}  of ${cap:.2f}")
    print(f"{'TOTAL':<18}${ledger.spent():>8.4f}  of ${GLOBAL_CAP_USD:.2f}")
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    cfg = load_config()
    secrets = [cfg.project_id, cfg.project_key]
    hits = scan_tree(ROOT, secrets)
    for hit in hits:
        print("SECRET FOUND IN  " + hit)
    history = scan_git_history(ROOT, secrets) if args.history else False
    if history:
        print("SECRET FOUND IN GIT HISTORY. Do not push. Revoke the key and rewrite the repo before any push.")
    print("scan clean" if not hits and not history else "scan FAILED")
    return 1 if hits or history else 0


def cmd_facts(_args: argparse.Namespace) -> int:
    facts: dict = {}
    for path in sorted(RESULTS.glob("*.json")):
        if path.name in ("facts.json", "claims.json"):
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("facts"), dict):
            facts[path.stem] = data["facts"]
    claims_path = RESULTS / "claims.json"
    if claims_path.exists():
        facts["claims"] = claims_mod.summarize(json.loads(claims_path.read_text(encoding="utf-8")))
    ledger = Ledger(RESULTS / "ledger.jsonl")
    rows = ledger.rows()
    facts["spend"] = {
        "total_usd": ledger.spent(),
        "by_phase": {phase: ledger.spent(phase) for phase in PHASE_CAPS_USD},
        "calls": sum(1 for row in rows if row.get("kind") == "call"),
        "tasks": sum(1 for row in rows if row.get("kind") == "task"),
    }
    target = RESULTS / "facts.json"
    target.write_text(json.dumps(facts, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {target.relative_to(ROOT)} with sections: {', '.join(sorted(facts))}")
    return 0


def cmd_lint_report(args: argparse.Namespace) -> int:
    facts = json.loads((RESULTS / "facts.json").read_text(encoding="utf-8"))
    text = Path(args.file).read_text(encoding="utf-8")
    errors = facts_mod.lint(text, facts)
    for error in errors:
        print("FAIL  " + error)
    if args.list_untagged:
        for context in facts_mod.untagged_numbers(text):
            print("untagged  ..." + context + "...")
    print(f"{len(errors)} problems")
    return 1 if errors else 0


def cmd_strip_report(args: argparse.Namespace) -> int:
    text = Path(args.file).read_text(encoding="utf-8")
    Path(args.out).write_text(facts_mod.strip(text), encoding="utf-8")
    print(f"wrote {args.out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mossfr")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor").set_defaults(func=cmd_doctor)
    sub.add_parser("lint-claims").set_defaults(func=cmd_lint_claims)
    p = sub.add_parser("claims")
    p.add_argument("--area", required=True, choices=["inference", "tasks"])
    p.add_argument("--tier", default="must", choices=["must", "should", "all"])
    p.add_argument("--ids", default="", help="comma-separated claim ids; overrides --tier")
    p.add_argument("--allow-tasks", action="store_true", help="allow claims that create real, billed tasks")
    p.add_argument("--force", action="store_true", help="run a claim again even if it already has a verdict")
    p.set_defaults(func=cmd_claims)
    sub.add_parser("spent").set_defaults(func=cmd_spent)
    p = sub.add_parser("scan")
    p.add_argument("--history", action="store_true")
    p.set_defaults(func=cmd_scan)
    sub.add_parser("facts").set_defaults(func=cmd_facts)
    p = sub.add_parser("lint-report")
    p.add_argument("file")
    p.add_argument("--list-untagged", action="store_true")
    p.set_defaults(func=cmd_lint_report)
    p = sub.add_parser("strip-report")
    p.add_argument("file")
    p.add_argument("out")
    p.set_defaults(func=cmd_strip_report)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
