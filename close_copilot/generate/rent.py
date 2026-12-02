"""Rent payments for a 300 unit residential portfolio, 12 months.

Clean behaviour: rent charged on the 1st (prorated on move in), most tenants pay by the 5th,
late payers get a $75 late fee, some payments bounce and are properly reversed with a $35 NSF
fee, and a few move ins receive a concession.

Planted issues (logged to ground truth with their correct fix): partial payment keyed at the
full amount, NSF return never recorded, concession missing from the GL, move in proration
miscalculated, duplicate bank deposit, late fee charged twice, payment applied to the wrong
tenant, and housing authority lump deposits covering several tenants (these should auto match).
"""
from __future__ import annotations

import datetime as dt

import pandas as pd

from close_copilot.generate.common import (
    Book, bank_name, days_in_month, fmt_dates, fmt_period, month_starts, r2, unique_names, write_raw,
)

LATE_FEE = 75.0
NSF_FEE = 35.0
PROPERTIES = [("P01", "Maple Court", 1650), ("P02", "Harbor View", 2350), ("P03", "Cedar Point", 1450),
              ("P04", "Willow Park", 1900), ("P05", "Summit Ridge", 2800)]
UNITS_PER_PROPERTY = 60

CHART = [("1000", "Operating Cash", "Cash"), ("1200", "Tenant Receivables", "Receivable"),
         ("2900", "Unapplied Cash Clearing", "Clearing"), ("4000", "Rental Income", "Income"),
         ("4100", "Late Fee Income", "Income"), ("4200", "Rent Concessions", "Contra Income"),
         ("4300", "NSF Fee Income", "Income"), ("6100", "Bank Charges", "Expense")]

RULES = {"RENT": [("1200", "4000")], "LATEFEE": [("1200", "4100")], "NSFFEE": [("1200", "4300")],
         "CONC": [("4200", "1200")], "PMT": [("1000", "1200")], "NSF": [("1200", "1000")]}

# planted issue rates per tenant month (about 3,600 tenant months)
RATES = dict(partial=0.008, nsf_missing=0.005, dup_deposit=0.004, wrong_unit=0.005)
COUNTS = dict(concession_gap=20, late_fee_twice=15, lump_groups=15)
PRORATION_ERROR_SHARE = 0.35
CLEAN_NSF_RATE = 0.006


