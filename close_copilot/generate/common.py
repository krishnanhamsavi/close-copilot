"""Shared machinery for the synthetic dataset generators.

Every generator builds the "true" books first (bank lines, sub-ledger documents, GL entries
posted from the sub-ledger), then plants issues at known rates and logs each one to the
ground truth with its correct resolution. Records are held in canonical field names and
signs; each dataset's `export` step writes them in that dataset's native layout.
"""
from __future__ import annotations

import calendar
import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd
from faker import Faker

from close_copilot.config import dataset_config, ground_truth_dir, raw_dir, settings


def month_starts(start: dt.date, months: int) -> list[dt.date]:
    out, y, m = [], start.year, start.month
    for _ in range(months):
        out.append(dt.date(y, m, 1))
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def days_in_month(d: dt.date) -> int:
    return calendar.monthrange(d.year, d.month)[1]


def period_of(d: dt.date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def r2(x: float) -> float:
    return float(round(x + 0.0, 2))


@dataclass
class Book:
    dataset: str
    prefix: str
    seed: int
    difficulty: str = "standard"
    bank: list[dict] = field(default_factory=list)
    ledger: list[dict] = field(default_factory=list)
    gl: list[dict] = field(default_factory=list)
    links: list[dict] = field(default_factory=list)
    issues: list[dict] = field(default_factory=list)
    entities: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.rng = np.random.default_rng(self.seed)
        self.fake = Faker("en_US")
        self.fake.seed_instance(self.seed)
        self.noise = settings()["generate"]["difficulty"][self.difficulty]
        self.cfg = dataset_config(self.dataset)
        self.materiality = float(self.cfg["materiality"])
        self._n = {"B": 0, "L": 0, "J": 0, "I": 0}
        self.posting_rules: dict[str, list[tuple[str, str]]] = {}
        self._ledger_by_id: dict[str, dict] = {}

    # ---------- ids ----------
    def nid(self, kind: str) -> str:
        self._n[kind] += 1
        width = 4 if kind == "I" else 6
        return f"{self.prefix}{kind}-{self._n[kind]:0{width}d}"

    # ---------- noise ----------
    def lag(self) -> int:
        if self.rng.random() < self.noise["late_lag_rate"]:
            return int(self.rng.integers(4, 8))
        max_lag = self.noise["max_lag_days"]
        weights = np.array([0.5, 0.3, 0.15, 0.05][: max_lag + 1])
        return int(self.rng.choice(len(weights), p=weights / weights.sum()))

    def bank_ref(self, ref: str) -> str:
        """Banks often truncate or mangle the remitter's reference."""
        u = self.rng.random()
        if u < self.noise["garble_ref_rate"] and len(ref) > 5:
            chars = list(ref)
            i = int(self.rng.integers(len(chars) - 3, len(chars)))
            chars[i] = str(self.rng.integers(0, 10))
            return "".join(chars[:-1])
        if u < self.noise["garble_ref_rate"] + self.noise["truncate_ref_rate"] and len(ref) > 8:
            return ref[: max(7, len(ref) - int(self.rng.integers(2, 5)))]
        return ref

    # ---------- record builders ----------
    def add_bank(self, date: dt.date, amount: float, description: str, reference: str,
                 counterparty: str, entry_ids: list[str] | None = None) -> str:
        txn_id = self.nid("B")
        self.bank.append(dict(txn_id=txn_id, post_date=date, amount=r2(amount), description=description,
                              reference=reference, counterparty=counterparty))
        if entry_ids:
            self.link(txn_id, entry_ids)
        return txn_id

    def add_ledger(self, entity_id: str, code: str, date: dt.date, amount: float, reference: str,
                   memo: str = "", post: bool = True, post_amount: float | None = None,
                   period: str | None = None) -> str:
        """amount is canonical: cash docs signed as cash, other docs signed as balance effect."""
        entry_id = self.nid("L")
        row = dict(entry_id=entry_id, entity_id=entity_id, doc_code=code, doc_date=date,
                   amount=r2(amount), reference=reference, period=period or period_of(date), memo=memo)
        self.ledger.append(row)
        self._ledger_by_id[entry_id] = row
        if post:
            self.post_gl(row, post_amount)
        return entry_id

    def post_gl(self, row: dict, amount: float | None = None) -> str:
        je_id = self.nid("J")
        amt = abs(r2(amount if amount is not None else row["amount"]))
        # Posting rules are written for the document's normal direction; amounts post as absolute values.
        rules = self.posting_rules[row["doc_code"]]
        line = 0
        for dr, cr in rules:
            line += 1
            self.gl.append(dict(je_id=je_id, line_no=line, account=dr, debit=amt, credit=0.0,
                                period=row["period"], je_date=row["doc_date"], source="SUBLEDGER",
                                source_id=row["entry_id"], memo=f"{row['doc_code']} {row['reference']}".strip()))
            line += 1
            self.gl.append(dict(je_id=je_id, line_no=line, account=cr, debit=0.0, credit=amt,
                                period=row["period"], je_date=row["doc_date"], source="SUBLEDGER",
                                source_id=row["entry_id"], memo=f"{row['doc_code']} {row['reference']}".strip()))
        return je_id

    def link(self, txn_id: str, entry_ids: list[str]) -> None:
        for e in entry_ids:
            self.links.append(dict(txn_id=txn_id, entry_id=e))

    def ledger_row(self, entry_id: str) -> dict:
        return self._ledger_by_id[entry_id]

    def je_ids_for(self, entry_ids: list[str]) -> list[str]:
        s = set(entry_ids)
        return sorted({g["je_id"] for g in self.gl if g["source_id"] in s})

    # ---------- ground truth ----------
    def plant(self, category: str, *, bank_ids=(), entry_ids=(), entity_id: str = "", amount: float = 0.0,
              action: str = "journal_entry", lines: list[tuple[str, float, float]] | None = None,
              expected_outcome: str = "exception", description: str = "") -> str:
        issue_id = self.nid("I")
        lines = lines or []
        size = r2(sum(d for _, d, _ in lines)) if lines else abs(r2(amount))
        above = bool(lines) and size > self.materiality and expected_outcome == "exception"
        self.issues.append(dict(
            issue_id=issue_id, dataset=self.dataset, category=category, expected_outcome=expected_outcome,
            bank_ids=list(bank_ids), entry_ids=list(entry_ids), entity_id=entity_id, amount=abs(r2(amount)),
            base_action=action, correct_action="escalate" if above else action,
            correct_lines=[dict(account=a, debit=r2(d), credit=r2(c)) for a, d, c in lines],
            needs_human=bool(above), description=description,
        ))
        return issue_id

    # ---------- output ----------
    def frames(self) -> dict[str, pd.DataFrame]:
        return dict(bank=pd.DataFrame(self.bank), ledger=pd.DataFrame(self.ledger), gl=pd.DataFrame(self.gl),
                    entities=pd.DataFrame(self.entities))

    def write_ground_truth(self) -> Path:
        out = ground_truth_dir(self.dataset, self.difficulty)
        out.mkdir(parents=True, exist_ok=True)
        # je ids are only known after posting, so attach them at the end
        for iss in self.issues:
            iss["je_ids"] = self.je_ids_for(iss["entry_ids"])
        with open(out / "issues.jsonl", "w", encoding="utf-8") as f:
            for iss in self.issues:
                f.write(json.dumps(iss, default=str) + "\n")
        pd.DataFrame(self.links, columns=["txn_id", "entry_id"]).to_csv(out / "links.csv", index=False)
        return out


def write_raw(b: "Book", files: dict[str, pd.DataFrame]) -> Path:
    out = raw_dir(b.dataset, b.difficulty)
    out.mkdir(parents=True, exist_ok=True)
    for name, df in files.items():
        df.to_csv(out / name, index=False)
    return out


def fmt_dates(s: pd.Series, fmt: str) -> pd.Series:
    return pd.to_datetime(s).dt.strftime(fmt)


def fmt_period(s: pd.Series, fmt: str) -> pd.Series:
    return pd.to_datetime(s + "-01").dt.strftime(fmt)


def unique_names(fake: Faker, n: int, kind: str = "person") -> list[str]:
    seen, out = set(), []
    while len(out) < n:
        name = fake.name() if kind == "person" else fake.company()
        name = name.replace(",", "")
        key = name.upper()
        if key in seen:
            continue
        # avoid prefixes like Dr. or suffixes like MD that make bank names messy
        if kind == "person" and any(t in name for t in (".", " MD", " DDS", " PhD", " DVM", " II", " III", " IV", " Jr", " Sr")):
            continue
        seen.add(key)
        out.append(name)
    return out


def bank_name(name: str, rng: np.random.Generator) -> str:
    """How a bank statement shows a payer: upper case, sometimes last name first, sometimes cut."""
    parts = name.upper().split()
    u = rng.random()
    if u < 0.25 and len(parts) >= 2:
        return " ".join([parts[-1]] + parts[:-1])
    if u < 0.40 and len(parts) >= 2:
        return f"{parts[0][0]} {' '.join(parts[1:])}"
    s = " ".join(parts)
    return s[:22]
