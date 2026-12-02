# Close policies: accounts payable

## materiality
Any single proposed adjustment whose debits total more than $10,000 must be escalated to the
controller with the draft entry attached.

## cash
Operating cash (1000) is only adjusted when a bank statement line supports the change. Cite the
bank transaction id.

## discounts
Vendors on 2/10 NET30 terms allow a 2% discount when paid within 10 days of the invoice date.
Discounts taken are income: credit Purchase Discounts Earned (4900). If a payment cleared the
bank at 98% but was recorded at the full invoice amount, book the discount: debit Operating
Cash (1000), credit Purchase Discounts Earned (4900) for the 2%.

## short_pays
When a payment is reduced for a disputed delivery, record the payment at the amount that
cleared the bank and leave the remainder open in Accounts Payable until the vendor issues a
credit memo. Correct an overstated payment with: debit Operating Cash (1000), credit Accounts
Payable (2000) for the difference.

## credit_memos
Vendor credit memos reduce what we owe: debit Accounts Payable (2000), credit Purchases and
COGS (5000). A credit memo in the AP ledger that never posted to the GL is booked with that
entry.

## duplicates
The same vendor invoice entered twice (reference differs only by punctuation or case) and paid
twice is an overpayment. Reverse the duplicate expense into a receivable from the vendor and
request a refund: debit Vendor Receivable (1300), credit Purchases and COGS (5000).

## misapplied_payments
A payment recorded against the wrong vendor does not change the GL (both vendors sit in 2000).
Move it to the correct vendor with a sub-ledger adjustment; no journal entry.

## batch_payments
A single bank payment can settle several invoices for one vendor. If the rules did not pair
it, identify the ledger payments that sum to it and document the match (note only).

## timing
A bank line and a ledger payment for the same transaction that the rules could not pair is a
matching gap: document the pairing as note only.
