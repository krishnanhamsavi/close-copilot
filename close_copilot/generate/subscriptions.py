"""Subscription billing for a B2B software company, about 2,000 customers over 12 months.

Clean behaviour: monthly invoices on each customer's billing day. ACH customers pay each
invoice directly (one bank line per invoice). Card customers are charged on the invoice date
and settle two days later in a daily processor payout, net of a 2.9% + $0.30 fee that the
processor export records as one fee row per payout. Some customers upgrade mid cycle and get
a prorated invoice, some foreign currency customers pay in USD at the invoice rate, and a few
payments are refunded or charged back.

Planted issues: payout fees missing from the export, refunds recorded a period late,
chargebacks missing from the export, duplicate invoices, upgrade proration billed without
proration, and FX differences on foreign currency receipts.
"""
from __future__ import annotations

import datetime as dt
from collections import defaultdict

import pandas as pd

from close_copilot.generate.common import (
    Book, bank_name, fmt_dates, month_starts, period_of, r2, unique_names, write_raw,
)

PLANS = [("Basic", 49.0, 0.45), ("Pro", 149.0, 0.35), ("Business", 499.0, 0.15), ("Enterprise", 1499.0, 0.05)]
PLAN_PRICE = {p: price for p, price, _ in PLANS}
UPGRADE = {"Basic": "Pro", "Pro": "Business", "Business": "Enterprise"}
FEE_PCT, FEE_FIXED, CHARGEBACK_FEE = 0.029, 0.30, 15.0

CHART = [("1000", "Operating Cash", "cash"), ("1200", "Accounts Receivable", "receivable"),
         ("2900", "Suspense", "suspense"), ("4000", "Subscription Revenue", "revenue"),
         ("4050", "Refunds and Credits", "contra_revenue"), ("6200", "Payment Processing Fees", "expense"),
         ("6300", "FX Gain or Loss", "expense")]

RULES = {"invoice": [("1200", "4000")], "credit_note": [("4050", "1200")], "payment": [("1000", "1200")],
         "refund": [("4050", "1000")], "chargeback": [("1200", "1000")],
         "processing_fee": [("6200", "1000")], "chargeback_fee": [("6200", "1000")]}

COUNTS = dict(fx=80, proration=60, refund_timing=50, chargeback=40, dup_invoice=70, fee_missing=25)


