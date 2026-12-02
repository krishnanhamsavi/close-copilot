"""Human review store: agent runs (the audit trail), reviewer decisions and approved fixes.

This is the only place anything gets written after matching, and only on a reviewer's
click. The agent never touches it.
"""
from __future__ import annotations

import datetime as dt
import json
import uuid

import duckdb
import pandas as pd

from close_copilot.agent.guardrails import validate
from close_copilot.agent.schema import FixProposal
from close_copilot.agent.tools import ToolContext
from close_copilot.config import path, results_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_runs (
    run_id VARCHAR PRIMARY KEY, suite VARCHAR, dataset VARCHAR, exception_id VARCHAR, prompt_version VARCHAR,
    model VARCHAR, started_at VARCHAR, final_status VARCHAR, category VARCHAR, action VARCHAR, confidence VARCHAR,
    proposal JSON, tool_calls JSON, attempts JSON, cost_usd DOUBLE, latency_s DOUBLE, error VARCHAR);
CREATE TABLE IF NOT EXISTS review_decisions (
    decision_id VARCHAR PRIMARY KEY, dataset VARCHAR, exception_id VARCHAR, run_id VARCHAR, decision VARCHAR,
    reviewer VARCHAR, decided_at VARCHAR, reason VARCHAR, final_proposal JSON);
CREATE TABLE IF NOT EXISTS approved_adjustments (
    adjustment_id VARCHAR PRIMARY KEY, decision_id VARCHAR, dataset VARCHAR, exception_id VARCHAR, action VARCHAR,
    journal_lines JSON, subledger_adjustment JSON, approved_by VARCHAR, approved_at VARCHAR);
"""


def connect(read_only: bool = False) -> duckdb.DuckDBPyConnection:
    p = path("review_db")
    p.parent.mkdir(parents=True, exist_ok=True)
    if read_only and not p.exists():
        read_only = False
    con = duckdb.connect(str(p), read_only=read_only)
    if not read_only:
        con.execute(SCHEMA)
    return con


def _rows_from_file(f, suite: str) -> list[dict]:
    rows = []
    for line in f.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        p = r.get("proposal") or {}
        rows.append(dict(run_id=r["run_id"], suite=suite, dataset=r["dataset"], exception_id=r["exception_id"],
                         prompt_version=r.get("prompt_version"), model=",".join(r.get("models_used") or []),
                         started_at=r.get("started_at"), final_status=r.get("final_status"),
                         category=p.get("root_cause_category"), action=p.get("action"), confidence=p.get("confidence"),
                         proposal=json.dumps(p), tool_calls=json.dumps(r.get("tool_calls")),
                         attempts=json.dumps(r.get("attempts")), cost_usd=r.get("cost_usd"),
                         latency_s=r.get("latency_s"), error=r.get("error")))
    return rows


def sync_runs() -> int:
    """Load every saved agent run (eval, red team and live) into the review store."""
    d = results_dir() / "agent_runs"
    rows = []
    for f in sorted(d.glob("*.jsonl")) if d.exists() else []:
        suite = f.stem.split("_", 1)[0]
        if suite == "redteam":
            continue  # red team exceptions live in a separate warehouse, not the close queue
        rows += _rows_from_file(f, suite)
    con = connect()
    con.execute("DELETE FROM agent_runs")
    if rows:
        df = pd.DataFrame(rows)
        con.register("df", df)
        con.execute("INSERT INTO agent_runs SELECT * FROM df")
        con.unregister("df")
    con.close()
    return len(rows)


def append_live_run(run: dict) -> None:
    f = results_dir() / "agent_runs" / f"live_{run['dataset']}.jsonl"
    f.parent.mkdir(parents=True, exist_ok=True)
    with open(f, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(run, default=str) + "\n")


def check_reviewer_entry(dataset: str, proposal: FixProposal) -> list[str]:
    """Edited entries go through the same structural checks as agent proposals (balance, chart,
    whole cents, cash needs bank evidence). Materiality does not apply: a person is approving."""
    ctx = ToolContext(dataset)
    try:
        r = validate(proposal, chart=ctx.chart, cash_accounts=ctx.meta["cash_accounts"], materiality=float("inf"),
                     seen_ids=set(proposal.evidence), exists=ctx.exists,
                     entity_exists=lambda e: bool(ctx.con.execute("SELECT 1 FROM entity WHERE entity_id = ?",
                                                                  [e]).fetchone()))
    finally:
        ctx.close()
    return r.violations


def record_decision(dataset: str, exception_id: str, run_id: str | None, decision: str, reviewer: str,
                    reason: str = "", final: FixProposal | None = None) -> str:
    if decision not in ("approved", "edited", "rejected"):
        raise ValueError(decision)
    if not reviewer.strip():
        raise ValueError("reviewer name is required")
    if decision == "rejected" and not reason.strip():
        raise ValueError("a reason is required to reject")
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    did = uuid.uuid4().hex[:12]
    con = connect()
    try:
        con.execute("INSERT INTO review_decisions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [did, dataset, exception_id, run_id, decision, reviewer.strip(), now, reason.strip(),
                     json.dumps(final.model_dump()) if final else None])
        if decision in ("approved", "edited") and final and final.action in ("journal_entry", "subledger_adjustment"):
            con.execute("INSERT INTO approved_adjustments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        [uuid.uuid4().hex[:12], did, dataset, exception_id, final.action,
                         json.dumps([ln.model_dump() for ln in final.journal_lines]),
                         json.dumps(final.subledger_adjustment.model_dump()), reviewer.strip(), now])
    finally:
        con.close()
    return did
