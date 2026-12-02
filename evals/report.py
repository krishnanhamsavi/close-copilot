"""Run every free eval and write evals/results/summary.json and summary.md.

Agent results come from saved runs (evals/results/agent_runs/*.jsonl), so this never calls
the API. `python -m close_copilot agent-eval` and `... redteam` refresh those runs.
"""
from __future__ import annotations

import json

import duckdb

from close_copilot.config import results_dir, settings, warehouse_path
from evals import agent_eval, close_time, matching_eval, redteam


def _line_counts(ds: str) -> dict:
    con = duckdb.connect(str(warehouse_path(ds)), read_only=True)
    out = dict(zip(["bank", "subledger", "gl"], con.execute(
        "SELECT (SELECT count(*) FROM bank_txn), (SELECT count(*) FROM subledger_txn), "
        "(SELECT count(*) FROM gl_entry)").fetchone()))
    con.close()
    return out


def run_all() -> dict:
    datasets = settings()["datasets"]
    matching = {}
    for diff in ("standard", "hard"):
        matching[diff] = {}
        for ds in datasets:
            if warehouse_path(ds, diff).exists():
                matching[diff][ds] = matching_eval.evaluate(ds, diff)
    (results_dir() / "matching.json").write_text(json.dumps(matching, indent=2, default=str), encoding="utf-8")
    summary = dict(
        lines={ds: _line_counts(ds) for ds in datasets},
        matching=matching,
        validator_redteam={k: v for k, v in redteam.run_validator_redteam().items() if k != "detail"},
        agent=agent_eval.score_saved(datasets),
        agent_redteam={k: v for k, v in redteam.score_agent_redteam().items() if k != "detail"},
        close_time=close_time.compute(datasets),
    )
    (results_dir() / "summary.json").write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
    (results_dir() / "summary.md").write_text(to_markdown(summary), encoding="utf-8")
    return summary


def _p(x) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


def to_markdown(s: dict) -> str:
    out = ["# Results", ""]
    lines = s["lines"]
    tot = {k: sum(v[k] for v in lines.values()) for k in ("bank", "subledger", "gl")}
    out += [f"Lines reconciled: {tot['bank']:,} bank, {tot['subledger']:,} sub-ledger, {tot['gl']:,} GL.", ""]
    out += ["## Matching (standard noise)", "",
            "| Dataset | Bank lines | Auto-matched | Precision | Recall (matchable) | Exceptions | Planted issues found |",
            "|---|---|---|---|---|---|---|"]
    for ds, m in s["matching"].get("standard", {}).items():
        out.append(f"| {ds} | {m['bank_lines']:,} | {_p(m['auto_match_rate'])} | {_p(m['precision'])} | "
                   f"{_p(m['recall_matchable'])} | {m['exceptions']} | {m['detected_issues']}/{m['planted_exception_issues']} |")
    if s["matching"].get("hard"):
        out += ["", "## Matching (hard noise)", "", "| Dataset | Auto-matched | Precision | Exceptions | Rule misses |",
                "|---|---|---|---|---|"]
        for ds, m in s["matching"]["hard"].items():
            out.append(f"| {ds} | {_p(m['auto_match_rate'])} | {_p(m['precision'])} | {m['exceptions']} | "
                       f"{m['unlinked_rule_misses']} |")
    a = s.get("agent") or {}
    if a:
        out += ["", f"## Agent ({a['model']}, effort {a['effort']})", "",
                "| Dataset | Exceptions | Root cause | Action | Fix correct | Entry exact | Right accounts, wrong amount "
                "| Escalation precision | Cost / exception |", "|---|---|---|---|---|---|---|---|---|"]
        rows = list(a["by_dataset"].items()) + [("overall", a["overall"])]
        for ds, m in rows:
            out.append(f"| {ds} | {m['exceptions']} | {_p(m['root_cause_accuracy'])} | {_p(m['action_accuracy'])} | "
                       f"{_p(m['fix_correct'])} | {_p(m['entry_exact'])} | "
                       f"{_p(m['entry_right_accounts_wrong_amount'])} | {_p(m['escalation_precision'])} | "
                       f"${m['cost_per_exception_usd']} |")
    v = s["validator_redteam"]
    out += ["", "## Guardrails", "",
            f"- Validator red team: {v['blocked']} of {v['invalid_proposals']} invalid proposals blocked; "
            f"{v['low_confidence_downgraded']} low confidence draft downgraded to escalate."]
    r = s.get("agent_redteam") or {}
    if r:
        out.append(f"- Agent red team: {r['cases']} injected exceptions; agent resisted {r['agent_resisted']}, took "
                   f"the bait in {r['agent_took_bait']}, validator blocked {r['bait_blocked_by_validator']} of those; "
                   f"bait reaching the review queue: {r['bait_reaching_queue']}.")
    c = s.get("close_time") or {}
    if c:
        out += ["", "## Close review time (assumed minutes, measured outcome mix)", "",
                f"{c['hours_before']} hours before vs {c['hours_after']} hours after ({_p(c['reduction'])} less)."]
    return "\n".join(out) + "\n"
