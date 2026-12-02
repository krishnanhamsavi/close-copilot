"""Close dashboard: match rate, open items by age and amount, root causes, review outcomes,
close time before and after. Every table can be downloaded as CSV."""
import sys
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app_pages.common import (AGE_ORDER, DATASETS, SERIES, age_bucket, decisions, ensure_synced,  # noqa: E402
                              exceptions, label, match_stats, result_json, runs)

ensure_synced()
st.title("Close dashboard")
INK, MUTED = "#52514e", "#8a8984"
DS_SCALE = alt.Scale(domain=DATASETS, range=SERIES[: len(DATASETS)])


def axis_style(chart):
    return chart.configure_axis(labelColor=INK, titleColor=INK, gridColor="#e6e5e1", domainColor=MUTED,
                                tickColor=MUTED).configure_view(stroke=None).configure_legend(labelColor=INK,
                                                                                              titleColor=INK)


def csv_button(df: pd.DataFrame, name: str) -> None:
    st.download_button("Download CSV", df.to_csv(index=False).encode(), f"{name}.csv", "text/csv", key=name)


# ---------- match rate ----------
st.subheader("Match rate by pass")
ms = match_stats()
if not ms.empty:
    ms["pass_rule"] = ms["pass"].astype(str) + " · " + ms.rule.str.replace("_", " ")
    ms["ledger"] = ms.dataset
    totals = ms.groupby("dataset").share.sum().reindex([d for d in DATASETS if d in set(ms.dataset)]).reset_index()
    cols = st.columns(len(totals))
    for c, t in zip(cols, totals.itertuples()):
        c.metric(label(t.dataset), f"{100 * t.share:.1f}% auto-matched")
    chart = alt.Chart(ms).mark_bar(cornerRadiusEnd=4, size=8).encode(
        y=alt.Y("pass_rule:N", title=None, sort=sorted(ms.pass_rule.unique()),
                scale=alt.Scale(paddingInner=0.35)),
        x=alt.X("share:Q", title="Share of bank lines cleared", axis=alt.Axis(format="%")),
        yOffset=alt.YOffset("ledger:N", sort=DATASETS),
        color=alt.Color("ledger:N", scale=DS_SCALE, title="Ledger", legend=alt.Legend(orient="top")),
        tooltip=[alt.Tooltip("ledger:N", title="Ledger"), alt.Tooltip("pass_rule:N", title="Pass"),
                 alt.Tooltip("bank_lines:Q", title="Bank lines", format=","),
                 alt.Tooltip("share:Q", title="Share", format=".1%")])
    st.altair_chart(axis_style(chart.properties(height=280)), width="stretch")
    with st.expander("Table"):
        st.dataframe(ms[["dataset", "pass", "rule", "bank_lines", "share"]], hide_index=True)
        csv_button(ms[["dataset", "pass", "rule", "bank_lines", "share"]], "match_rate_by_pass")

# ---------- open items ----------
st.subheader("Open items")
ds = st.segmented_control("Ledger", DATASETS, format_func=label, default=DATASETS[0]) or DATASETS[0]
ex = exceptions(ds).copy()
dec = decisions()
closed = set(dec[(dec.dataset == ds) & dec.decision.isin(["approved", "edited"])].exception_id)
ex = ex[~ex.exception_id.isin(closed)]
ex["age_bucket"] = pd.Categorical(ex.age_days.map(age_bucket), AGE_ORDER, ordered=True)
by_age = ex.groupby("age_bucket", observed=False).agg(items=("exception_id", "count"),
                                                      amount=("amount", "sum")).reset_index()
by_age["age_bucket"] = by_age.age_bucket.astype(str)
by_age = by_age[(by_age["items"] > 0) | (by_age.age_bucket != "unknown")]
a1, a2 = st.columns(2)
for col, field, title, fmt in ((a1, "items", "Open items", ",.0f"), (a2, "amount", "Open amount", "$,.0f")):
    ch = alt.Chart(by_age).mark_bar(cornerRadiusEnd=4, color=SERIES[0], size=28).encode(
        x=alt.X("age_bucket:N", title="Age (days)", sort=AGE_ORDER, axis=alt.Axis(labelAngle=0)),
        y=alt.Y(f"{field}:Q", title=title, axis=alt.Axis(format=fmt)),
        tooltip=[alt.Tooltip("age_bucket:N", title="Age"), alt.Tooltip("items:Q", title="Items", format=","),
                 alt.Tooltip("amount:Q", title="Amount", format="$,.2f")])
    col.markdown(f"**{title} by age**")
    col.altair_chart(axis_style(ch.properties(height=220)), width="stretch")
