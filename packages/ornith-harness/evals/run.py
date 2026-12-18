#!/usr/bin/env python3
"""Eval runner for ornith-harness ask (pattern adapted from the MIT
ornith-harness evals/: scorers read real state — answer text + evidence
counts — never the model's self-summary).

Usage:
  python3 evals/run.py [--repeat 3] [--filter substring] [--out results.json]
Exit code 0 iff every selected task passed at least once.
"""

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
HARNESS = HERE.parent / "harness.py"


def score(task: dict, out: dict) -> tuple[bool, list[str]]:
    answer = out.get("answer", "")
    evidence = out.get("evidence", {})
    failures: list[str] = []
    low = answer.lower()
    for group in task.get("contains_any", []):
        if not any(alt.lower() in low for alt in group):
            failures.append(f"missing any of {group}")
    pattern = task.get("regex")
    if pattern and not re.search(pattern, answer):
        failures.append(f"regex not found: {pattern}")
    if len(evidence.get("rag", [])) < task.get("min_rag", 0):
        failures.append(f"rag hits {len(evidence.get('rag', []))} < min_rag {task.get('min_rag', 0)}")
    if len(evidence.get("memory", [])) < task.get("min_memory", 0):
        failures.append(f"memory hits {len(evidence.get('memory', []))} < min_memory {task.get('min_memory', 0)}")
    return (not failures), failures


def run_once(task: dict, timeout: float = 600) -> dict:
    proc = subprocess.run(
        [sys.executable, str(HARNESS), "ask", task["question"], "--json"],
        capture_output=True, text=True, timeout=timeout,
    )
    if proc.returncode != 0:
        return {"ok": False, "failures": [f"harness exit {proc.returncode}: {proc.stderr[-300:]}"]}
    try:
        out = json.loads(proc.stdout)
    except Exception as exc:
        return {"ok": False, "failures": [f"unparseable harness output: {exc}"]}
    ok, failures = score(task, out)
    return {"ok": ok, "failures": failures,
            "evidence_counts": {k: len(v) for k, v in out.get("evidence", {}).items()
                                if isinstance(v, list)}}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tasks", default=str(HERE / "tasks.json"))
    ap.add_argument("--filter", default="", help="only tasks whose id contains this")
    ap.add_argument("--repeat", type=int, default=1, help="attempts per task (pass@k)")
    ap.add_argument("--out", default="", help="results JSON path (default evals/results/<ts>.json)")
    args = ap.parse_args()

    tasks = json.loads(Path(args.tasks).read_text())
    if args.filter:
        tasks = [t for t in tasks if args.filter in t["id"]]
    if not tasks:
        print("no tasks selected")
        return 1

    results = {}
    for task in tasks:
        attempts = []
        for i in range(args.repeat):
            print(f"[{task['id']}] attempt {i + 1}/{args.repeat}…", file=sys.stderr, flush=True)
            try:
                attempts.append(run_once(task))
            except subprocess.TimeoutExpired:
                attempts.append({"ok": False, "failures": ["timeout"]})
        passed = sum(1 for a in attempts if a["ok"])
        results[task["id"]] = {"passed_attempts": passed, "attempts": attempts}
        print(f"{task['id']}: {passed}/{args.repeat} passed")
        for a in attempts:
            for f in a["failures"]:
                print(f"  ! {f}")

    passed_tasks = sum(1 for r in results.values() if r["passed_attempts"] > 0)
    summary = {"passed_tasks": passed_tasks, "total_tasks": len(tasks), "results": results}
    out_path = Path(args.out) if args.out else HERE / "results" / (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + ".json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, indent=2))
    print(f"\n{passed_tasks}/{len(tasks)} tasks passed (pass@{args.repeat}); report: {out_path}")
    return 0 if passed_tasks == len(tasks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
