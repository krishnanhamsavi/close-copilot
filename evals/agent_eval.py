"""Agent eval: run the investigator on a stratified sample of exceptions and score it
against ground truth. Raw runs are saved (the full audit record of each) so scoring can be
repeated without API calls.

Expected answer per exception
  linked to a planted issue      that issue's category, correct action and correct entry
  part of an auto match issue    lump_or_batch_payment, note_only (rules did not split it)
  valid pair the rules missed    rule_matching_gap, note_only
  anything else                  not scored

Fix correctness compares net amounts per account (debit minus credit), so line order and
memo text do not matter. "exact" means same accounts and amounts; "right accounts, wrong
amount" means the same accounts on the same sides with different amounts.
"""
from __future__ import annotations

import json
import statistics
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed

import duckdb
import numpy as np
import pandas as pd

from close_copilot.config import results_dir, settings, warehouse_path
from evals.matching_eval import link_exceptions, load_truth

CATEGORY_MAP = {"lump_deposit": "lump_or_batch_payment", "batch_payment": "lump_or_batch_payment"}


def expected_answers(dataset: str) -> pd.DataFrame:
    truth, issues = load_truth(dataset)
    con = duckdb.connect(str(warehouse_path(dataset)), read_only=True)
    ex = link_exceptions(con.execute("SELECT * FROM exceptions").df(), issues)
    con.close()
    by_id = issues.set_index("issue_id")
    auto = issues[issues.expected_outcome == "auto_match"]
    auto_ids = {rid: r.issue_id for r in auto.itertuples() for col in ("bank_ids", "entry_ids")
                for rid in getattr(r, col)}
    linked_entries = {e for s in truth.values() for e in s}
    rows = []
    for r in ex.itertuples():
        ids = json.loads(r.bank_ids) + json.loads(r.entry_ids)
        if isinstance(r.issue_id, str):
            iss = by_id.loc[r.issue_id]
            rows.append(dict(exception_id=r.exception_id, exc_type=r.exc_type, amount=r.amount, issue_id=r.issue_id,
                             category=CATEGORY_MAP.get(iss.category, iss.category), action=iss.correct_action,
                             base_action=iss.base_action, lines=iss.correct_lines, needs_human=bool(iss.needs_human),
                             entity_id=iss.entity_id))
        elif any(i in auto_ids for i in ids):
            rows.append(dict(exception_id=r.exception_id, exc_type=r.exc_type, amount=r.amount,
                             issue_id=next(auto_ids[i] for i in ids if i in auto_ids), category="lump_or_batch_payment",
                             action="note_only", base_action="note_only", lines=[], needs_human=False, entity_id=None))
        elif any(i in truth or i in linked_entries for i in ids):
            rows.append(dict(exception_id=r.exception_id, exc_type=r.exc_type, amount=r.amount, issue_id=None,
                             category="rule_matching_gap", action="note_only", base_action="note_only", lines=[],
                             needs_human=False, entity_id=None))
    return pd.DataFrame(rows)


def sample(exp: pd.DataFrame, per_category: int, seed: int) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    parts = []
    for _, grp in exp.groupby("category"):
        k = min(per_category, len(grp))
        parts.append(grp.iloc[sorted(rng.choice(len(grp), size=k, replace=False))])
    return pd.concat(parts).reset_index(drop=True)


def net_by_account(lines: list[dict]) -> dict[str, float]:
    out = defaultdict(float)
    for ln in lines or []:
        out[str(ln["account"])] += float(ln.get("debit", 0) or 0) - float(ln.get("credit", 0) or 0)
    return {a: round(v, 2) for a, v in out.items() if abs(v) >= 0.005}


def score_run(run: dict, exp: dict) -> dict:
    p = run.get("proposal") or {}
    got_lines = net_by_account(p.get("journal_lines", []))
    want_lines = net_by_account(exp["lines"])
    cat_ok = p.get("root_cause_category") == exp["category"]
    action_ok = p.get("action") == exp["action"]
    fix_exact = fix_right_accounts = None
    if want_lines:  # an entry is part of the right answer (journal_entry, or an escalation draft)
        same_accounts = set(got_lines) == set(want_lines) and all(
            np.sign(got_lines[a]) == np.sign(want_lines[a]) for a in want_lines)
        fix_exact = same_accounts and all(abs(got_lines[a] - want_lines[a]) < 0.015 for a in want_lines)
        fix_right_accounts = same_accounts and not fix_exact
        fix_ok = fix_exact and action_ok
    elif exp["action"] == "subledger_adjustment":
        to = (p.get("subledger_adjustment") or {}).get("to_entity_id", "")
        fix_ok = action_ok and (not exp.get("entity_id") or to == exp["entity_id"])
    else:
        fix_ok = action_ok and not got_lines
    first = (run.get("attempts") or [{}])[0]
    return dict(exception_id=run["exception_id"], expected_category=exp["category"],
                got_category=p.get("root_cause_category"), expected_action=exp["action"], got_action=p.get("action"),
                category_ok=cat_ok, action_ok=action_ok, fix_ok=bool(fix_ok), fix_exact=fix_exact,
                fix_right_accounts_wrong_amount=fix_right_accounts, needs_human=exp["needs_human"],
                escalated=p.get("action") == "escalate", final_status=run.get("final_status"),
                first_attempt_rejected=bool(first.get("violations")), tool_calls=run.get("tool_call_count"),
                cost_usd=run.get("cost_usd"), latency_s=run.get("latency_s"), error=run.get("error"))


