# Close policies: property portfolio (tenant receivables)

## materiality
Any single proposed adjustment whose debits total more than $2,500 must be escalated to the
controller with the draft entry attached. Below that, the reconciliation preparer may propose
the entry for normal review.

## cash
Operating cash (1000) is only adjusted when a bank statement line supports the change. Cite the
bank transaction id. Bank errors (the bank credited or debited us by mistake) are not booked;
they are documented and the bank is asked to correct them.

## partial_payments
Receipts are recorded at the amount actually deposited. If a receipt was keyed for more than
the bank received, reduce the receipt to the deposited amount: debit Tenant Receivables (1200)
and credit Operating Cash (1000) for the difference. The tenant keeps an open balance and
collections follows up. Do not write off the difference.

## nsf
When a tenant payment is returned (NSF or returned item), reverse the receipt on the tenant
ledger and in the GL: debit Tenant Receivables (1200), credit Operating Cash (1000) for the
returned amount. Charge the standard $35 NSF fee in the same entry: debit Tenant Receivables
(1200), credit NSF Fee Income (4300). A later replacement payment is recorded as a new receipt.

## late_fees
Rent is due on the 1st. A single $75 late fee is charged on the 6th when rent is still unpaid.
Only one late fee may be charged per tenant per month. A duplicate late fee is reversed: debit
Late Fee Income (4100), credit Tenant Receivables (1200).

## concessions
Concessions (move in specials, renewal credits) are recorded on the tenant ledger and must post
to the GL as debit Rent Concessions (4200), credit Tenant Receivables (1200). If the tenant
ledger shows a concession that never reached the GL, book that entry for the concession amount.

## prorations
Move in rent is prorated by calendar day: monthly rent x days occupied / days in the month,
counting the move in day. Tenants pay the lease proration. If the system billed and recorded a
receipt at a wrong proration while the bank received the correct amount, correct revenue and
cash for the difference: debit Rental Income (4000), credit Operating Cash (1000). The tenant
balance is corrected on the ledger by the same amount.

## duplicates
Two identical bank deposits (same amount, reference and payer within a few days) with only one
receipt on the tenant ledger indicate the bank credited the deposit twice. Do not book an
entry; document it as a reconciling item (note only) and request a bank correction.

## misapplied_payments
A receipt posted to the wrong tenant does not change the GL (both tenants sit in 1200). Move
the receipt to the correct tenant with a sub-ledger adjustment; no journal entry.

## lump_deposits
The housing authority sends one deposit covering several voucher tenants. If the rules did not
split it, identify the tenant receipts that sum to the deposit and document the match (note
only). No entry is needed when the tenant ledger already holds the individual receipts.

## timing
A bank line and a sub-ledger document for the same transaction that the rules could not pair
(date outside the window, reference cut or mangled) is a matching gap: document the pairing
as note only. No entry.
