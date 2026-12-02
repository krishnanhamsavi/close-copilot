"""Deterministic matching, most certain pass first, then the exception queue.

Passes (SQL in sql/):
  1  exact             same amount, reference and date
  2  tolerance         same amount, date within N days, fuzzy reference
  3  one to many       3a shared batch reference, 3b bounded subset sum (no shared reference)
  4  known patterns    4a NSF / returned item pairs, 4b same reference with an amount variance
  5  GL tie out        5a line level by source id, 5b period totals on the control account
Every match records the pass and rule that made it. Anything left over, or matched with a
variance, becomes a typed and aged exception.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from collections import defaultdict

import duckdb
import pandas as pd

from close_copilot.config import ROOT, settings, warehouse_path

SQL_DIR = ROOT / "sql"
STOPWORDS = {"INC", "LLC", "LTD", "PLC", "CO", "CORP", "GROUP", "AND", "THE", "SONS", "COMPANY", "OF", "PAYMENT",
             "ACH", "CREDIT", "PMT"}


def aslist(x) -> list:
    """DuckDB LIST columns arrive as arrays, lists or NA."""
    if x is None or (not hasattr(x, "__len__") and pd.isna(x)):
        return []
    return list(x)


def sql(name: str) -> str:
    return (SQL_DIR / name).read_text(encoding="utf-8")


def tokens(name: str | None) -> set[str]:
    return {t for t in re.findall(r"[A-Z]{2,}", (name or "").upper()) if t not in STOPWORDS}


def find_subsets(target: int, items: list[tuple[str, int]], max_size: int, max_solutions: int = 2,
                 node_budget: int = 200_000) -> list[list[str]]:
    """Subsets of 2..max_size items whose cents sum exactly to target (all same sign).

    Bounded depth first search over items sorted by size, pruned on the running total.
    Stops after max_solutions (the caller only accepts a unique solution) or the node budget.
    """
    target = abs(target)
    vals = sorted(((abs(c), i) for i, c in items), reverse=True)
    sols: list[list[str]] = []
    nodes = 0

    def dfs(start: int, remaining: int, chosen: list[str]) -> None:
        nonlocal nodes
        if len(sols) >= max_solutions or nodes > node_budget:
            return
        for k in range(start, len(vals)):
            nodes += 1
            v, i = vals[k]
            if v > remaining:
                continue
            if v == remaining:
                if len(chosen) + 1 >= 2:
                    sols.append(chosen + [i])
                    if len(sols) >= max_solutions:
                        return
                continue
            if len(chosen) + 1 < max_size:
                # prune: even the largest remaining items cannot reach the target
                rest = vals[k + 1:k + 1 + (max_size - len(chosen) - 1)]
                if v + sum(x for x, _ in rest) >= remaining:
                    dfs(k + 1, remaining - v, chosen + [i])

    dfs(0, target, [])
    return sols


class Matcher:
    def __init__(self, dataset: str, difficulty: str = "standard", db_path=None):
        self.dataset = dataset
        self.cfg = settings()["matching"]
        self.con = duckdb.connect(str(db_path or warehouse_path(dataset, difficulty)))
        meta = dict(self.con.execute("SELECT key, value FROM dataset_meta").fetchall())
        self.meta = {k: json.loads(v) for k, v in meta.items()}
        self.con.execute(sql("00_setup.sql"))
        self._next = 1
        self._hdr: list[dict] = []
        self._lines: list[dict] = []
        self.nsf_hints: dict[str, dict] = {}
        self.summary: dict = {}

    # ---------- recording ----------
    def record(self, pass_no: int, rule: str, bank_ids: list[str], entry_ids: list[str], bank_total: float,
               sub_total: float, status: str = "cleared", hint: str | None = None) -> None:
        mid = self._next
        self._next += 1
        self._hdr.append(dict(match_id=mid, pass_=pass_no, rule=rule, bank_total=round(bank_total, 2),
                              sub_total=round(sub_total, 2), variance=round(bank_total - sub_total, 2),
                              status=status, hint=hint))
        self._lines += [dict(match_id=mid, side="bank", record_id=b) for b in bank_ids]
        self._lines += [dict(match_id=mid, side="sub", record_id=e) for e in entry_ids]

    def flush(self) -> None:
        if self._hdr:
            h = pd.DataFrame(self._hdr).rename(columns={"pass_": "pass"})
            self.con.register("h", h)
            self.con.execute("INSERT INTO match_header SELECT match_id, pass, rule, bank_total, sub_total, variance, "
                             "status, hint FROM h")
            self.con.unregister("h")
        if self._lines:
            ln = pd.DataFrame(self._lines)
            self.con.register("ln", ln)
            self.con.execute("INSERT INTO match_line SELECT match_id, side, record_id FROM ln")
            self.con.unregister("ln")
        self._hdr, self._lines = [], []

    def q(self, name: str, **params) -> pd.DataFrame:
        return self.con.execute(sql(name), params or None).df()

    @staticmethod
    def greedy(df: pd.DataFrame, left: str, right: str, score: str) -> list[tuple]:
        used_l, used_r, out = set(), set(), []
        # explicit tie breakers: DuckDB returns rows in no fixed order, and results must be reproducible
        ordered = df.sort_values([score, left, right], ascending=[False, True, True], kind="mergesort")
        for row in ordered.itertuples(index=False):
            a, b = getattr(row, left), getattr(row, right)
            if a in used_l or b in used_r:
                continue
            used_l.add(a)
            used_r.add(b)
            out.append(row)
        return out

    def amounts(self) -> tuple[dict, dict]:
        bank = dict(self.con.execute("SELECT txn_id, CAST(amount AS DOUBLE) FROM bank_txn").fetchall())
        sub = dict(self.con.execute("SELECT entry_id, CAST(amount AS DOUBLE) FROM subledger_txn").fetchall())
        return bank, sub

    # ---------- passes ----------
    def run(self) -> dict:
        bank_amt, sub_amt = self.amounts()
        c = self.cfg

        # pass 1
        for r in self.greedy(self.q("01_pass1_exact.sql"), "txn_id", "entry_id", "score"):
            self.record(1, "exact", [r.txn_id], [r.entry_id], bank_amt[r.txn_id], sub_amt[r.entry_id])
        self.flush()

        # pass 2
        df = self.q("02_pass2_tolerance.sql", window=c["date_window_days"], ref_sim=c["ref_similarity"])
        for r in self.greedy(df, "txn_id", "entry_id", "score"):
            self.record(2, "tolerance", [r.txn_id], [r.entry_id], bank_amt[r.txn_id], sub_amt[r.entry_id])
        self.flush()

        # pass 3a: shared batch reference
        used: set[str] = set()
        for r in self.q("03a_pass3_reference_groups.sql", window=c["group_window_days"]).itertuples():
            ids = list(r.entry_ids)
            if r.txn_id in used or used.intersection(ids):
                continue
            used.add(r.txn_id)
            used.update(ids)
            self.record(3, "reference_group", [r.txn_id], ids, bank_amt[r.txn_id], sum(sub_amt[i] for i in ids))
        self.flush()

        # pass 3b: bounded subset sum
        self._subset_sum(bank_amt, sub_amt)
        self.flush()

        # pass 4a: NSF pairs
        for r in self.q("04a_pass4_nsf_reversals.sql", nsf_window=c["nsf_window_days"]).itertuples():
            if r.return_txn_id in self.nsf_hints or r.return_txn_id in used:
                continue
            if isinstance(r.reversal_entry_id, str):
                if r.reversal_entry_id in used:
                    continue
                used.update([r.return_txn_id, r.reversal_entry_id])
                self.record(4, "nsf_pair", [r.return_txn_id], [r.reversal_entry_id], bank_amt[r.return_txn_id],
                            sub_amt[r.reversal_entry_id], hint="nsf_reversal")
            else:
                self.nsf_hints[r.return_txn_id] = dict(deposit_txn_id=r.deposit_txn_id,
                                                       deposit_entry_id=r.deposit_entry_id, entity_id=r.entity_id)
        self.flush()

        # pass 4b: same reference, amount variance
        df = self.q("04b_pass4_reference_variance.sql", window=c["variance_window_days"])
        if len(df):
            df["rel"] = df.variance.abs() / df.sub_total.abs()
            df["key"] = -(df.rel + 0.01 * df.day_gap)
            df["first_entry"] = df.entry_ids.map(lambda x: list(x)[0])
            df = df.sort_values(["key", "txn_id", "first_entry"], ascending=[False, True, True], kind="mergesort")
            fee = (self.meta.get("patterns") or {}).get("net_of_fee")
            taken: set[str] = set()
            for r in df.itertuples():
                ids = list(r.entry_ids)
                if r.txn_id in taken or taken.intersection(ids):
                    continue
                taken.add(r.txn_id)
                taken.update(ids)
                hint = "reference_variance"
                if fee and r.n_payments:
                    expected = r.gross_payments * fee["fee_pct"] + fee["fee_fixed"] * r.n_payments
                    if abs((r.sub_total - r.bank_amount) - expected) <= fee["tolerance"]:
                        hint = "net_of_fee"
                self.record(4, "reference_variance", [r.txn_id], ids, r.bank_amount, r.sub_total,
                            status="exception", hint=hint)
        self.flush()

        self._entity_check()
        self.flush()
        return self._build_exceptions()

    def _subset_sum(self, bank_amt: dict, sub_amt: dict) -> None:
        c = self.cfg
        pool = self.q("03b_pass3_subset_candidates.sql", window=c["group_window_days"])
        if pool.empty:
            return
        ent = self.con.execute("SELECT entity_id, name FROM entity").fetchall()
        ent_tokens = {e: tokens(n) for e, n in ent}
        taken: set[str] = set()
        for txn_id, grp in sorted(pool.groupby("txn_id"), key=lambda kv: (-abs(kv[1].bank_amount.iloc[0]), kv[0])):
            grp = grp[~grp.entry_id.isin(taken)]
            if len(grp) < 2:
                continue
            cp = tokens(grp.counterparty.iloc[0])
            if cp:
                same = grp[[bool(cp) and len(cp & ent_tokens.get(e, set())) >= min(2, len(cp))
                            for e in grp.entity_id]]
                if len(same) >= 2:
                    grp = same
            grp = grp.sort_values(["day_gap", "entry_id"], kind="mergesort").head(c["max_group_candidates"])
            items = [(r.entry_id, int(round(r.amount * 100))) for r in grp.itertuples()]
            sols = find_subsets(int(round(grp.bank_amount.iloc[0] * 100)), items, c["max_group_size"])
            if len(sols) == 1:
                ids = sorted(sols[0])
                taken.update(ids)
                self.record(3, "subset_sum", [txn_id], ids, bank_amt[txn_id], sum(sub_amt[i] for i in ids))

    def _entity_check(self) -> None:
        """Flag 1:1 matches where the bank names one party and the sub-ledger another."""
        df = self.con.execute("""
            SELECT h.match_id, b.txn_id, b.counterparty, s.entry_id, s.entity_id, e.name
            FROM match_header h
            JOIN match_line mb ON mb.match_id = h.match_id AND mb.side = 'bank'
            JOIN match_line ms ON ms.match_id = h.match_id AND ms.side = 'sub'
            JOIN bank_txn b ON b.txn_id = mb.record_id
            JOIN subledger_txn s ON s.entry_id = ms.record_id
            LEFT JOIN entity e ON e.entity_id = s.entity_id
            WHERE h.pass IN (1, 2) AND coalesce(b.counterparty, '') <> ''""").df()
        ent = self.con.execute("SELECT entity_id, name FROM entity").fetchall()
        index: dict[str, set[str]] = defaultdict(set)
        ent_tokens = {}
        for e, n in ent:
            ent_tokens[e] = tokens(n)
            for t in ent_tokens[e]:
                index[t].add(e)
        flagged = []
        for r in df.itertuples():
            cp = tokens(r.counterparty)
            if not cp or cp & ent_tokens.get(r.entity_id, set()):
                continue
            best, best_n = None, 0
            for e in set().union(*(index.get(t, set()) for t in cp)):
                n = len(cp & ent_tokens[e])
                if n > best_n:
                    best, best_n = e, n
            if best and best_n >= min(2, len(cp)):
                flagged.append((r.match_id, best))
        for mid, other in flagged:
            self.con.execute("UPDATE match_header SET status = 'exception', hint = ? WHERE match_id = ?",
                             [f"entity_mismatch:{other}", mid])

    # ---------- exceptions ----------
    def _build_exceptions(self) -> dict:
        as_of = dt.date.fromisoformat(settings()["close"]["as_of_date"])
        con = self.con
        bank = con.execute("SELECT * FROM bank_txn").df().set_index("txn_id")
        sub = con.execute("SELECT s.*, e.name AS entity_name FROM subledger_txn s LEFT JOIN entity e USING (entity_id)"
                          ).df().set_index("entry_id")
        gl_by_source = con.execute("SELECT source_id, list(DISTINCT je_id) FROM gl_entry GROUP BY source_id").fetchall()
        je_map = {s: list(j) for s, j in gl_by_source}
        rows: list[dict] = []
        consumed_bank: set[str] = set()
        consumed_sub: set[str] = set()

        def add(exc_type, hint, amount, signed, date, bank_ids=(), entry_ids=(), je_ids=(), entity_id=None,
                period=None, candidates=None, summary=""):
            je = list(je_ids) or sorted({j for e in entry_ids for j in je_map.get(e, [])})
            date = pd.Timestamp(date).date() if date is not None and not pd.isna(date) else None
            rows.append(dict(exc_type=exc_type, hint=hint, amount=round(abs(amount), 2), signed_amount=round(signed, 2),
                             record_date=date, age_days=(as_of - date).days if date else None,
                             entity_id=entity_id, period=period or (f"{date:%Y-%m}" if date else None),
                             bank_ids=json.dumps(list(bank_ids)), entry_ids=json.dumps(list(entry_ids)),
                             je_ids=json.dumps(je), candidates=json.dumps(candidates or []), summary=summary))

        # matched with a variance, or matched to the wrong party
        ex_matches = con.execute("""
            SELECT h.match_id, h.rule, h.hint, h.bank_total, h.sub_total, h.variance,
                   list(l.record_id) FILTER (WHERE l.side = 'bank') AS bank_ids,
                   list(l.record_id) FILTER (WHERE l.side = 'sub') AS entry_ids
            FROM match_header h JOIN match_line l USING (match_id)
            WHERE h.status = 'exception' GROUP BY ALL""").df()
        for r in ex_matches.itertuples():
            b_ids, e_ids = list(r.bank_ids), list(r.entry_ids)
            consumed_bank.update(b_ids)
            consumed_sub.update(e_ids)
            b0 = bank.loc[b_ids[0]]
            s0 = sub.loc[e_ids[0]]
            if r.hint.startswith("entity_mismatch"):
                other = r.hint.split(":", 1)[1]
                add("entity_mismatch", "entity_mismatch", float(r.bank_total), float(r.bank_total), b0.post_date,
                    b_ids, e_ids, entity_id=s0.entity_id,
                    candidates=[{"entity_id": other, "reason": "bank counterparty name"}],
                    summary=(f"Bank {b_ids[0]} from '{b0.counterparty}' for {float(r.bank_total):.2f} was matched to "
                             f"sub-ledger {e_ids[0]} posted to {s0.entity_id} ({s0.entity_name}); the payer name "
                             f"resembles {other}."))
            else:
                ref = b0.reference
                add("amount_difference", r.hint, float(r.variance), float(r.variance), b0.post_date, b_ids, e_ids,
                    entity_id=s0.entity_id if len(e_ids) == 1 else None,
                    summary=(f"Bank {b_ids[0]} for {float(r.bank_total):.2f} (ref {ref}) vs {len(e_ids)} sub-ledger "
                             f"document(s) totalling {float(r.sub_total):.2f}; variance {float(r.variance):.2f}."
                             + (" Pattern: payout net of processor fees." if r.hint == "net_of_fee" else "")))

        # duplicates
        dups = self.q("06_duplicates.sql", window=self.cfg["duplicate_window_days"])
        seen_bank_pairs = set()
        for r in dups.itertuples():
            if r.side == "subledger":
                a, b2 = sub.loc[r.first_id], sub.loc[r.second_id]
                add("duplicate_suspect", "subledger_duplicate", float(r.amount), float(r.amount), b2.doc_date, (),
                    [r.first_id, r.second_id], entity_id=r.entity_id, period=b2.period,
                    summary=(f"{r.entity_id} ({a.entity_name}) has two {a.doc_code} documents for "
                             f"{float(r.amount):.2f}: {r.first_id} ref {a.reference} on {a.doc_date:%Y-%m-%d} and "
                             f"{r.second_id} ref {b2.reference} on {b2.doc_date:%Y-%m-%d}."))
            else:
                pair = frozenset([r.first_id, r.second_id])
                if pair in seen_bank_pairs or r.second_id in consumed_bank:
                    continue
                seen_bank_pairs.add(pair)
                consumed_bank.add(r.second_id)
                u = bank.loc[r.second_id]
                add("duplicate_suspect", "bank_duplicate", float(u.amount), float(u.amount), u.post_date,
                    [r.second_id, r.first_id], (),
                    summary=(f"Bank {r.second_id} repeats bank {r.first_id}: same amount {float(u.amount):.2f}, "
                             f"reference {u.reference} and counterparty '{u.counterparty}'."))

        # unmatched bank lines
        open_bank = con.execute("SELECT txn_id FROM bank_open ORDER BY txn_id").fetchall()
        open_sub = con.execute("SELECT entry_id FROM sub_open ORDER BY entry_id").fetchall()
        open_sub_ids = [x[0] for x in open_sub if x[0] not in consumed_sub]
        open_sub_df = sub.loc[open_sub_ids] if open_sub_ids else sub.iloc[0:0]
        open_bank_ids = [x[0] for x in open_bank if x[0] not in consumed_bank]
        open_bank_df = bank.loc[open_bank_ids] if open_bank_ids else bank.iloc[0:0]

        def near(amount, date, frame, date_col, id_col_name):
            if frame.empty:
                return []
            f = frame[(frame.amount - amount).abs() < 0.005]
            f = f[(pd.to_datetime(f[date_col]) - pd.Timestamp(date)).abs().dt.days <= 60]
            return [{id_col_name: i, "reason": "same amount, open on the other side"} for i in f.index[:3]]

        for txn_id, b0 in open_bank_df.iterrows():
            hint, cands = None, near(b0.amount, b0.post_date, open_sub_df, "doc_date", "entry_id")
            summary = (f"Bank {txn_id} on {b0.post_date:%Y-%m-%d} for {float(b0.amount):.2f} ('{b0.description}', ref "
                       f"{b0.reference}) has no sub-ledger match.")
            if txn_id in self.nsf_hints:
                h = self.nsf_hints[txn_id]
                hint = "nsf_reversal"
                cands = [{"txn_id": h["deposit_txn_id"], "reason": "original deposit with the same reference"},
                         {"entry_id": h["deposit_entry_id"], "reason": "sub-ledger receipt matched to that deposit"}]
                summary += (f" It mirrors earlier deposit {h['deposit_txn_id']} (matched to {h['deposit_entry_id']}, "
                            f"entity {h['entity_id']}); no sub-ledger reversal was found.")
            add("unmatched_bank", hint, float(b0.amount), float(b0.amount), b0.post_date, [txn_id], (),
                entity_id=self.nsf_hints.get(txn_id, {}).get("entity_id"), candidates=cands, summary=summary)

        for entry_id, s0 in open_sub_df.iterrows():
            cands = near(s0.amount, s0.doc_date, open_bank_df, "post_date", "txn_id")
            add("unmatched_subledger", None, float(s0.amount), float(s0.amount), s0.doc_date, (), [entry_id],
                entity_id=s0.entity_id, period=s0.period, candidates=cands,
                summary=(f"Sub-ledger {entry_id} ({s0.doc_code}) for {float(s0.amount):.2f} posted to {s0.entity_id} "
                         f"on {s0.doc_date:%Y-%m-%d}, ref {s0.reference}, has no bank match."))

        # pass 5: GL tie out
        lines = self.q("05a_gl_line_tieout.sql")
        explained = defaultdict(float)
        for r in lines.itertuples():
            if r.break_type == "gl_source_not_found":
                add("gl_variance", r.break_type, float(r.gl_amount), float(r.gl_amount), None, (), (),
                    je_ids=aslist(r.je_ids),
                    summary=f"GL journal(s) {aslist(r.je_ids)} cite a sub-ledger source that does not exist.")
                continue
            s0 = sub.loc[r.entry_id]
            diff = float(r.sub_amount) - float(r.gl_amount)
            explained[r.period] += float(r.control_effect) * (diff / float(r.sub_amount) if r.sub_amount else 0)
            text = ("has no GL posting" if r.break_type == "missing_gl_posting"
                    else f"posted to the GL for {float(r.gl_amount):.2f}")
            add("gl_variance", r.break_type, diff, diff, s0.doc_date, (), [r.entry_id],
                je_ids=aslist(r.je_ids), entity_id=s0.entity_id, period=s0.period,
                summary=(f"Sub-ledger {r.entry_id} ({s0.doc_code}) for {abs(float(s0.amount)):.2f} on {s0.entity_id} "
                         f"{text}."))
        sign = 1 if self.meta["ledger_kind"] == "receivable" else -1
        periods = self.q("05b_gl_period_tieout.sql", sign=sign, control_account=self.meta["control_account"])
        unexplained = []
        for r in periods.itertuples():
            resid = round(float(r.variance) - explained.get(r.period, 0.0), 2)
            if abs(resid) > 0.01:
                unexplained.append(r.period)
                last = dt.date.fromisoformat(r.period + "-01")
                add("gl_variance", "period_tieout", resid, resid, last, period=r.period,
                    summary=(f"Control account {self.meta['control_account']} moved {float(r.gl_movement):.2f} in "
                             f"{r.period} vs {float(r.sub_movement):.2f} in the sub-ledger; {resid:.2f} is not "
                             f"explained by line level breaks."))

        ex = pd.DataFrame(rows, dtype=object)
        for col in ("hint", "entity_id", "period"):
            if col in ex:
                ex[col] = [v if isinstance(v, str) else None for v in ex[col]]
        for col in ("amount", "signed_amount"):
            if col in ex:
                ex[col] = ex[col].astype(float)
        if "age_days" in ex:
            ex["age_days"] = pd.array([None if v is None else int(v) for v in ex.age_days], dtype="Int64")
        prefix = {"rent": "R", "subscriptions": "S", "ap": "A"}.get(self.dataset, self.dataset[:1].upper())
        if not ex.empty:
            ex = ex.sort_values(["exc_type", "record_date", "amount", "bank_ids", "entry_ids", "je_ids"],
                                na_position="last", kind="mergesort").reset_index(drop=True)
            ex.insert(0, "exception_id", [f"EX-{prefix}-{i + 1:04d}" for i in range(len(ex))])
            ex.insert(1, "dataset", self.dataset)
        con.register("ex", ex)
        con.execute("CREATE OR REPLACE TABLE exceptions AS SELECT * FROM ex")
        con.unregister("ex")
        stats = con.execute("SELECT pass, rule, status, count(*) n FROM match_header GROUP BY ALL ORDER BY 1, 2, 3").df()
        totals = con.execute("""
            SELECT (SELECT count(*) FROM bank_txn) AS bank_lines,
                   (SELECT count(*) FROM subledger_txn WHERE is_cash) AS sub_cash_lines,
                   (SELECT count(DISTINCT l.record_id) FROM match_line l JOIN match_header h USING (match_id)
                     WHERE l.side = 'bank' AND h.status = 'cleared') AS bank_cleared""").df().iloc[0].to_dict()
        con.close()
        return dict(dataset=self.dataset, **{k: int(v) for k, v in totals.items()},
                    exceptions=int(len(ex)), by_type=ex.exc_type.value_counts().to_dict() if len(ex) else {},
                    passes=stats.to_dict(orient="records"), period_variances=unexplained)


def run_matching(dataset: str, difficulty: str = "standard", db_path=None) -> dict:
    return Matcher(dataset, difficulty, db_path).run()