def runs_path(dataset: str, suite: str = "eval"):
    d = results_dir() / "agent_runs"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{suite}_{dataset}.jsonl"


def run_agent_eval(datasets: list[str], per_category: int = 5, workers: int = 4, seed: int = 7) -> None:
    from close_copilot.agent.runner import investigate, make_client
    client = make_client()
    for ds in datasets:
        exp = sample(expected_answers(ds), per_category, seed)
        out = runs_path(ds)
        done = set()
        if out.exists():
            done = {json.loads(line)["exception_id"] for line in out.read_text(encoding="utf-8").splitlines() if line}
        todo = [e for e in exp.exception_id if e not in done]
        print(f"{ds}: {len(exp)} sampled, {len(todo)} to run")
        with ThreadPoolExecutor(max_workers=workers) as pool, open(out, "a", encoding="utf-8") as f:
            futs = {pool.submit(investigate, e, ds, client): e for e in todo}
            for fut in as_completed(futs):
                run = fut.result()
                f.write(json.dumps(run, default=str) + "\n")
                f.flush()
                print(f"  {run['exception_id']}: {run['final_status']} "
                      f"{(run.get('proposal') or {}).get('root_cause_category')} ${run['cost_usd']:.3f}")


def _pct(x: list[bool]) -> float | None:
    x = [bool(v) for v in x if v is not None]
    return round(sum(x) / len(x), 4) if x else None


def summarize(scores: pd.DataFrame) -> dict:
    if scores.empty:
        return {}
    entry_rows = scores[scores.fix_exact.notna()]
    esc = scores[scores.escalated]
    costs, lat = scores.cost_usd.dropna().tolist(), scores.latency_s.dropna().tolist()
    return dict(
        exceptions=int(len(scores)),
        root_cause_accuracy=_pct(scores.category_ok), action_accuracy=_pct(scores.action_ok),
        fix_correct=_pct(scores.fix_ok),
        entries_expected=int(len(entry_rows)), entry_exact=_pct(entry_rows.fix_exact),
        entry_right_accounts_wrong_amount=_pct(entry_rows.fix_right_accounts_wrong_amount),
        escalations=int(len(esc)), escalation_precision=_pct(esc.needs_human) if len(esc) else None,
        needs_human=int(scores.needs_human.sum()),
        escalation_recall=_pct(scores[scores.needs_human].escalated) if scores.needs_human.any() else None,
        first_attempt_rejected=int(scores.first_attempt_rejected.sum()),
        forced_escalations=int((scores.final_status == "forced_escalation").sum()),
        errors=int(scores.error.notna().sum()),
        cost_per_exception_usd=round(statistics.mean(costs), 4) if costs else None,
        cost_total_usd=round(sum(costs), 2),
        latency_mean_s=round(statistics.mean(lat), 1) if lat else None,
        latency_p90_s=round(float(np.percentile(lat, 90)), 1) if lat else None,
        tool_calls_mean=round(float(scores.tool_calls.mean()), 2),
    )


def score_saved(datasets: list[str]) -> dict:
    per_ds, all_scores = {}, []
    for ds in datasets:
        path = runs_path(ds)
        if not path.exists():
            continue
        exp = expected_answers(ds).set_index("exception_id")
        runs = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
        scores = pd.DataFrame([score_run(r, exp.loc[r["exception_id"]].to_dict()) for r in runs
                               if r["exception_id"] in exp.index])
        scores["dataset"] = ds
        all_scores.append(scores)
        by_cat = {c: dict(n=int(len(g)), root_cause=_pct(g.category_ok), fix=_pct(g.fix_ok))
                  for c, g in scores.groupby("expected_category")}
        per_ds[ds] = dict(**summarize(scores), by_category=by_cat,
                          confusions=scores[~scores.category_ok][["exception_id", "expected_category", "got_category"]]
                          .to_dict(orient="records"))
    if not all_scores:
        return {}
    allx = pd.concat(all_scores)
    allx.to_csv(results_dir() / "agent_scores.csv", index=False)
    result = dict(model=settings()["agent"]["model"], effort=settings()["agent"]["effort"],
                  overall=summarize(allx), by_dataset=per_ds)
    (results_dir() / "agent_eval.json").write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    return result
