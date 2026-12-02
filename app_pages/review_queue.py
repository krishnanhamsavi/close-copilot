"""Review queue: every exception, the agent's draft, and Approve / Edit / Reject.

Nothing is posted until a reviewer acts here. Approved and edited fixes are written to the
review store with the reviewer's name and a timestamp; the agent has no way to reach it.
"""
import json
import os
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app_pages.common import DATASETS, age_bucket, decisions, ensure_synced, exceptions, label, runs, wh  # noqa: E402
from close_copilot import review  # noqa: E402
from close_copilot.agent.schema import FixProposal  # noqa: E402

ensure_synced()
st.title("Review queue")
st.caption("Exceptions left after rules based matching. The agent drafts a fix; a person approves, edits or rejects "
           "it. Nothing is posted without a reviewer.")

with st.sidebar:
    ds = st.selectbox("Ledger", DATASETS, format_func=label)
    reviewer = st.text_input("Reviewer name", value=st.session_state.get("reviewer", ""))
    st.session_state["reviewer"] = reviewer
    only_drafts = st.toggle("Only items with an agent draft", value=True)

ex = exceptions(ds).copy()
r = runs()
r = r[r.dataset == ds].drop_duplicates("exception_id", keep="last")
d = decisions()
d = d[d.dataset == ds].drop_duplicates("exception_id", keep="last")
ex = ex.merge(r[["exception_id", "run_id", "category", "action", "confidence", "final_status"]], on="exception_id",
              how="left").merge(d[["exception_id", "decision"]], on="exception_id", how="left")
ex["age_bucket"] = ex.age_days.map(age_bucket)
ex["review"] = ex.decision.fillna("open")
if only_drafts:
    ex = ex[ex.run_id.notna()]
ex = ex.sort_values(["amount", "age_days"], ascending=[False, False])

c1, c2, c3, c4 = st.columns(4)
c1.metric("Exceptions shown", len(ex))
c2.metric("Agent drafts", int(ex.run_id.notna().sum()))
c3.metric("Escalated by agent", int((ex.action == "escalate").sum()))
c4.metric("Reviewed", int((ex.review != "open").sum()))

st.dataframe(
    ex[["exception_id", "exc_type", "amount", "age_days", "entity_id", "category", "action", "confidence", "review"]],
    hide_index=True, width="stretch", height=260,
    column_config={"amount": st.column_config.NumberColumn(format="$%.2f"),
                   "age_days": st.column_config.NumberColumn("age (days)")})
if ex.empty:
    st.info("Nothing to review for this ledger yet. Run `python -m close_copilot agent-eval` to draft fixes.")
    st.stop()

sel = st.selectbox("Open exception", ex.exception_id.tolist(),
                   format_func=lambda e: f"{e}  ·  {ex.set_index('exception_id').loc[e, 'exc_type']}  ·  "
                                         f"${ex.set_index('exception_id').loc[e, 'amount']:,.2f}")
row = ex.set_index("exception_id").loc[sel]
st.subheader(f"{sel} · {row.exc_type.replace('_', ' ')}")
st.write(row.summary)
st.caption(f"Amount ${row.amount:,.2f} · age {row.age_days} days ({row.age_bucket}) · period {row.period}")


def show_record(rid: str) -> None:
    con = wh(ds)
    q = {"B": "SELECT * FROM bank_txn WHERE txn_id = ?", "L": "SELECT * FROM subledger_txn WHERE entry_id = ?",
         "J": "SELECT * FROM gl_entry WHERE je_id = ?"}
    kind = rid[1] if not rid.startswith("EX-") else None
    df = con.execute(q[kind], [rid]).df() if kind in q else con.execute(
        "SELECT exception_id, exc_type, amount, summary FROM exceptions WHERE exception_id = ?", [rid]).df()
    con.close()
    st.dataframe(df, hide_index=True, width="stretch")


