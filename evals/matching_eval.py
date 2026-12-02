"""Score the matching layer against ground truth.

Ground truth has two parts written by the generators: links.csv (which sub-ledger documents
each bank line truly corresponds to) and issues.jsonl (every planted issue). Neither is ever
loaded into the warehouse the agent reads.

Metrics
  auto_match_rate     bank lines cleared by rules / all bank lines
  precision           cleared matches whose document set equals the true link set
  recall_matchable    matchable bank lines cleared correctly / matchable bank lines, where
                      matchable = has a true link and is not part of a planted exception
  exception_recall    planted exception issues that surface in at least one exception
  linked_exceptions   exceptions that trace to a planted issue (the rest are rule misses)
"""
from __future__ import annotations

import json
from collections import defaultdict

import duckdb
import pandas as pd

from close_copilot.config import ground_truth_dir, warehouse_path


def load_truth(dataset: str, difficulty: str = "standard"):
    gt = ground_truth_dir(dataset, difficulty)
    links = pd.read_csv(gt / "links.csv")
    issues = pd.read_json(gt / "issues.jsonl", lines=True)
    truth = defaultdict(set)
    for r in links.itertuples():
        truth[r.txn_id].add(r.entry_id)
    return truth, issues


def issue_index(issues: pd.DataFrame) -> dict[str, list[str]]:
    idx = defaultdict(list)
    for r in issues.itertuples():
        for col in ("bank_ids", "entry_ids", "je_ids"):
            for rid in getattr(r, col):
                idx[rid].append(r.issue_id)
    return idx


def link_exceptions(ex: pd.DataFrame, issues: pd.DataFrame) -> pd.DataFrame:
    """Attach the planted issue (if any) each exception traces to."""
    idx = issue_index(issues[issues.expected_outcome == "exception"])
    out = []
    for r in ex.itertuples():
        ids = json.loads(r.bank_ids) + json.loads(r.entry_ids) + json.loads(r.je_ids)
        hits = [i for rid in ids for i in idx.get(rid, [])]
        out.append(max(set(hits), key=hits.count) if hits else None)
    ex = ex.copy()
    ex["issue_id"] = out
    return ex


def evaluate(dataset: str, difficulty: str = "standard") -> dict:
    truth, issues = load_truth(dataset, difficulty)
    con = duckdb.connect(str(warehouse_path(dataset, difficulty)), read_only=True)
    matches = con.execute("""
        SELECT h.match_id, h.pass, h.rule, h.status,
               list(l.record_id) FILTER (WHERE l.side = 'bank') AS bank_ids,
               list(l.record_id) FILTER (WHERE l.side = 'sub') AS entry_ids
        FROM match_header h JOIN match_line l USING (match_id) GROUP BY ALL""").df()
    ex = con.execute("SELECT * FROM exceptions").df()
    n_bank = con.execute("SELECT count(*) FROM bank_txn").fetchone()[0]
    con.close()

    planted_ex = issues[issues.expected_outcome == "exception"]
    planted_ids = set()
    for col in ("bank_ids", "entry_ids"):
        for ids in planted_ex[col]:
            planted_ids.update(ids)

    cleared = matches[matches.status == "cleared"]
    correct_lines, by_pass = set(), defaultdict(lambda: dict(matches=0, correct=0, bank_lines=0))
    for r in cleared[["match_id", "rule", "pass", "bank_ids", "entry_ids"]].itertuples(index=False):
        b_ids, e_ids = list(r.bank_ids), set(r.entry_ids)
        want = set().union(*(truth.get(b, set()) for b in b_ids))
        ok = want == e_ids
        key = f"{r[2]}:{r.rule}"
        by_pass[key]["matches"] += 1
        by_pass[key]["bank_lines"] += len(b_ids)
        by_pass[key]["correct"] += int(ok)
        if ok:
            correct_lines.update(b_ids)
    for v in by_pass.values():
        v["precision"] = round(v["correct"] / v["matches"], 4) if v["matches"] else None

    cleared_lines = {b for ids in cleared.bank_ids for b in ids}
    matchable = {b for b, e in truth.items() if b not in planted_ids and not (e & planted_ids)}
    auto_issues = issues[issues.expected_outcome == "auto_match"]
    auto_ok = sum(1 for r in auto_issues.itertuples()
                  if set(r.bank_ids) <= correct_lines)

    ex = link_exceptions(ex, issues)
    detected = set(ex.issue_id.dropna())
    by_cat = {}
    for cat, grp in planted_ex.groupby("category"):
        by_cat[cat] = dict(planted=len(grp), detected=int(grp.issue_id.isin(detected).sum()))
    unlinked = ex[ex.issue_id.isna()]
    unlinked_truth_pair = 0
    for r in unlinked.itertuples():
        ids = json.loads(r.bank_ids) + json.loads(r.entry_ids)
        if any(i in truth for i in ids) or any(i in {e for s in truth.values() for e in s} for i in ids):
            unlinked_truth_pair += 1

    return dict(
        dataset=dataset, difficulty=difficulty, bank_lines=int(n_bank),
        auto_matched_lines=len(cleared_lines), auto_match_rate=round(len(cleared_lines) / n_bank, 4),
        precision=round(len(correct_lines) / max(1, len(cleared_lines)), 4),
        matchable_lines=len(matchable), recall_matchable=round(len(correct_lines & matchable) / max(1, len(matchable)), 4),
        auto_match_issues=dict(planted=len(auto_issues), matched=int(auto_ok)),
        by_pass=dict(sorted(by_pass.items())),
        exceptions=int(len(ex)), exceptions_by_type=ex.exc_type.value_counts().to_dict(),
        planted_exception_issues=int(len(planted_ex)), detected_issues=int(len(detected)),
        exception_recall=round(len(detected) / max(1, len(planted_ex)), 4), recall_by_category=by_cat,
        linked_exceptions=int(ex.issue_id.notna().sum()), unlinked_exceptions=int(len(unlinked)),
        unlinked_rule_misses=int(unlinked_truth_pair),
        unlinked_by_type=unlinked.exc_type.value_counts().to_dict(),
    )