def build(seed: int, difficulty: str = "standard") -> Book:
    b = Book("rent", "R", seed, difficulty)
    b.posting_rules = RULES
    rng = b.rng
    start = dt.date(2025, 1, 1)
    months = month_starts(start, 12)

    # ---------- units and tenants ----------
    n_units = len(PROPERTIES) * UNITS_PER_PROPERTY
    names = unique_names(b.fake, n_units * 2)
    name_iter = iter(names)
    tenants: dict[str, dict] = {}
    units = []
    tcount = 0

    def new_tenant(prop, unit, rent, move_in: dt.date) -> str:
        nonlocal tcount
        tcount += 1
        code = f"t{tcount:05d}"
        tenants[code] = dict(TenantCode=code, TenantName=next(name_iter), Property=prop, Unit=unit,
                             MonthlyRent=rent, MoveInDate=move_in, Status="Current",
                             method="ACH" if rng.random() < 0.6 else "CHK",
                             late_p=float(rng.choice([0.02, 0.08, 0.25], p=[0.7, 0.22, 0.08])),
                             chk=int(rng.integers(1000, 4000)))
        return code

    for prop, _pname, base in PROPERTIES:
        for i in range(UNITS_PER_PROPERTY):
            unit = f"{100 * (1 + i // 12) + 1 + i % 12}"
            rent = float(round(base * rng.uniform(0.85, 1.2) / 5) * 5)
            move_in = start - dt.timedelta(days=int(rng.integers(40, 900)))
            units.append(dict(prop=prop, unit=unit, rent=rent, tenant=new_tenant(prop, unit, rent, move_in)))

    # ---------- turnover schedule: unit -> {month_index: (new tenant, move in date)} ----------
    timeline: list[list[tuple[str, dt.date | None]]] = []  # per unit, per month: (tenant, move_in if prorated)
    for u in units:
        row, current = [], u["tenant"]
        pending = None
        for mi, m in enumerate(months):
            if pending and pending[0] == mi:
                current = pending[1]
                row.append((current, pending[2]))
                pending = None
                continue
            row.append((current, None))
            if mi < 11 and pending is None and rng.random() < 0.02:
                # tenant leaves at month end; new tenant moves in mid next month
                tenants[current]["Status"] = "Former"
                rent = float(round(u["rent"] * rng.uniform(1.0, 1.06) / 5) * 5)
                u["rent"] = rent
                d = int(rng.integers(5, 26))
                mv = dt.date(months[mi + 1].year, months[mi + 1].month, d)
                pending = (mi + 1, new_tenant(u["prop"], u["unit"], rent, mv), mv)
        timeline.append(row)

    # ---------- plan which tenant months carry which planted issue ----------
    slots = [(ui, mi) for ui in range(len(units)) for mi in range(12) if timeline[ui][mi][1] is None]
    order = rng.permutation(len(slots))
    planted: dict[tuple[int, int], str] = {}
    cursor = 0
    for kind, rate in RATES.items():
        n = int(round(rate * len(slots)))
        for _ in range(n):
            planted[slots[order[cursor]]] = kind
            cursor += 1
    lump_slots = [slots[order[cursor + i]] for i in range(COUNTS["lump_groups"] * 4)]
    cursor += COUNTS["lump_groups"] * 4
    for s in lump_slots:
        planted[s] = "lump"
    concession_gap_left = COUNTS["concession_gap"]
    late_fee_twice_left = COUNTS["late_fee_twice"]
    lump_pending: dict[int, list[dict]] = {}  # month -> payments waiting for the lump deposit

    def tname(code):
        return tenants[code]["TenantName"]

    def pay_ref(code):
        t = tenants[code]
        if t["method"] == "ACH":
            return "ACH" + "".join(str(x) for x in rng.integers(0, 10, 9))
        t["chk"] += 1
        return f"CHK{t['chk']}"

    def deposit(code, date, amount, ref, entry_ids, dup=False):
        t = tenants[code]
        if t["method"] == "ACH":
            desc, cp = f"ACH CREDIT RENT {tname(code).upper()[:18]}", bank_name(tname(code), rng)
        else:
            desc, cp = f"REMOTE DEPOSIT CHK {ref[3:]}", ""
        post = date + dt.timedelta(days=b.lag())
        bid = b.add_bank(post, amount, desc, b.bank_ref(ref), cp, None if dup else entry_ids)
        return bid, post, desc, cp

    # ---------- monthly activity ----------
    for ui, u in enumerate(units):
        for mi, m in enumerate(months):
            code, move_in = timeline[ui][mi]
            t = tenants[code]
            rent = t["MonthlyRent"]
            kind = planted.get((ui, mi))
            dim = days_in_month(m)
            lf_ref = f"LF-{m.year}{m.month:02d}"

            if move_in is not None:
                # prorated first month
                days = dim - move_in.day + 1
                correct = r2(rent * days / dim)
                billed = correct
                prorate_error = rng.random() < PRORATION_ERROR_SHARE
                if prorate_error:
                    billed = rent if rng.random() < 0.5 else r2(rent * (days + 1) / dim)
                chg = b.add_ledger(code, "RENT", move_in, billed, f"RENT-{m.year}{m.month:02d}",
                                   memo=f"Prorated move in rent, {days} of {dim} days")
                if rng.random() < 0.08:
                    b.add_ledger(code, "CONC", move_in, -200.0, f"CONC-{m.year}{m.month:02d}",
                                 memo="Move in special")
                ref = pay_ref(code)
                pid = b.add_ledger(code, "PMT", move_in, billed, ref, memo="Move in payment")
                bid, *_ = deposit(code, move_in, correct, ref, [pid])
                if prorate_error:
                    diff = r2(billed - correct)
                    b.plant("proration_error", bank_ids=[bid], entry_ids=[chg, pid], entity_id=code, amount=diff,
                            lines=[("4000", diff, 0), ("1000", 0, diff)],
                            description=f"Move in on {move_in}, billed {billed} instead of {correct}; tenant paid the lease amount.")
                continue

            b.add_ledger(code, "RENT", m, rent, f"RENT-{m.year}{m.month:02d}", memo="Monthly rent")

            # occasional retention concession
            if rng.random() < 0.006 or (concession_gap_left > 0 and rng.random() < 0.006):
                amt = -float(rng.choice([100, 150, 250, 300]))
                gap = concession_gap_left > 0 and rng.random() < 0.7
                cid = b.add_ledger(code, "CONC", m + dt.timedelta(days=2), amt, f"CONC-{m.year}{m.month:02d}",
                                   memo="Renewal concession", post=not gap)
                if gap:
                    concession_gap_left -= 1
                    b.plant("credit_not_posted_to_gl", entry_ids=[cid], entity_id=code, amount=-amt,
                            lines=[("4200", -amt, 0), ("1200", 0, -amt)],
                            description="Concession recorded on the tenant ledger but never posted to the GL.")

            late = rng.random() < t["late_p"] and kind not in ("lump",)
            amount_due = rent
            if late:
                pay_date = m + dt.timedelta(days=int(rng.integers(6, 15)))
                b.add_ledger(code, "LATEFEE", m + dt.timedelta(days=5), LATE_FEE, lf_ref, memo="Late fee")
                if late_fee_twice_left > 0 and rng.random() < 0.12 and kind is None:
                    late_fee_twice_left -= 1
                    dup = b.add_ledger(code, "LATEFEE", m + dt.timedelta(days=5), LATE_FEE, lf_ref, memo="Late fee")
                    first = b.ledger[-2]["entry_id"]
                    b.plant("duplicate_document", entry_ids=[first, dup], entity_id=code, amount=LATE_FEE,
                            action="journal_entry", lines=[("4100", LATE_FEE, 0), ("1200", 0, LATE_FEE)],
                            description="Late fee charged twice for the same month.")
                amount_due = rent + LATE_FEE
            else:
                pay_date = m + dt.timedelta(days=int(rng.integers(0, 5)))

            ref = pay_ref(code)

            if kind == "lump":
                pay_date = m  # the housing authority pays all its tenants on the 1st
                pid = b.add_ledger(code, "PMT", pay_date, amount_due, f"VCH{rng.integers(100000, 999999)}",
                                   memo="Housing assistance payment")
                lump_pending.setdefault(mi, []).append(dict(pid=pid, date=pay_date, amount=amount_due, code=code))
                continue

            if kind == "partial":
                received = float(round(amount_due * rng.uniform(0.4, 0.9) / 10) * 10)
                pid = b.add_ledger(code, "PMT", pay_date, amount_due, ref, memo="Receipt")
                bid, *_ = deposit(code, pay_date, received, ref, [pid])
                diff = r2(amount_due - received)
                b.plant("partial_payment", bank_ids=[bid], entry_ids=[pid], entity_id=code, amount=diff,
                        lines=[("1200", diff, 0), ("1000", 0, diff)],
                        description=f"Tenant paid {received} but the receipt was keyed at {amount_due}.")
                continue

            if kind == "wrong_unit":
                t["method"] = "ACH"
                ref = pay_ref(code)
                neighbours = [timeline[uj][mi][0] for uj, x in enumerate(units)
                              if x["prop"] == u["prop"] and uj != ui]
                wrong = neighbours[int(rng.integers(0, len(neighbours)))]
                pid = b.add_ledger(wrong, "PMT", pay_date, amount_due, ref, memo="Receipt")
                bid, *_ = deposit(code, pay_date, amount_due, ref, [pid])
                b.plant("misapplied_payment", bank_ids=[bid], entry_ids=[pid], entity_id=code, amount=amount_due,
                        action="subledger_adjustment",
                        description=f"Payment from {code} ({tname(code)}) applied to {wrong} ({tname(wrong)}).")
                continue

            pid = b.add_ledger(code, "PMT", pay_date, amount_due, ref, memo="Receipt")
            bid, post, desc, cp = deposit(code, pay_date, amount_due, ref, [pid])

            if kind == "dup_deposit":
                dup_date = post + dt.timedelta(days=int(rng.integers(0, 3)))
                dup_id = b.add_bank(dup_date, amount_due, desc, b.bank[-1]["reference"], cp)
                b.plant("duplicate_bank_deposit", bank_ids=[dup_id, bid], entry_ids=[pid], entity_id=code,
                        amount=amount_due, action="note_only",
                        description="The same deposit was credited twice by the bank.")
                continue

            bounced = kind == "nsf_missing" or rng.random() < CLEAN_NSF_RATE
            if bounced:
                ret_date = post + dt.timedelta(days=int(rng.integers(2, 6)))
                rid = b.add_bank(ret_date, -amount_due, "RETURNED ITEM NSF", b.bank[-1]["reference"], cp)
                if kind == "nsf_missing":
                    b.plant("nsf_return", bank_ids=[rid, bid], entry_ids=[pid], entity_id=code, amount=amount_due,
                            lines=[("1200", amount_due + NSF_FEE, 0), ("1000", 0, amount_due), ("4300", 0, NSF_FEE)],
                            description="Returned item hit the bank but was never reversed on the tenant ledger.")
                else:
                    nid = b.add_ledger(code, "NSF", ret_date + dt.timedelta(days=int(rng.integers(0, 3))),
                                       -amount_due, f"NSF-{len(b.bank):05d}", memo=f"Returned payment {ref}")
                    b.link(rid, [nid])
                    b.add_ledger(code, "NSFFEE", ret_date, NSF_FEE, f"NSFFEE-{m.year}{m.month:02d}", memo="NSF fee")
                # tenant pays again
                re_amt = amount_due + (0.0 if kind == "nsf_missing" else NSF_FEE)
                re_date = ret_date + dt.timedelta(days=int(rng.integers(3, 10)))
                rref = pay_ref(code)
                rpid = b.add_ledger(code, "PMT", re_date, re_amt, rref, memo="Replacement payment")
                deposit(code, re_date, re_amt, rref, [rpid])

    # ---------- lump deposits from the housing authority ----------
    for mi, pays in lump_pending.items():
        rng.shuffle(pays)
        i = 0
        while i < len(pays):
            size = int(rng.integers(2, 5))
            grp = pays[i:i + size]
            i += size
            if len(grp) < 2:
                # single leftover: deposit individually
                p = grp[0]
                ref = b.ledger_row(p["pid"])["reference"]
                b.add_bank(p["date"] + dt.timedelta(days=b.lag()), p["amount"], "ACH CREDIT HOUSING ASSIST",
                           ref, "COUNTY HOUSING AUTHORITY", [p["pid"]])
                continue
            day = max(p["date"] for p in grp)
            total = r2(sum(p["amount"] for p in grp))
            bid = b.add_bank(day + dt.timedelta(days=b.lag()), total, "ACH CREDIT HOUSING ASSIST",
                             f"HAP{rng.integers(100000, 999999)}", "COUNTY HOUSING AUTHORITY",
                             [p["pid"] for p in grp])
            b.plant("lump_deposit", bank_ids=[bid], entry_ids=[p["pid"] for p in grp], amount=total,
                    action="note_only", expected_outcome="auto_match",
                    description=f"One housing authority deposit covering {len(grp)} tenants.")

    b.entities = [dict(TenantCode=k, TenantName=v["TenantName"], Property=v["Property"], Unit=v["Unit"],
                       MonthlyRent=v["MonthlyRent"], MoveInDate=v["MoveInDate"], Status=v["Status"])
                  for k, v in tenants.items()]
    b.unit_lookup = {v["TenantCode"]: (v["Property"], v["Unit"]) for v in b.entities}
    return b


