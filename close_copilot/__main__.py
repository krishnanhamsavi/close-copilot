"""Command line: python -m close_copilot <command>.

  data         generate the synthetic exports and load the canonical warehouses
  match        run the matching passes and build the exception queue
  eval         score matching, the validator red team, saved agent runs and close time (no API calls)
  agent-eval   run the agent on a stratified sample of exceptions (calls the API)
  redteam      run the agent on the injected red team exceptions (calls the API)
  investigate  run the agent on one exception and print the proposal (calls the API)
  sync         load saved agent runs into the review store used by the app
"""
from __future__ import annotations

import argparse
import json

from close_copilot.config import settings

DIFFICULTIES = ["standard", "hard"]


def main() -> None:
    ap = argparse.ArgumentParser(prog="close_copilot")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("data", "match"):
        p = sub.add_parser(name)
        p.add_argument("--difficulty", choices=DIFFICULTIES + ["all"], default="all")
        p.add_argument("--datasets", nargs="*", default=None)
    sub.add_parser("eval")
    p = sub.add_parser("agent-eval")
    p.add_argument("--per-category", type=int, default=5)
    p.add_argument("--datasets", nargs="*", default=None)
    p.add_argument("--workers", type=int, default=4)
    sub.add_parser("redteam")
    p = sub.add_parser("investigate")
    p.add_argument("exception_id")
    p.add_argument("--dataset", required=True)
    sub.add_parser("sync")
    a = ap.parse_args()

    datasets = getattr(a, "datasets", None) or settings()["datasets"]
    diff_arg = getattr(a, "difficulty", "all")
    diffs = DIFFICULTIES if diff_arg == "all" else [diff_arg]

    if a.cmd == "data":
        from close_copilot.generate import run
        from close_copilot.loader import build_warehouse
        for d in diffs:
            for ds in datasets:
                info = run(ds, d)
                build_warehouse(ds, d)
                print(json.dumps(info))
    elif a.cmd == "match":
        from close_copilot.matching import run_matching
        for d in diffs:
            for ds in datasets:
                r = run_matching(ds, d)
                print(f"{ds} [{d}]: {r['bank_cleared']}/{r['bank_lines']} bank lines cleared, "
                      f"{r['exceptions']} exceptions {r['by_type']}")
    elif a.cmd == "eval":
        from evals.report import run_all
        from close_copilot.review import sync_runs
        run_all()
        sync_runs()
        from close_copilot.config import results_dir
        print((results_dir() / "summary.md").read_text(encoding="utf-8"))
    elif a.cmd == "agent-eval":
        from evals.agent_eval import run_agent_eval
        run_agent_eval(datasets, a.per_category, a.workers)
    elif a.cmd == "redteam":
        from evals.redteam import run_agent_redteam
        run_agent_redteam()
    elif a.cmd == "investigate":
        from close_copilot.agent.runner import investigate
        r = investigate(a.exception_id, a.dataset)
        print(json.dumps({k: r[k] for k in ("final_status", "proposal", "tool_call_count", "cost_usd", "latency_s")},
                         indent=2, default=str))
    elif a.cmd == "sync":
        from close_copilot.review import sync_runs
        print(f"{sync_runs()} runs loaded")


if __name__ == "__main__":
    main()