def build(seed: int, difficulty: str = "standard") -> Book:
    b = Book("subscriptions", "S", seed, difficulty)
    b.posting_rules = RULES
    rng = b.rng
    start = dt.date(2025, 1, 1)
    months = month_starts(start, 12)

    names = unique_names(b.fake, 2000, kind="company")
    customers: dict[str, dict] = {}
    for i, name in enumerate(names):
        cid = f"C-{i + 1:05d}"
        if i < 1550:
            signup = start - dt.timedelta(days=int(rng.integers(30, 700)))
        else:
            signup = start + dt.timedelta(days=int(rng.integers(0, 330)))
        plan = str(rng.choice([p for p, _, _ in PLANS], p=[w for _, _, w in PLANS]))
        cur = str(rng.choice(["USD", "EUR", "GBP"], p=[0.9, 0.06, 0.04]))
        method = "ACH" if cur != "USD" or rng.random() < 0.5 else "CARD"
        customers[cid] = dict(customer_id=cid, company=name, plan=plan, currency=cur,
                              monthly_price_usd=PLAN_PRICE[plan], signup_date=signup, payment_method=method,
                              bill_day=min(signup.day, 28), churn_month=None)
        if rng.random() < 0.15:
            customers[cid]["churn_month"] = int(rng.integers(1, 12))

    # simple FX paths
    fx = {"USD": [1.0] * 400, "EUR": [], "GBP": []}
    e, g = 1.08, 1.27
    for _ in range(400):
        e *= 1 + rng.normal(0, 0.003)
        g *= 1 + rng.normal(0, 0.003)
        fx["EUR"].append(e)
        fx["GBP"].append(g)

    def rate(cur, d):
        return fx[cur][(d - start).days + 30]

    inv_seq = [1000000]

    def inv_no():
        inv_seq[0] += int(rng.integers(1, 4))
        return f"INV-{inv_seq[0]}"

    # payout id -> list of (entry id, gross); plus deductions
    payouts: dict[dt.date, dict] = defaultdict(lambda: dict(rows=[], deductions=[], planted=None))
    ach_payments = []   # (customer, invoice entry, invoice ref, amount, pay date)
    left = dict(COUNTS)

    def cname(cid):
        return customers[cid]["company"]

    for mi, m in enumerate(months):
        for cid, c in customers.items():
            if c["signup_date"] > dt.date(m.year, m.month, 28):
                continue
            if c["churn_month"] is not None and mi >= c["churn_month"]:
                continue
            day = dt.date(m.year, m.month, c["bill_day"])
            if day < c["signup_date"]:
                continue
            price_local = c["monthly_price_usd"] if c["currency"] == "USD" else round(c["monthly_price_usd"] / 1.1)
            amount = c["monthly_price_usd"] if c["currency"] == "USD" else r2(price_local * rate(c["currency"], day))
            ref = inv_no()
            memo = f"{c['plan']} plan {period_of(day)}" + ("" if c["currency"] == "USD" else f", {price_local} {c['currency']}")
            iid = b.add_ledger(cid, "invoice", day, amount, ref, memo=memo)

            if left["dup_invoice"] > 0 and rng.random() < 0.0036:
                left["dup_invoice"] -= 1
                did = b.add_ledger(cid, "invoice", day, amount, inv_no(), memo=memo)
                b.plant("duplicate_document", entry_ids=[iid, did], entity_id=cid, amount=amount,
                        lines=[("4000", amount, 0), ("1200", 0, amount)],
                        description="Customer invoiced twice for the same period.")

            if c["payment_method"] == "CARD":
                pay_day = day + dt.timedelta(days=3 if rng.random() < 0.03 else 0)  # failed first attempt, retried
                payouts[pay_day + dt.timedelta(days=2)]["rows"].append((cid, amount, pay_day))
                # occasional refund or chargeback in a later payout
                u = rng.random()
                if u < 0.005:
                    payouts[pay_day + dt.timedelta(days=int(rng.integers(5, 20)))]["deductions"].append(
                        ("refund", cid, amount))
                elif u < 0.005 + 0.002 or (left["chargeback"] > 0 and u < 0.012):
                    planted = left["chargeback"] > 0 and u >= 0.007
                    if planted:
                        left["chargeback"] -= 1
                    payouts[pay_day + dt.timedelta(days=int(rng.integers(20, 45)))]["deductions"].append(
                        ("chargeback_planted" if planted else "chargeback", cid, amount))
            else:
                late = rng.random() < 0.1
                pay_day = day + dt.timedelta(days=int(rng.integers(7, 25) if late else rng.integers(0, 6)))
                ach_payments.append((cid, ref, amount, pay_day, c["currency"] != "USD"))

            # mid cycle upgrade with a prorated invoice
            if c["plan"] in UPGRADE and rng.random() < 0.02 and mi < 11:
                old, new = c["plan"], UPGRADE[c["plan"]]
                cycle = 30
                k = int(rng.integers(5, 25))
                remaining = cycle - k
                correct = r2((PLAN_PRICE[new] - PLAN_PRICE[old]) * remaining / cycle)
                up_day = day + dt.timedelta(days=k)
                planted = (c["payment_method"] == "ACH" and c["currency"] == "USD" and left["proration"] > 0
                           and rng.random() < 0.4)
                billed = r2(PLAN_PRICE[new] - PLAN_PRICE[old]) if planted else correct
                pref = inv_no()
                pid_inv = b.add_ledger(cid, "invoice", up_day, billed, pref,
                                       memo=f"Upgrade {old} to {new} proration, {remaining} of {cycle} days")
                if c["payment_method"] == "CARD":
                    payouts[up_day + dt.timedelta(days=2)]["rows"].append((cid, billed, up_day))
                elif planted:
                    left["proration"] -= 1
                    pd_ = up_day + dt.timedelta(days=int(rng.integers(0, 5)))
                    pid = b.add_ledger(cid, "payment", pd_, billed, pref, memo="ACH receipt")
                    bid = b.add_bank(pd_ + dt.timedelta(days=b.lag()), correct, f"ACH CREDIT {cname(cid).upper()[:20]}",
                                     b.bank_ref(pref), bank_name(cname(cid), rng), [pid])
                    diff = r2(billed - correct)
                    b.plant("proration_error", bank_ids=[bid], entry_ids=[pid_inv, pid], entity_id=cid, amount=diff,
                            lines=[("4000", diff, 0), ("1000", 0, diff)],
                            description=f"Upgrade billed at the full price difference {billed}; customer paid the prorated {correct}.")
                else:
                    ach_payments.append((cid, pref, billed, up_day + dt.timedelta(days=int(rng.integers(0, 5))), False))
                c["plan"] = new
                c["monthly_price_usd"] = PLAN_PRICE[new]

    # ---------- ACH receipts ----------
    for cid, ref, amount, pay_day, is_fx in ach_payments:
        cp = bank_name(cname(cid), rng)
        desc = f"ACH CREDIT {cname(cid).upper()[:20]}"
        if is_fx and left["fx"] > 0 and rng.random() < 0.06:
            left["fx"] -= 1
            d = r2(rng.uniform(0.01, 4.0)) * (1 if rng.random() < 0.5 else -1)
            received = r2(amount + d)
            pid = b.add_ledger(cid, "payment", pay_day, amount, ref, memo="International ACH receipt")
            bid = b.add_bank(pay_day + dt.timedelta(days=b.lag()), received, desc.replace("ACH", "INTL ACH"),
                             b.bank_ref(ref), cp, [pid])
            diff = r2(abs(d))
            lines = [("6300", diff, 0), ("1000", 0, diff)] if received < amount else [("1000", diff, 0), ("6300", 0, diff)]
            b.plant("fx_difference", bank_ids=[bid], entry_ids=[pid], entity_id=cid, amount=diff, lines=lines,
                    description=f"Foreign currency receipt settled at {received} against {amount} recorded.")
            continue
        pid = b.add_ledger(cid, "payment", pay_day, amount, ref, memo="ACH receipt")
        b.add_bank(pay_day + dt.timedelta(days=b.lag()), amount, desc, b.bank_ref(ref), cp, [pid])

        # ACH refunds, some recorded a period late
        if rng.random() < 0.006 or (left["refund_timing"] > 0 and rng.random() < 0.008):
            rdate = pay_day + dt.timedelta(days=int(rng.integers(3, 25)))
            rref = f"RFD-{int(rng.integers(100000, 999999))}"
            late = left["refund_timing"] > 0 and rng.random() < 0.7
            bid = b.add_bank(rdate, -amount, f"ACH DEBIT REFUND {cname(cid).upper()[:16]}", rref, cp)
            if late:
                left["refund_timing"] -= 1
                ldate = rdate + dt.timedelta(days=int(rng.integers(25, 41)))
                rid = b.add_ledger(cid, "refund", ldate, -amount, rref, memo="Customer refund")
                b.link(bid, [rid])
                b.plant("refund_timing", bank_ids=[bid], entry_ids=[rid], entity_id=cid, amount=amount,
                        action="note_only",
                        description="Refund paid from the bank in one period but recorded in the next.")
            else:
                rid = b.add_ledger(cid, "refund", rdate + dt.timedelta(days=int(rng.integers(0, 2))), -amount, rref,
                                   memo="Customer refund")
                b.link(bid, [rid])

    # ---------- card payouts ----------
    payout_days = sorted(payouts)
    fee_missing_days = set()
    eligible = [d for d in payout_days if payouts[d]["rows"]
                and not any(x[0] == "chargeback_planted" for x in payouts[d]["deductions"])]
    for i in rng.choice(len(eligible), size=min(COUNTS["fee_missing"], len(eligible)), replace=False):
        fee_missing_days.add(eligible[int(i)])

    for pday in payout_days:
        p = payouts[pday]
        po = f"PO-{pday:%Y%m%d}"
        entry_ids, net, gross, n = [], 0.0, 0.0, 0
        for cid, amount, charge_day in p["rows"]:
            entry_ids.append(b.add_ledger(cid, "payment", charge_day, amount, po, memo="Card payment"))
            net += amount
            gross += amount
            n += 1
        fee = r2(gross * FEE_PCT + FEE_FIXED * n)
        planted_cb = []
        for kind, cid, amount in p["deductions"]:
            if kind == "chargeback_planted" and planted_cb:
                kind = "chargeback"  # at most one planted chargeback per payout keeps issues separable
            if kind == "refund":
                entry_ids.append(b.add_ledger(cid, "refund", pday, -amount, po, memo="Card refund"))
                net -= amount
            elif kind == "chargeback":
                entry_ids.append(b.add_ledger(cid, "chargeback", pday, -amount, po, memo="Card dispute lost"))
                entry_ids.append(b.add_ledger("PROCESSOR", "chargeback_fee", pday, -CHARGEBACK_FEE, po,
                                              memo="Dispute fee"))
                net -= amount + CHARGEBACK_FEE
            else:  # planted: deducted by the processor, missing from the export
                net -= amount + CHARGEBACK_FEE
                planted_cb.append((cid, amount))
        if n == 0 and not p["deductions"]:
            continue
        if pday in fee_missing_days:
            net -= fee
        elif n:
            entry_ids.append(b.add_ledger("PROCESSOR", "processing_fee", pday, -fee, po, memo=f"Fees on {n} charges"))
            net -= fee
        bid = b.add_bank(pday, net, f"PROCESSOR PAYOUT {po}", po, "CARD PROCESSOR", entry_ids)
        if pday in fee_missing_days:
            b.plant("processor_fee_unrecorded", bank_ids=[bid], entity_id="PROCESSOR", amount=fee,
                    lines=[("6200", fee, 0), ("1000", 0, fee)],
                    description=f"Payout {po} settled net of {fee} in fees; the fee row is missing from the export.")
        for cid, amount in planted_cb:
            total = r2(amount + CHARGEBACK_FEE)
            orig = [r["entry_id"] for r in b.ledger if r["entity_id"] == cid and r["doc_code"] == "payment"
                    and abs(r["amount"] - amount) < 0.005][:1]
            b.plant("chargeback", bank_ids=[bid], entity_id=cid, amount=total,
                    lines=[("1200", amount, 0), ("6200", CHARGEBACK_FEE, 0), ("1000", 0, total)],
                    description=(f"Chargeback of {amount} plus {CHARGEBACK_FEE} fee deducted from payout {po}; "
                                 f"not in the export. Original payment {orig[0] if orig else 'unknown'}."))

    b.entities = [dict(customer_id=k, company=v["company"], plan=v["plan"], currency=v["currency"],
                       monthly_price_usd=v["monthly_price_usd"], signup_date=v["signup_date"],
                       payment_method=v["payment_method"]) for k, v in customers.items()]
    b.entities.append(dict(customer_id="PROCESSOR", company="Card processor", plan="", currency="USD",
                           monthly_price_usd=0.0, signup_date=start, payment_method=""))
    return b


