"""A tiny hand built warehouse with one example of each matching situation."""
from __future__ import annotations

import datetime as dt
import json

import duckdb
import pandas as pd
import pytest

from close_copilot.matching import run_matching

D = dt.date
ENTITIES = [("t00001", "Maria Garcia"), ("t00002", "John Smith"), ("t00003", "Ana Lopez"), ("t00004", "Wei Chen"),
            ("t00005", "Ann Lee"), ("t00006", "Bob Ray"), ("t00007", "Cat Doe")]
BANK = [
    # txn_id, date, amount, description, reference, counterparty
    ("RB-000001", D(2025, 3, 1), 1500.0, "ACH CREDIT RENT", "ACH111111111", "MARIA GARCIA"),     # pass 1 exact
    ("RB-000002", D(2025, 3, 4), 1200.0, "ACH CREDIT RENT", "ACH2222222", "SMITH JOHN"),         # pass 2 truncated ref
    ("RB-000003", D(2025, 3, 5), 3000.0, "ACH CREDIT HOUSING", "HAP123456", "COUNTY HOUSING AUTHORITY"),  # pass 3 subset
    ("RB-000004", D(2025, 3, 10), 860.0, "REMOTE DEPOSIT CHK 2144", "CHK2144", ""),              # pass 4 variance
    ("RB-000005", D(2025, 3, 8), -1500.0, "RETURNED ITEM NSF", "ACH111111111", "MARIA GARCIA"),  # NSF, no reversal
    ("RB-000006", D(2025, 3, 2), 1500.0, "ACH CREDIT RENT", "ACH111111111", "MARIA GARCIA"),     # bank duplicate
    ("RB-000007", D(2025, 3, 6), 1300.0, "ACH CREDIT RENT", "ACH777777777", "WEI CHEN"),         # wrong tenant
    ("RB-000008", D(2025, 3, 7), 450.0, "MISC CREDIT", "XYZ", ""),                               # unmatched bank
]
SUB = [
    # entry_id, entity, doc_type, doc_code, date, amount, reference, is_cash, post_to_gl
    ("RL-000001", "t00001", "payment", "PMT", D(2025, 3, 1), 1500.0, "ACH111111111", True, True),
    ("RL-000002", "t00002", "payment", "PMT", D(2025, 3, 2), 1200.0, "ACH222222222", True, True),
    ("RL-000003", "t00005", "payment", "PMT", D(2025, 3, 3), 1000.0, "VCH1", True, True),
    ("RL-000004", "t00006", "payment", "PMT", D(2025, 3, 3), 1200.0, "VCH2", True, True),
    ("RL-000005", "t00007", "payment", "PMT", D(2025, 3, 3), 800.0, "VCH3", True, True),
    ("RL-000006", "t00003", "payment", "PMT", D(2025, 3, 9), 1470.0, "CHK2144", True, True),
    ("RL-000007", "t00002", "payment", "PMT", D(2025, 3, 6), 1300.0, "ACH777777777", True, True),
    ("RL-000008", "t00004", "payment", "PMT", D(2025, 3, 8), 999.0, "ACH999", True, True),
    ("RL-000009", "t00001", "charge", "RENT", D(2025, 3, 1), 1500.0, "RENT-202503", False, True),
    ("RL-000010", "t00003", "fee", "LATEFEE", D(2025, 3, 6), 75.0, "LF-202503", False, True),
    ("RL-000011", "t00003", "fee", "LATEFEE", D(2025, 3, 6), 75.0, "LF-202503", False, True),
    ("RL-000012", "t00002", "credit", "CONC", D(2025, 3, 3), -200.0, "CONC-202503", False, False),
]
RULES = {"PMT": ("1000", "1200"), "RENT": ("1200", "4000"), "LATEFEE": ("1200", "4100"), "CONC": ("4200", "1200")}
CHART = [("1000", "Operating Cash", "cash"), ("1200", "Tenant Receivables", "AR"), ("4000", "Rental Income", "revenue"),
         ("4100", "Late Fee Income", "revenue"), ("4200", "Rent Concessions", "revenue"),
         ("4300", "NSF Fee Income", "revenue"), ("2900", "Suspense", "suspense")]


def build_fixture(path) -> str:
    bank = pd.DataFrame(BANK, columns=["txn_id", "post_date", "amount", "description", "reference", "counterparty"])
    sub = pd.DataFrame([s[:8] for s in SUB], columns=["entry_id", "entity_id", "doc_type", "doc_code", "doc_date",
                                                      "amount", "reference", "is_cash"])
    sub.insert(7, "period", "2025-03")
    sub.insert(8, "memo", "")
    sub["control_effect"] = [(-a if c else a) for a, c in zip(sub.amount, sub.is_cash)]
    gl, n = [], 0
    for s in SUB:
        if not s[8]:
            continue
        n += 1
        dr, cr = RULES[s[3]]
        amt = abs(s[5])
        je = f"RJ-{n:06d}"
        gl.append((je, 1, dr, amt, 0.0, "2025-03", s[4], "AR", s[0], s[3]))
        gl.append((je, 2, cr, 0.0, amt, "2025-03", s[4], "AR", s[0], s[3]))
    gl = pd.DataFrame(gl, columns=["je_id", "line_no", "account", "debit", "credit", "period", "je_date", "source",
                                   "source_id", "memo"])
    chart = pd.DataFrame(CHART, columns=["account", "name", "type"])
    ent = pd.DataFrame([(e, n, json.dumps({"MonthlyRent": "1500"})) for e, n in ENTITIES],
                       columns=["entity_id", "name", "attributes"])
    con = duckdb.connect(str(path))
    for name, df in dict(bank_txn=bank, subledger_txn=sub, gl_entry=gl, chart_of_accounts=chart, entity=ent).items():
        con.register("df", df)
        con.execute(f"CREATE TABLE {name} AS SELECT * FROM df")
        con.unregister("df")
    meta = dict(dataset="rent", display_name="Fixture rent", ledger_kind="receivable", entity_label="tenant",
                control_account="1200", cash_accounts=["1000"], materiality=2500, patterns={})
    con.execute("CREATE TABLE dataset_meta (key VARCHAR, value VARCHAR)")
    con.executemany("INSERT INTO dataset_meta VALUES (?, ?)", [(k, json.dumps(v)) for k, v in meta.items()])
    con.close()
    return str(path)


@pytest.fixture(scope="session")
def fixture_db(tmp_path_factory):
    path = tmp_path_factory.mktemp("wh") / "fixture.duckdb"
    build_fixture(path)
    summary = run_matching("rent", db_path=path)
    return dict(path=str(path), summary=summary)


@pytest.fixture
def con(fixture_db):
    c = duckdb.connect(fixture_db["path"], read_only=True)
    yield c
    c.close()
