"""Supplier invoices (accounts payable) for 150 vendors over 12 months.

Clean behaviour: vendors invoice weekly, monthly or quarterly. A Thursday payment run pays
everything due within a week, one payment per vendor (several invoices share the payment
reference). Vendors on 2/10 net 30 terms are paid early with the 2% discount recorded as a
separate DISC document. Some invoices receive a credit memo that reduces the next payment.

Planted issues: short payments keyed at the full invoice amount, early pay discounts taken at
the bank but not recorded, duplicate invoices paid twice, credit memos missing from the GL,
payments recorded against the wrong vendor, and batch payments covering five invoices with no
shared reference (these should auto match through the subset sum pass).
"""
from __future__ import annotations

import datetime as dt
from collections import defaultdict

import pandas as pd

from close_copilot.generate.common import Book, fmt_dates, fmt_period, r2, unique_names, write_raw

CHART = [("1000", "Operating Cash", "BANK"), ("1300", "Vendor Receivable", "RECV"),
         ("2000", "Accounts Payable", "PAYB"), ("2900", "AP Suspense", "SUSP"),
         ("4900", "Purchase Discounts Earned", "INC"), ("5000", "Purchases and COGS", "EXP")]
RULES = {"INV": [("5000", "2000")], "CM": [("2000", "5000")], "DISC": [("2000", "4900")], "PAY": [("2000", "1000")]}
CATEGORIES = ["Raw materials", "Packaging", "Freight", "Facilities", "Professional services", "IT services"]
COUNTS = dict(short_pay=25, discount=30, dup_paid=15, cm_gap=20, wrong_vendor=15, batch=15)


