"""Read-only investigation tools.

The agent gets a read-only DuckDB connection to the dataset warehouse (bank, sub-ledger, GL,
chart, entities, matches, exceptions). Ground truth lives in a different directory and is
never opened here. There is no tool that writes anything: approved fixes are written by the
review app after a human clicks Approve.

Every id that appears in a tool result is recorded in `seen_ids`; the guardrails only accept
evidence the agent actually looked at in this run.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

import duckdb

from close_copilot.config import ROOT, settings, warehouse_path

ID_PATTERN = re.compile(r"\b(?:[RSA][BLJ]-\d{6}|EX-[A-Z]+-\d{4})\b")

TOOLS = [
    {
        "name": "get_exception",
        "description": "Fetch one exception from the queue with the bank, sub-ledger and GL records it references, "
                       "its type, amount, age and any candidate matches the rules found.",
        "input_schema": {"type": "object", "properties": {"exception_id": {"type": "string"}},
                         "required": ["exception_id"]},
    },
    {
        "name": "search_bank",
        "description": "Search bank statement lines. All filters optional and combined with AND. Amounts are signed "
                       "(deposits positive, payments and returns negative); amount matches the absolute value to "
                       "the cent, amount_min/amount_max filter the absolute value. Each row shows how the rules "
                       "matched it (or that it is open).",
        "input_schema": {"type": "object", "properties": {
            "txn_id": {"type": "string"}, "date_from": {"type": "string", "description": "YYYY-MM-DD"},
            "date_to": {"type": "string"}, "amount": {"type": "number"}, "amount_min": {"type": "number"},
            "amount_max": {"type": "number"}, "reference_contains": {"type": "string"},
            "counterparty_contains": {"type": "string"}, "description_contains": {"type": "string"}}},
    },
    {
        "name": "search_subledger",
        "description": "Search sub-ledger documents (charges, fees, credits, payments, reversals). Amount sign: cash "
                       "documents are signed as cash (in positive, out negative); other documents are signed by "
                       "their effect on the entity balance. Filters optional and combined with AND.",
        "input_schema": {"type": "object", "properties": {
            "entry_id": {"type": "string"}, "entity_id": {"type": "string"},
            "doc_type": {"type": "string", "enum": ["charge", "fee", "credit", "payment", "reversal"]},
            "doc_code": {"type": "string"}, "date_from": {"type": "string"}, "date_to": {"type": "string"},
            "amount": {"type": "number"}, "amount_min": {"type": "number"}, "amount_max": {"type": "number"},
            "reference_contains": {"type": "string"}, "period": {"type": "string", "description": "YYYY-MM"}}},
    },
    {
        "name": "search_gl",
        "description": "Search general ledger journal lines. source_id links a journal to the sub-ledger document "
                       "that created it. Filters optional and combined with AND.",
        "input_schema": {"type": "object", "properties": {
            "je_id": {"type": "string"}, "account": {"type": "string"}, "period": {"type": "string"},
            "source_id": {"type": "string"}, "amount": {"type": "number"}, "memo_contains": {"type": "string"}}},
    },
    {
        "name": "get_entity_history",
        "description": "An entity's master record (tenant, customer or vendor) and its sub-ledger documents from "
                       "`months` months before `around_date` (default: today's close date) to one month after, "
                       "with a running balance.",
        "input_schema": {"type": "object", "properties": {
            "entity_id": {"type": "string"}, "months": {"type": "integer"},
            "around_date": {"type": "string", "description": "YYYY-MM-DD"}}, "required": ["entity_id"]},
    },
    {
        "name": "get_chart_of_accounts",
        "description": "The chart of accounts: account number, name and type (cash, AR, AP, revenue, expense, "
                       "suspense). Journal entries may only use these accounts.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_policy",
        "description": "Read a close policy section (for example materiality, cash, nsf, late_fees, discounts). "
                       "Call with topic 'index' to list the topics for this ledger.",
        "input_schema": {"type": "object", "properties": {"topic": {"type": "string"}}, "required": ["topic"]},
    },
]


def load_policies(dataset: str) -> dict[str, str]:
    text = Path(ROOT / "policies" / f"{dataset}.md").read_text(encoding="utf-8")
    sections = {}
    for block in re.split(r"^## ", text, flags=re.M)[1:]:
        head, _, body = block.partition("\n")
        sections[head.strip()] = body.strip()
    return sections


class ToolContext:
    def __init__(self, dataset: str, db_path: Path | None = None):
        self.dataset = dataset
        self.db_path = db_path or warehouse_path(dataset)
        # read_only: the connection itself cannot write, whatever SQL a bug might produce
        self.con = duckdb.connect(str(self.db_path), read_only=True)
        self.limit = settings()["agent"]["max_result_rows"]
        self.as_of = dt.date.fromisoformat(settings()["close"]["as_of_date"])
        self.policies = load_policies(dataset)
        self.seen_ids: set[str] = set()
        meta = dict(self.con.execute("SELECT key, value FROM dataset_meta").fetchall())
        self.meta = {k: json.loads(v) for k, v in meta.items()}
        self.chart = {a: (n, t) for a, n, t in self.con.execute(
            "SELECT account, name, type FROM chart_of_accounts").fetchall()}

    def close(self) -> None:
        self.con.close()

    # ---------- helpers ----------
    def _rows(self, query: str, params: list) -> list[dict]:
        cur = self.con.execute(query, params)
        cols = [d[0] for d in cur.description]
        out = []
        for row in cur.fetchmany(self.limit + 1):
            rec = {}
            for c, v in zip(cols, row):
                if isinstance(v, (dt.date, dt.datetime)):
                    v = v.isoformat()[:10]
                elif isinstance(v, float):
                    v = round(v, 2)
                rec[c] = v
            out.append(rec)
        return out

    def _result(self, rows: list[dict], **extra) -> dict:
        truncated = len(rows) > self.limit
        rows = rows[: self.limit]
        return {"rows": rows, "row_count": len(rows), "truncated": truncated, **extra}

    def record_seen(self, payload) -> None:
        self.seen_ids.update(ID_PATTERN.findall(json.dumps(payload, default=str)))

    def exists(self, record_id: str) -> bool:
        q = {"B": "SELECT 1 FROM bank_txn WHERE txn_id = ?", "L": "SELECT 1 FROM subledger_txn WHERE entry_id = ?",
             "J": "SELECT 1 FROM gl_entry WHERE je_id = ?"}
        if record_id.startswith("EX-"):
            return bool(self.con.execute("SELECT 1 FROM exceptions WHERE exception_id = ?", [record_id]).fetchone())
        m = re.match(r"^[RSA]([BLJ])-\d{6}$", record_id)
        return bool(m and self.con.execute(q[m.group(1)], [record_id]).fetchone())

    # ---------- dispatch ----------
    def call(self, name: str, args: dict) -> dict:
        fn = getattr(self, f"t_{name}", None)
        if fn is None:
            raise ValueError(f"unknown tool {name}")
        result = fn(**(args or {}))
        self.record_seen(result)
        return result

    # ---------- tools ----------
    def t_get_exception(self, exception_id: str) -> dict:
        rows = self._rows("SELECT * FROM exceptions WHERE exception_id = ?", [exception_id])
        if not rows:
            return {"error": f"no exception {exception_id}"}
        ex = rows[0]
        for k in ("bank_ids", "entry_ids", "je_ids", "candidates"):
            ex[k] = json.loads(ex[k])
        bank = self._bank_rows(ex["bank_ids"])
        sub = self._sub_rows(ex["entry_ids"])
        gl = self._rows("SELECT je_id, line_no, account, debit, credit, period, source_id, memo FROM gl_entry "
                        "WHERE list_contains(?, je_id) ORDER BY je_id, line_no", [ex["je_ids"]]) if ex["je_ids"] else []
        return {"exception": ex, "bank_records": bank, "subledger_records": sub, "gl_lines": gl,
                "ledger": {k: self.meta[k] for k in ("display_name", "ledger_kind", "entity_label",
                                                     "control_account", "cash_accounts")}}

    def _bank_rows(self, ids: list[str]) -> list[dict]:
        if not ids:
            return []
        return self._rows(_BANK_SELECT + " WHERE list_contains(?, b.txn_id) ORDER BY b.post_date", [ids])

    def _sub_rows(self, ids: list[str]) -> list[dict]:
        if not ids:
            return []
        return self._rows(_SUB_SELECT + " WHERE list_contains(?, s.entry_id) ORDER BY s.doc_date", [ids])

    def t_search_bank(self, txn_id=None, date_from=None, date_to=None, amount=None, amount_min=None, amount_max=None,
                      reference_contains=None, counterparty_contains=None, description_contains=None) -> dict:
        where, p = [], []
        if txn_id:
            where.append("b.txn_id = ?"); p.append(txn_id)
        if date_from:
            where.append("b.post_date >= CAST(? AS DATE)"); p.append(date_from)
        if date_to:
            where.append("b.post_date <= CAST(? AS DATE)"); p.append(date_to)
        if amount is not None:
            where.append("abs(abs(b.amount) - ?) < 0.005"); p.append(abs(float(amount)))
        if amount_min is not None:
            where.append("abs(b.amount) >= ?"); p.append(float(amount_min))
        if amount_max is not None:
            where.append("abs(b.amount) <= ?"); p.append(float(amount_max))
        for col, val in (("reference", reference_contains), ("counterparty", counterparty_contains),
                         ("description", description_contains)):
            if val:
                where.append(f"upper(b.{col}) LIKE ?"); p.append(f"%{str(val).upper()}%")
        sql = _BANK_SELECT + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY b.post_date, b.txn_id"
        return self._result(self._rows(sql, p))

    def t_search_subledger(self, entry_id=None, entity_id=None, doc_type=None, doc_code=None, date_from=None,
                           date_to=None, amount=None, amount_min=None, amount_max=None, reference_contains=None,
                           period=None) -> dict:
        where, p = [], []
        for col, val in (("entry_id", entry_id), ("entity_id", entity_id), ("doc_type", doc_type),
                         ("doc_code", doc_code), ("period", period)):
            if val:
                where.append(f"s.{col} = ?"); p.append(val)
        if date_from:
            where.append("s.doc_date >= CAST(? AS DATE)"); p.append(date_from)
        if date_to:
            where.append("s.doc_date <= CAST(? AS DATE)"); p.append(date_to)
        if amount is not None:
            where.append("abs(abs(s.amount) - ?) < 0.005"); p.append(abs(float(amount)))
        if amount_min is not None:
            where.append("abs(s.amount) >= ?"); p.append(float(amount_min))
        if amount_max is not None:
            where.append("abs(s.amount) <= ?"); p.append(float(amount_max))
        if reference_contains:
            where.append("upper(s.reference) LIKE ?"); p.append(f"%{str(reference_contains).upper()}%")
        sql = _SUB_SELECT + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY s.doc_date, s.entry_id"
        return self._result(self._rows(sql, p))

    def t_search_gl(self, je_id=None, account=None, period=None, source_id=None, amount=None,
                    memo_contains=None) -> dict:
        where, p = [], []
        for col, val in (("je_id", je_id), ("account", account), ("period", period), ("source_id", source_id)):
            if val:
                where.append(f"{col} = ?"); p.append(val)
        if amount is not None:
            where.append("abs(greatest(debit, credit) - ?) < 0.005"); p.append(abs(float(amount)))
        if memo_contains:
            where.append("upper(memo) LIKE ?"); p.append(f"%{str(memo_contains).upper()}%")
        if not where:
            return {"error": "search_gl needs at least one filter"}
        sql = ("SELECT je_id, line_no, account, debit, credit, period, je_date, source, source_id, memo FROM gl_entry"
               " WHERE " + " AND ".join(where) + " ORDER BY je_date, je_id, line_no")
        return self._result(self._rows(sql, p))

    def t_get_entity_history(self, entity_id: str, months: int = 3, around_date: str | None = None) -> dict:
        ent = self._rows("SELECT entity_id, name, attributes FROM entity WHERE entity_id = ?", [entity_id])
        if not ent:
            return {"error": f"no entity {entity_id}"}
        ent[0]["attributes"] = json.loads(ent[0]["attributes"])
        center = dt.date.fromisoformat(around_date) if around_date else self.as_of
        months = max(1, min(int(months or 3), 12))
        start = center - dt.timedelta(days=31 * months)
        end = center + dt.timedelta(days=31)
        opening = self.con.execute("SELECT coalesce(sum(control_effect), 0) FROM subledger_txn WHERE entity_id = ? "
                                   "AND doc_date < ?", [entity_id, start]).fetchone()[0]
        rows = self._rows(
            "SELECT entry_id, doc_code, doc_type, doc_date, amount, reference, period, memo, "
            f"round(? + sum(control_effect) OVER (ORDER BY doc_date, entry_id), 2) AS running_balance "
            "FROM subledger_txn WHERE entity_id = ? AND doc_date BETWEEN ? AND ? ORDER BY doc_date, entry_id",
            [float(opening), entity_id, start, end])
        self.limit, old = 60, self.limit
        try:
            res = self._result(rows, entity=ent[0], window=[start.isoformat(), end.isoformat()],
                               opening_balance=round(float(opening), 2),
                               balance_note=("running_balance is what the entity owes us" if
                                             self.meta["ledger_kind"] == "receivable" else
                                             "running_balance is what we owe the entity"))
        finally:
            self.limit = old
        return res

    def t_get_chart_of_accounts(self) -> dict:
        return {"accounts": [{"account": a, "name": n, "type": t} for a, (n, t) in sorted(self.chart.items())]}

    def t_get_policy(self, topic: str) -> dict:
        key = (topic or "").strip().lower().replace(" ", "_")
        if key in self.policies:
            return {"topic": key, "policy": self.policies[key]}
        return {"topics": sorted(self.policies), "note": "unknown topic" if key != "index" else ""}


_BANK_SELECT = """
SELECT b.txn_id, b.post_date, b.amount, b.description, b.reference, b.counterparty,
       coalesce(any_value(h.status), 'open') AS match_status, any_value(h.rule) AS match_rule,
       list(l2.record_id) FILTER (WHERE l2.side = 'sub') AS matched_entry_ids
