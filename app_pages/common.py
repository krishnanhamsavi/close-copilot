"""Shared data access for the Streamlit pages. Warehouses are opened read only."""
from __future__ import annotations

import json

import duckdb
import pandas as pd
import streamlit as st

from close_copilot import review
from close_copilot.config import dataset_config, results_dir, settings, warehouse_path

SERIES = ["#2a78d6", "#eb6834", "#1baf7a"]  # categorical slots 1-3 (validated all-pairs)
DATASETS = settings()["datasets"]


def label(ds: str) -> str:
    return dataset_config(ds)["display_name"]


@st.cache_resource
def _synced() -> int:
    return review.sync_runs()


def ensure_synced() -> None:
    _synced()


def wh(ds: str) -> duckdb.DuckDBPyConnection:
    return duckdb.connect(str(warehouse_path(ds)), read_only=True)


@st.cache_data(ttl=60)
def exceptions(ds: str) -> pd.DataFrame:
    con = wh(ds)
    df = con.execute("SELECT * FROM exceptions").df()
    con.close()
    return df


@st.cache_data(ttl=60)
def match_stats() -> pd.DataFrame:
    rows = []
    for ds in DATASETS:
        if not warehouse_path(ds).exists():
            continue
        con = wh(ds)
        n = con.execute("SELECT count(*) FROM bank_txn").fetchone()[0]
        df = con.execute("""SELECT h.pass, h.rule, count(DISTINCT l.record_id) AS bank_lines
                            FROM match_header h JOIN match_line l USING (match_id)
                            WHERE h.status = 'cleared' AND l.side = 'bank' GROUP BY ALL""").df()
        con.close()
        df["dataset"] = ds
        df["share"] = df.bank_lines / n
        rows.append(df)
    return pd.concat(rows) if rows else pd.DataFrame()


def runs() -> pd.DataFrame:
    con = review.connect(read_only=True)
    df = con.execute("SELECT * FROM agent_runs ORDER BY started_at").df()
    con.close()
    return df


def decisions() -> pd.DataFrame:
    con = review.connect(read_only=True)
    df = con.execute("SELECT * FROM review_decisions ORDER BY decided_at").df()
    con.close()
    return df


def result_json(name: str) -> dict:
    p = results_dir() / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def age_bucket(days) -> str:
    b = settings()["close"]["age_buckets"]
    if days is None or pd.isna(days):
        return "unknown"
    if days <= b[0]:
        return f"0-{b[0]}"
    if days <= b[1]:
        return f"{b[0] + 1}-{b[1]}"
    if days <= b[2]:
        return f"{b[1] + 1}-{b[2]}"
    return f"{b[2]}+"


AGE_ORDER = ["0-7", "8-30", "31-60", "60+", "unknown"]
