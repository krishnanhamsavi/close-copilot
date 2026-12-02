# Close policies: subscription billing (customer receivables)

## materiality
Any single proposed adjustment whose debits total more than $2,500 must be escalated to the
controller with the draft entry attached.

## cash
Operating cash (1000) is only adjusted when a bank statement line supports the change. Cite the
bank transaction id.

## processor_fees
Card payments settle in daily payouts. The processor deducts 2.9% plus $0.30 per charge before
paying out. Fees are recorded per payout. If a payout arrived net of fees that were never
recorded, book them: debit Payment Processing Fees (6200), credit Operating Cash (1000) for the
fee amount.

## chargebacks
A lost dispute is deducted from a payout together with a $15 dispute fee. Reopen the customer
receivable for the disputed amount (debit Accounts Receivable 1200), book the dispute fee to
Payment Processing Fees (6200), and credit Operating Cash (1000) for the total deducted.

## refunds
Refunds post to Refunds and Credits (4050) against cash. A refund that left the bank in one
period but was recorded in the billing system in a later period is a timing difference: when
both the bank line and the billing record exist, document the pairing (note only). No entry.

## fx
Foreign currency customers are invoiced in USD at the invoice date rate. Differences between
the USD recorded and the USD received are FX differences: book them to FX Gain or Loss (6300)
against cash. Received less than recorded: debit 6300, credit 1000. Received more: debit 1000,
credit 6300.

## prorations
A mid cycle upgrade is billed as (new plan price minus old plan price) x remaining days / 30.
Customers pay the correctly prorated amount. If the upgrade invoice and its receipt were
recorded at the unprorated price difference while the bank received the prorated amount,
correct revenue and cash for the difference: debit Subscription Revenue (4000), credit
Operating Cash (1000).

## duplicates
Only one subscription invoice per customer per billing period. A duplicate invoice is voided:
debit Subscription Revenue (4000), credit Accounts Receivable (1200) for the duplicate amount.

## misapplied_payments
A receipt posted to the wrong customer does not change the GL. Move it with a sub-ledger
adjustment; no journal entry.

## timing
A bank line and a billing record for the same transaction that the rules could not pair is a
matching gap: document the pairing as note only.