def build(seed: int, difficulty: str = "standard") -> Book:
    b = Book("ap", "A", seed, difficulty)
    b.posting_rules = RULES
    rng = b.rng
    start, end = dt.date(2025, 1, 1), dt.date(2025, 12, 31)

    names = unique_names(b.fake, 150, kind="company")
    vendors = {}
    for i, name in enumerate(names):
        vid = f"V-{i + 1:04d}"
        freq = "weekly" if i < 20 else ("quarterly" if i >= 120 else "monthly")
        terms = str(rng.choice(["NET30", "2/10 NET30", "NET15"], p=[0.72, 0.22, 0.06]))
        vendors[vid] = dict(VENDOR_NO=vid, VENDOR_NAME=name, TERMS=terms,
                            CATEGORY=str(rng.choice(CATEGORIES)), freq=freq,
                            base=float(rng.lognormal(7.8, 0.9)) * (0.4 if freq == "weekly" else 1.0),
                            ref_style=int(rng.integers(0, 4)), next_no=int(rng.integers(1000, 90000)),
                            method="CHK" if rng.random() < 0.2 else "ACH")

    def vendor_ref(v):
        v["next_no"] += int(rng.integers(1, 30))
        n = v["next_no"]
        return [f"INV-{n}", f"{n}", f"SI{n}", f"B-{n:06d}"][v["ref_style"]]

    left = dict(COUNTS)

    def pay(vid, run, amount, ref, memo):
        # canonical cash sign: money out is negative (the export writes it positive)
        return b.add_ledger(vid, "PAY", run, -amount, ref, memo=memo)
    batch_list = list(vendors)[:COUNTS["batch"]]  # weekly vendors, one batch each (ordered: draws must not depend on hashing)
    batch_vendors = set(batch_list)
    batch_month = {vid: int(rng.integers(2, 11)) for vid in batch_list}

    # ---------- invoices ----------
    invoices = []
    for vid, v in vendors.items():
        d = start + dt.timedelta(days=int(rng.integers(0, 7 if v["freq"] == "weekly" else 28)))
        step = {"weekly": 7, "monthly": 30, "quarterly": 91}[v["freq"]]
        while d <= end - dt.timedelta(days=3):
            amount = r2(v["base"] * rng.lognormal(0, 0.35))
            ref = vendor_ref(v)
            iid = b.add_ledger(vid, "INV", d, amount, ref, memo=f"{v['CATEGORY']} invoice")
            inv = dict(vid=vid, entry_id=iid, ref=ref, amount=amount, remaining=amount, date=d,
                       terms=v["TERMS"], paid=False)
            invoices.append(inv)
            # clean or planted credit memo
            if rng.random() < 0.04:
                cm_amt = r2(amount * rng.uniform(0.05, 0.15))
                gap = left["cm_gap"] > 0 and rng.random() < 0.45
                cid = b.add_ledger(vid, "CM", d + dt.timedelta(days=int(rng.integers(2, 8))), -cm_amt, f"CM-{ref}",
                                   memo=f"Credit memo against {ref}", post=not gap)
                inv["remaining"] = r2(amount - cm_amt)
                if gap:
                    left["cm_gap"] -= 1
                    b.plant("credit_not_posted_to_gl", entry_ids=[cid], entity_id=vid, amount=cm_amt,
                            lines=[("2000", cm_amt, 0), ("5000", 0, cm_amt)],
                            description="Vendor credit memo recorded in the AP ledger but not posted to the GL.")
            # planted duplicate invoice entry
            if left["dup_paid"] > 0 and rng.random() < 0.014 and v["freq"] != "weekly":
                left["dup_paid"] -= 1
                variant = ref.replace("-", "") if "-" in ref else f"{ref[:2]}-{ref[2:]}"
                dd = d + dt.timedelta(days=int(rng.integers(3, 20)))
                did = b.add_ledger(vid, "INV", dd, amount, variant, memo=f"{v['CATEGORY']} invoice")
                invoices.append(dict(vid=vid, entry_id=did, ref=variant, amount=amount, remaining=amount, date=dd,
                                     terms=v["TERMS"], paid=False, dup_of=iid))
            d += dt.timedelta(days=step + int(rng.integers(-3, 4)))

    # ---------- payment runs ----------
    runs = []
    d = dt.date(2025, 1, 2)
    while d <= dt.date(2026, 1, 1):
        runs.append(d)
        d += dt.timedelta(days=7)
    pay_seq = [int(rng.integers(100000, 200000))]
    chk_seq = [int(rng.integers(5000, 9000))]
    batch_done = set()

    def new_ref(v):
        if v["method"] == "CHK":
            chk_seq[0] += 1
            return f"{chk_seq[0]}"
        pay_seq[0] += int(rng.integers(1, 9))
        return f"PAY-{pay_seq[0]}"

    def bank_payment(vid, run, amount, ref, entry_ids, desc_ref=None):
        v = vendors[vid]
        desc = f"CHECK {ref}" if v["method"] == "CHK" else f"ACH PMT {v['VENDOR_NAME'].upper()[:20]}"
        return b.add_bank(run + dt.timedelta(days=b.lag()), -amount, desc, b.bank_ref(desc_ref or ref),
                          v["VENDOR_NAME"].upper()[:24], entry_ids)

    for run in runs:
        due = defaultdict(list)
        for inv in invoices:
            if inv["paid"] or inv["date"] > run:
                continue
            net = 15 if inv["terms"] == "NET15" else 30
            disc_ok = inv["terms"].startswith("2/10") and (run - inv["date"]).days <= 10
            if disc_ok or (inv["date"] + dt.timedelta(days=net)) <= run + dt.timedelta(days=7):
                inv["disc"] = disc_ok
                due[inv["vid"]].append(inv)

        for vid, invs in due.items():
            v = vendors[vid]
            # planted batch: hold a weekly vendor's invoices until five are open, then pay them together
            if vid in batch_vendors and vid not in batch_done and run.month >= batch_month[vid]:
                if len(invs) < 5:
                    continue
                grp = invs[:5]
                eids = []
                for inv in grp:
                    eids.append(pay(vid, run, inv["remaining"], f"P{inv['ref']}",
                                             memo=f"Payment of {inv['ref']}"))
                    inv["paid"] = True
                total = r2(sum(i["remaining"] for i in grp))
                bid = b.add_bank(run + dt.timedelta(days=b.lag()), -total, f"ACH PMT {v['VENDOR_NAME'].upper()[:20]}",
                                 f"BATCH{int(rng.integers(10000, 99999))}", v["VENDOR_NAME"].upper()[:24], eids)
                b.plant("batch_payment", bank_ids=[bid], entry_ids=eids, entity_id=vid, amount=total,
                        action="note_only", expected_outcome="auto_match",
                        description="One payment for five invoices with no shared reference.")
                batch_done.add(vid)
                continue

            ref = new_ref(v)
            single = len(invs) == 1
            inv0 = invs[0]
            kind = None
            if single and "dup_of" not in inv0:
                u = rng.random()
                if inv0.get("disc") and left["discount"] > 0 and u < 0.08:
                    kind = "discount"
                elif not inv0.get("disc") and left["short_pay"] > 0 and u < 0.03:
                    kind = "short_pay"
                elif left["wrong_vendor"] > 0 and 0.03 <= u < 0.042 and v["method"] == "ACH":
                    kind = "wrong_vendor"

            if kind == "discount":
                left["discount"] -= 1
                full = inv0["remaining"]
                disc = r2(full * 0.02)
                pid = pay(vid, run, full, ref, memo=f"Payment of {inv0['ref']}")
                bid = bank_payment(vid, run, r2(full - disc), ref, [pid])
                b.plant("early_payment_discount", bank_ids=[bid], entry_ids=[pid, inv0["entry_id"]], entity_id=vid,
                        amount=disc, lines=[("1000", disc, 0), ("4900", 0, disc)],
                        description=f"Paid within 10 days at 98%; the 2% discount ({disc}) was not recorded.")
                inv0["paid"] = True
                continue
            if kind == "short_pay":
                left["short_pay"] -= 1
                full = inv0["remaining"]
                ded = float(max(10, round(full * rng.uniform(0.05, 0.3) / 10) * 10))
                pid = pay(vid, run, full, ref, memo=f"Payment of {inv0['ref']}")
                bid = bank_payment(vid, run, r2(full - ded), ref, [pid])
                b.plant("short_payment", bank_ids=[bid], entry_ids=[pid, inv0["entry_id"]], entity_id=vid, amount=ded,
                        lines=[("1000", ded, 0), ("2000", 0, ded)],
                        description=f"Payment cut by {ded} for a disputed delivery but keyed at the full invoice amount.")
                inv0["paid"] = True
                continue
            if kind == "wrong_vendor":
                left["wrong_vendor"] -= 1
                others = [o for o in vendors if o != vid and vendors[o]["CATEGORY"] == v["CATEGORY"]]
                wrong = others[int(rng.integers(0, len(others)))]
                pid = pay(wrong, run, inv0["remaining"], ref, memo=f"Payment of {inv0['ref']}")
                bid = bank_payment(vid, run, inv0["remaining"], ref, [pid])
                b.plant("misapplied_payment", bank_ids=[bid], entry_ids=[pid], entity_id=vid, amount=inv0["remaining"],
                        action="subledger_adjustment",
                        description=f"Payment to {vid} ({v['VENDOR_NAME']}) recorded against {wrong}.")
                inv0["paid"] = True
                continue

            eids, total = [], 0.0
            for inv in invs:
                amt = inv["remaining"]
                if inv.get("disc"):
                    disc = r2(amt * 0.02)
                    b.add_ledger(vid, "DISC", run, -disc, f"D{inv['ref']}", memo=f"2% discount on {inv['ref']}")
                    amt = r2(amt - disc)
                eids.append(pay(vid, run, amt, ref, memo=f"Payment of {inv['ref']}"))
                total += amt
                inv["paid"] = True
            bank_payment(vid, run, r2(total), ref, eids)

    # log duplicate invoices with the resolution that fits what actually happened to the duplicate
    for inv in invoices:
        if "dup_of" in inv:
            orig = next(i for i in invoices if i["entry_id"] == inv["dup_of"])
            amt = inv["amount"]
            if not inv["paid"]:
                lines = [("2000", amt, 0), ("5000", 0, amt)]
                what = "not yet paid, so reverse it against AP"
            elif inv.get("disc"):
                disc = r2(amt * 0.02)
                lines = [("1300", r2(amt - disc), 0), ("4900", disc, 0), ("5000", 0, amt)]
                what = "paid at 98% with the discount taken, so the vendor owes back the cash paid"
            else:
                lines = [("1300", amt, 0), ("5000", 0, amt)]
                what = "paid twice, so the vendor owes back the duplicate payment"
            b.plant("duplicate_document", entry_ids=[inv["dup_of"], inv["entry_id"]], entity_id=inv["vid"],
                    amount=amt, lines=lines,
                    description=f"Invoice {orig['ref']} entered twice as {inv['ref']}; duplicate {what}.")

    b.entities = [{k: v[k] for k in ("VENDOR_NO", "VENDOR_NAME", "TERMS", "CATEGORY")} for v in vendors.values()]
    return b