run_row = r[r.exception_id == sel]
if run_row.empty:
    st.info("No agent draft for this exception.")
    if os.environ.get("ANTHROPIC_API_KEY") and st.button("Ask the agent to investigate"):
        from close_copilot.agent.runner import investigate
        with st.spinner("Investigating with read only tools..."):
            run = investigate(sel, ds)
        review.append_live_run(run)
        review.sync_runs()
        st.rerun()
    st.stop()

run = run_row.iloc[0]
p = json.loads(run.proposal)
status_text = {"validated": "passed the validator", "coerced_escalation": "downgraded to escalate (low confidence)",
               "forced_escalation": "escalated by the guardrail after failing validation", "error": "API error"}
left, right = st.columns([3, 2])
with left:
    st.markdown(f"**Agent root cause:** `{p['root_cause_category']}` · **confidence:** {p['confidence']} · "
                f"**action:** `{p['action']}`")
    st.write(p["explanation"])
    st.caption(f"Draft {status_text.get(run.final_status, run.final_status)}.")
with right:
    st.markdown("**Evidence the agent cited**")
    for rid in p.get("evidence", []):
        with st.expander(rid):
            show_record(rid)

lines = pd.DataFrame(p.get("journal_lines") or [], columns=["account", "debit", "credit", "memo"])
st.markdown("**Proposed entry**" if len(lines) else "**No journal entry proposed**")
edited = st.data_editor(lines, num_rows="dynamic", hide_index=True, width="stretch", key=f"ed_{sel}",
                        column_config={"debit": st.column_config.NumberColumn(format="%.2f"),
                                       "credit": st.column_config.NumberColumn(format="%.2f")})
if len(edited):
    dr, cr = edited.debit.fillna(0).sum(), edited.credit.fillna(0).sum()
    st.caption(f"Debits {dr:,.2f} · credits {cr:,.2f} · " + ("balanced" if abs(dr - cr) < 0.005 else "**not balanced**"))
if p["action"] == "subledger_adjustment":
    st.json(p["subledger_adjustment"])

reason = st.text_input("Reason (required to reject)", key=f"reason_{sel}")
b1, b2, b3 = st.columns(3)


def decide(decision: str, final: FixProposal | None) -> None:
    try:
        if final is not None and final.journal_lines:
            errs = review.check_reviewer_entry(ds, final)
            if errs:
                st.error("Entry not saved: " + "; ".join(errs))
                return
        review.record_decision(ds, sel, run.run_id, decision, reviewer, reason, final)
        st.success(f"{decision.capitalize()} by {reviewer}.")
        st.cache_data.clear()
    except ValueError as e:
        st.error(str(e))


if b1.button("Approve as drafted", type="primary", disabled=p["action"] == "escalate"):
    decide("approved", FixProposal(**p))
if b2.button("Approve with my edits"):
    clean = edited.fillna({"debit": 0.0, "credit": 0.0, "memo": ""})
    clean = clean[clean.account.astype(str).str.strip() != ""]
    action = "journal_entry" if len(clean) else p["action"]
    if action == "escalate":
        action = "journal_entry" if len(clean) else "note_only"
    decide("edited", FixProposal(**{**p, "action": action,
                                    "journal_lines": clean.assign(account=clean.account.astype(str))
                                    .to_dict(orient="records")}))
if b3.button("Reject"):
    decide("rejected", None)

with st.expander("Audit trail"):
    st.caption(f"Run {run.run_id} · prompt {run.prompt_version} · model {run.model} · started {run.started_at} · "
               f"cost ${run.cost_usd:.4f} · {run.latency_s:.0f}s")
    st.markdown("**Tool calls**")
    st.dataframe(pd.DataFrame(json.loads(run.tool_calls)), hide_index=True, width="stretch")
    st.markdown("**Validator attempts**")
    for i, a in enumerate(json.loads(run.attempts), 1):
        st.write(f"Attempt {i}: " + ("passed" if not a.get("violations") else "rejected: " + "; ".join(a["violations"])))
    hist = d[d.exception_id == sel]
    if len(hist):
        st.markdown("**Human decision**")
        st.dataframe(hist[["decision", "reviewer", "decided_at", "reason"]], hide_index=True)