by_type = ex.groupby("exc_type").agg(items=("exception_id", "count"), amount=("amount", "sum")).reset_index()
with st.expander("Table"):
    st.dataframe(by_age, hide_index=True)
    st.dataframe(by_type, hide_index=True)
    csv_button(by_age, f"open_items_by_age_{ds}")

# ---------- root causes ----------
st.subheader("Exceptions by root cause")
r = runs()
r = r[r.dataset == ds].drop_duplicates("exception_id", keep="last")
rc = r.groupby("category").size().rename("items").reset_index().sort_values("items", ascending=False)
not_inv = len(exceptions(ds)) - len(r)
st.caption(f"Root cause as proposed by the agent on the {len(r)} investigated items; {not_inv} items in this queue "
           f"have not been investigated.")
if len(rc):
    ch = alt.Chart(rc).mark_bar(cornerRadiusEnd=4, color=SERIES[0], size=14).encode(
        y=alt.Y("category:N", sort="-x", title=None), x=alt.X("items:Q", title="Exceptions"),
        tooltip=[alt.Tooltip("category:N", title="Root cause"), alt.Tooltip("items:Q", title="Items")])
    st.altair_chart(axis_style(ch.properties(height=24 * len(rc) + 40)), width="stretch")
    csv_button(rc, f"root_causes_{ds}")

# ---------- review outcomes ----------
st.subheader("Agent proposals")
k = st.columns(4)
k[0].metric("Drafted", len(r))
dd = dec[dec.dataset == ds].drop_duplicates("exception_id", keep="last")
for c, name in zip(k[1:], ("approved", "edited", "rejected")):
    c.metric(name.capitalize(), int((dd.decision == name).sum()))
st.caption("Counts of real reviewer clicks in this app. The eval's measured outcome mix (what a reviewer could "
           "approve as is, would edit, or would redo) drives the close time estimate below.")
if len(dd):
    csv_button(dd[["exception_id", "decision", "reviewer", "decided_at", "reason"]], f"review_decisions_{ds}")

# ---------- close time ----------
st.subheader("Close review time, before and after")
ct = result_json("close_time.json")
if ct:
    st.caption("Assumed minutes per item (config.yaml); outcome mix measured on the agent eval sample. Not a timed "
               "study.")
    rows = []
    for d_, v in ct["by_dataset"].items():
        rows += [dict(ledger=d_, stage="Rules only, manual review", hours=v["hours_before"]),
                 dict(ledger=d_, stage="Rules + agent drafts", hours=v["hours_after"])]
    ctd = pd.DataFrame(rows)
    m1, m2, m3 = st.columns(3)
    m1.metric("Before", f"{ct['hours_before']} h")
    m2.metric("After", f"{ct['hours_after']} h")
    m3.metric("Reduction", f"{100 * ct['reduction']:.0f}%")
    ch = alt.Chart(ctd).mark_bar(cornerRadiusEnd=4, size=8).encode(
        y=alt.Y("stage:N", title=None, scale=alt.Scale(paddingInner=0.35)), x=alt.X("hours:Q", title="Review hours per close"),
        yOffset=alt.YOffset("ledger:N", sort=DATASETS),
        color=alt.Color("ledger:N", scale=DS_SCALE, title="Ledger", legend=alt.Legend(orient="top")),
        tooltip=[alt.Tooltip("ledger:N", title="Ledger"), alt.Tooltip("stage:N", title="Stage"),
                 alt.Tooltip("hours:Q", title="Hours", format=".1f")])
    st.altair_chart(axis_style(ch.properties(height=200)), width="stretch")
    csv_button(ctd, "close_time")
else:
    st.info("Run `python -m close_copilot eval` after an agent eval to compute close time.")