def export(b: Book) -> None:
    cfg = b.cfg
    f = b.frames()
    bank = f["bank"].sort_values(["post_date", "txn_id"])
    bank_out = pd.DataFrame({"TXN_ID": bank.txn_id, "VALUE_DATE": fmt_dates(bank.post_date, "%d-%b-%Y").str.upper(),
                             "AMOUNT": bank.amount.map(lambda x: f"{x:.2f}"), "NARRATIVE": bank.description,
                             "CHECK_OR_REF": bank.reference, "BENEFICIARY": bank.counterparty})
    led = f["ledger"]
    sign = led.doc_code.map({k: v["sign"] for k, v in cfg["subledger"]["doc_codes"].items()})
    raw_amt = led.amount * sign
    # some invoice amounts come out of the ERP with sub cent tax artifacts
    jitter = (b.rng.random(len(led)) < 0.1) & (led.doc_code == "INV")
    amt_str = raw_amt.map(lambda x: f"{x:.2f}")
    amt_str[jitter] = raw_amt[jitter].map(lambda x: f"{x - 0.0031:.4f}")
    led_out = pd.DataFrame({"DOC_ID": led.entry_id, "VENDOR_NO": led.entity_id, "DOC_TYPE": led.doc_code,
                            "DOC_DATE": fmt_dates(led.doc_date, "%d-%b-%Y").str.upper(), "DOC_AMOUNT": amt_str,
                            "DOC_REF": led.reference, "FISCAL_PERIOD": fmt_period(led.period, "%YP%m"),
                            "LINE_DESC": led.memo})
    gl = f["gl"]
    gl_out = pd.DataFrame({"JE_NUMBER": gl.je_id, "JE_LINE": gl.line_no, "ACCOUNT": gl.account,
                           "DEBIT_AMT": gl.debit.map(lambda x: f"{x:.2f}"), "CREDIT_AMT": gl.credit.map(lambda x: f"{x:.2f}"),
                           "FISCAL_PERIOD": fmt_period(gl.period, "%YP%m"), "JE_SOURCE": "AP",
                           "SOURCE_DOC": gl.source_id, "DESCRIPTION": gl.memo,
                           "JE_DATE": fmt_dates(gl.je_date, "%d-%b-%Y").str.upper()})
    chart = pd.DataFrame(CHART, columns=["ACCOUNT", "DESCRIPTION", "ACCT_TYPE"])
    write_raw(b, {"bank.csv": bank_out, "ap_ledger.csv": led_out, "gl_journal.csv": gl_out,
                     "coa.csv": chart, "vendors.csv": f["entities"]})
    b.write_ground_truth()
