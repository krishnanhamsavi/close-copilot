-- Duplicate suspects.
-- Sub-ledger: two billing documents (charges or fees) for the same entity, document code
-- and amount that share a normalized reference or fall in the same period.
SELECT a.entry_id AS first_id, b.entry_id AS second_id, a.entity_id, a.amount, b.doc_date, b.period, 'subledger' AS side
FROM subledger_txn a
JOIN subledger_txn b
  ON a.entity_id = b.entity_id AND a.doc_code = b.doc_code AND a.amount = b.amount
 AND a.entry_id < b.entry_id
 AND (ref_norm(a.reference) = ref_norm(b.reference) OR a.period = b.period)
WHERE a.doc_type IN ('charge', 'fee') AND NOT a.is_cash AND NOT b.is_cash
UNION ALL
-- Bank: an open bank line that repeats another bank line's amount, reference and
-- counterparty within $window days.
SELECT o.txn_id, u.txn_id, NULL, u.amount, u.post_date, NULL, 'bank'
FROM bank_open u
JOIN bank_txn o
  ON o.txn_id <> u.txn_id AND o.amount = u.amount
 AND ref_norm(o.reference) = u.ref_norm AND o.counterparty = u.counterparty
 AND abs(date_diff('day', o.post_date, u.post_date)) <= CAST($window AS INTEGER)
WHERE u.ref_norm <> ''
ORDER BY side DESC, first_id, second_id;
