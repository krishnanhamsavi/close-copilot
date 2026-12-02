-- Pass 1: exact. Same amount, same normalized reference, same date.
SELECT b.txn_id, s.entry_id, 1.0 AS score
FROM bank_open b
JOIN sub_open s
  ON b.amount = s.amount
 AND b.ref_norm = s.ref_norm
 AND b.post_date = s.doc_date
WHERE b.ref_norm <> '';