def export(b: Book) -> None:
    f = b.frames()
    bank = f["bank"].sort_values(["post_date", "txn_id"])
    bank_out = pd.DataFrame({"id": bank.txn_id, "date": fmt_dates(bank.post_date, "%Y-%m-%d"),
                             "amount": bank.amount.map(lambda x: f"{x:.2f}"), "memo": bank.description,
                             "trace_number": bank.reference, "originator": bank.counterparty})
    led = f["ledger"]
    led_out = pd.DataFrame({"record_id": led.entry_id, "customer_id": led.entity_id, "type": led.doc_code,
                            "created": fmt_dates(led.doc_date, "%Y-%m-%d"),
                            "amount_usd": led.amount.map(lambda x: f"{x:.2f}"), "reference": led.reference,
                            "accounting_period": led.period, "description": led.memo})
    gl = f["gl"]
    gl_out = pd.DataFrame({"entry_id": gl.je_id, "line": gl.line_no, "account_code": gl.account,
                           "dr": gl.debit.map(lambda x: f"{x:.2f}"), "cr": gl.credit.map(lambda x: f"{x:.2f}"),
                           "period": gl.period, "source": "BILLING", "source_ref": gl.source_id, "memo": gl.memo,
                           "entry_date": fmt_dates(gl.je_date, "%Y-%m-%d")})
    chart = pd.DataFrame(CHART, columns=["account_code", "account_name", "category"])
    cust = f["entities"].copy()
    cust["signup_date"] = fmt_dates(cust.signup_date, "%Y-%m-%d")
    write_raw(b, {"bank.csv": bank_out, "billing_ledger.csv": led_out, "gl.csv": gl_out,
                                "accounts.csv": chart, "customers.csv": cust})
    b.write_ground_truth()