FROM bank_txn b
LEFT JOIN match_line l ON l.side = 'bank' AND l.record_id = b.txn_id
LEFT JOIN match_header h ON h.match_id = l.match_id
LEFT JOIN match_line l2 ON l2.match_id = l.match_id
"""
_BANK_SELECT = f"SELECT * FROM ({_BANK_SELECT} GROUP BY b.txn_id, b.post_date, b.amount, b.description, " \
               f"b.reference, b.counterparty) b"

_SUB_SELECT = """
SELECT s.entry_id, s.entity_id, s.doc_type, s.doc_code, s.doc_date, s.amount, s.reference, s.period, s.memo,
       coalesce(any_value(h.status), CASE WHEN any_value(s.is_cash) THEN 'open' ELSE 'not_cash' END) AS match_status,
       list(l2.record_id) FILTER (WHERE l2.side = 'bank') AS matched_bank_ids
FROM subledger_txn s
LEFT JOIN match_line l ON l.side = 'sub' AND l.record_id = s.entry_id
LEFT JOIN match_header h ON h.match_id = l.match_id
LEFT JOIN match_line l2 ON l2.match_id = l.match_id
"""
_SUB_SELECT = (f"SELECT * FROM ({_SUB_SELECT} GROUP BY s.entry_id, s.entity_id, s.doc_type, s.doc_code, "
               f"s.doc_date, s.amount, s.reference, s.period, s.memo) s")
