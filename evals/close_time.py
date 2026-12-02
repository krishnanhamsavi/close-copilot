"""Close review time, before and after agent drafts.

ASSUMED, NOT MEASURED. Minutes per item come from config.yaml (review:). The outcome mix
(how many drafts a reviewer could approve as is, edit, or would have to redo) IS measured:
it comes from the agent eval sample, scored against ground truth, and is applied to each
dataset's full exception queue.

  before = queue size x minutes_manual_per_exception
  after  = queue size x (share approved x minutes_review_approved
                         + share edited x minutes_review_edited
                         + share escalated x minutes_review_escalated
                         + share wrong x minutes_review_rejected)
"""
from __future__ import annotations

import json

import duckdb
import pandas as pd

from close_copilot.config import results_dir, settings, warehouse_path


def outcome(row) -> str:
    if row.escalated:
        return "escalated"
    if row.fix_ok:
        return "approved"
    if row.category_ok:
        return "edited"
    return "wrong"


def compute(datasets: list[str]) -> dict:
    m = settings()["review"]
    minutes = dict(approved=m["minutes_review_approved"], edited=m["minutes_review_edited"],
                   escalated=m["minutes_review_escalated"], wrong=m["minutes_review_rejected"])
    scores_path = results_dir() / "agent_scores.csv"
    if not scores_path.exists():
        return {}
    scores = pd.read_csv(scores_path)
    scores["outcome"] = scores.apply(outcome, axis=1)
    out = dict(basis="assumed minutes per item (config.yaml review:), measured outcome mix (agent eval sample)",
               minutes=dict(manual=m["minutes_manual_per_exception"], **minutes), by_dataset={})
    tot_before = tot_after = 0.0
    for ds in datasets:
        s = scores[scores.dataset == ds]
        if s.empty:
            continue
        con = duckdb.connect(str(warehouse_path(ds)), read_only=True)
        n = con.execute("SELECT count(*) FROM exceptions").fetchone()[0]
        con.close()
        mix = s.outcome.value_counts(normalize=True).to_dict()
        per_item = sum(mix.get(k, 0) * v for k, v in minutes.items())
        before = n * m["minutes_manual_per_exception"] / 60
        after = n * per_item / 60
        tot_before += before
        tot_after += after
        out["by_dataset"][ds] = dict(queue=int(n), outcome_mix={k: round(v, 3) for k, v in mix.items()},
                                     hours_before=round(before, 1), hours_after=round(after, 1))
    out.update(hours_before=round(tot_before, 1), hours_after=round(tot_after, 1),
               reduction=round(1 - tot_after / tot_before, 3) if tot_before else None)
    (results_dir() / "close_time.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    return out