def export(b: Book) -> None:
    cfg = b.cfg
    f = b.frames()
    bank = f["bank"].sort_values(["post_date", "txn_id"])
    bank_out = pd.DataFrame({
        "BankTxnId": bank.txn_id, "PostedDate": fmt_dates(bank.post_date, "%m/%d/%Y"),
        "Amount": bank.amount.map(lambda x: f"{x:.2f}"), "Description": bank.description,
        "BankReference": bank.reference, "Payer": bank.counterparty})

    led = f["ledger"]
    sign = led.doc_code.map({k: v["sign"] for k, v in cfg["subledger"]["doc_codes"].items()})
    # Proration charges come out of the property system unrounded; the loader rounds to the cent.
    amt = led.amount * sign
    is_pro = led.memo.str.startswith("Prorated")
    amt_str = amt.map(lambda x: f"{x:.2f}")
    amt_str[is_pro] = amt[is_pro].map(lambda x: f"{x + 0.0004:.4f}")
    led_out = pd.DataFrame({
        "TranId": led.entry_id, "Property": led.entity_id.map(lambda c: b.unit_lookup[c][0]),
        "Unit": led.entity_id.map(lambda c: b.unit_lookup[c][1]), "TenantCode": led.entity_id,
        "TranDate": fmt_dates(led.doc_date, "%m/%d/%Y"), "ChargeCode": led.doc_code, "Amount": amt_str,
        "Reference": led.reference, "PostMonth": fmt_period(led.period, "%m/%Y"), "Notes": led.memo})

    gl = f["gl"]
    gl_out = pd.DataFrame({
        "JournalNo": gl.je_id, "LineNo": gl.line_no, "GLAccount": gl.account,
        "Debit": gl.debit.map(lambda x: f"{x:.2f}"), "Credit": gl.credit.map(lambda x: f"{x:.2f}"),
        "PostMonth": fmt_period(gl.period, "%m/%Y"), "JournalDate": fmt_dates(gl.je_date, "%m/%d/%Y"),
        "SourceModule": "AR", "SourceTranId": gl.source_id, "LineMemo": gl.memo})

    chart = pd.DataFrame(CHART, columns=["GLAccount", "AccountName", "AccountType"])
    ten = f["entities"].copy()
    ten["MoveInDate"] = fmt_dates(ten.MoveInDate, "%m/%d/%Y")
    write_raw(b, {"bank.csv": bank_out, "tenant_ledger.csv": led_out, "gl_detail.csv": gl_out,
                       "chart.csv": chart, "tenants.csv": ten})
    b.write_ground_truth()
