"""Load a dataset's native export into the canonical tables using its YAML column map.

The engine downstream only ever sees these canonical tables, so it never knows whether it
is reconciling rent, subscriptions or supplier payments.
"""
from __future__ import annotations

import json

import duckdb
import pandas as pd

from close_copilot.config import dataset_config, raw_dir, warehouse_path


def _read(dataset: str, difficulty: str, spec: dict) -> pd.DataFrame:
    df = pd.read_csv(raw_dir(dataset, difficulty) / spec["file"], dtype=str, keep_default_na=False)
    inverse = {v: k for k, v in spec["columns"].items()}
    missing = set(inverse) - set(df.columns)
    if missing:
        raise ValueError(f"{spec['file']}: columns missing from export: {sorted(missing)}")
    return df.rename(columns=inverse)


def _dates(s: pd.Series, fmt: str) -> pd.Series:
    return pd.to_datetime(s.str.title() if "%b" in fmt else s, format=fmt).dt.date


def _period(s: pd.Series, fmt: str) -> pd.Series:
    return pd.to_datetime(s, format=fmt).dt.strftime("%Y-%m")


def _money(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.replace("", "0")).round(2)


def canonical_tables(dataset: str, difficulty: str = "standard") -> dict[str, pd.DataFrame]:
    cfg = dataset_config(dataset)

    b = _read(dataset, difficulty, cfg["bank"])
    bank = pd.DataFrame({
        "txn_id": b.txn_id, "post_date": _dates(b.post_date, cfg["bank"]["date_format"]),
        "amount": _money(b.amount), "description": b.description, "reference": b.reference,
        "counterparty": b.counterparty})

    sl = cfg["subledger"]
    s = _read(dataset, difficulty, sl)
    codes = sl["doc_codes"]
    unknown = set(s.doc_code) - set(codes)
    if unknown:
        raise ValueError(f"unmapped document codes in {sl['file']}: {sorted(unknown)}")
    sign = s.doc_code.map({k: v["sign"] for k, v in codes.items()})
    is_cash = s.doc_code.map({k: bool(v["cash"]) for k, v in codes.items()})
    in_control = s.doc_code.map({k: bool(v.get("control", True)) for k, v in codes.items()})
    amount = (_money(s.amount) * sign).round(2)
    cash_to_control = -1 if cfg["ledger_kind"] == "receivable" else 1
    control_effect = amount.where(~is_cash, amount * cash_to_control).where(in_control, 0.0).round(2)
    sub = pd.DataFrame({
        "entry_id": s.entry_id, "entity_id": s.entity_id,
        "doc_type": s.doc_code.map({k: v["doc_type"] for k, v in codes.items()}), "doc_code": s.doc_code,
        "doc_date": _dates(s.doc_date, sl["date_format"]), "amount": amount, "reference": s.reference,
        "period": _period(s.period, sl["period_format"]), "memo": s.memo, "is_cash": is_cash,
        "control_effect": control_effect})

    g = _read(dataset, difficulty, cfg["gl"])
    gl = pd.DataFrame({
        "je_id": g.je_id, "line_no": pd.to_numeric(g.line_no), "account": g.account,
        "debit": _money(g.debit), "credit": _money(g.credit), "period": _period(g.period, cfg["gl"]["period_format"]),
        "je_date": _dates(g.je_date, cfg["gl"]["date_format"]), "source": g.source,
        "source_id": g.source_id, "memo": g.memo})

    c = _read(dataset, difficulty, cfg["chart"])
    tmap = cfg["chart"]["type_map"]
    chart = pd.DataFrame({"account": c.account, "name": c.name, "type": c.type.map(tmap)})
    if chart.type.isna().any():
        raise ValueError("chart of accounts has account types missing from type_map")

    e = pd.read_csv(raw_dir(dataset, difficulty) / cfg["entities"]["file"], dtype=str, keep_default_na=False)
    ecols = cfg["entities"]["columns"]
    attrs = cfg["entities"].get("attributes", [])
    entity = pd.DataFrame({
        "entity_id": e[ecols["entity_id"]], "name": e[ecols["name"]],
        "attributes": [json.dumps({a: row[a] for a in attrs}) for _, row in e.iterrows()]})

    return dict(bank_txn=bank, subledger_txn=sub, gl_entry=gl, chart_of_accounts=chart, entity=entity)


def build_warehouse(dataset: str, difficulty: str = "standard") -> dict:
    cfg = dataset_config(dataset)
    tables = canonical_tables(dataset, difficulty)
    path = warehouse_path(dataset, difficulty)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    con = duckdb.connect(str(path))
    for name, df in tables.items():
        con.register("df", df)
        con.execute(f"CREATE TABLE {name} AS SELECT * FROM df")
        con.unregister("df")
    meta = {k: cfg[k] for k in ("dataset", "display_name", "ledger_kind", "entity_label", "control_account",
                                "cash_accounts", "materiality")}
    meta["patterns"] = cfg.get("patterns", {})
    con.execute("CREATE TABLE dataset_meta (key VARCHAR, value VARCHAR)")
    con.executemany("INSERT INTO dataset_meta VALUES (?, ?)", [(k, json.dumps(v)) for k, v in meta.items()])
    con.close()
    return {k: len(v) for k, v in tables.items()}
