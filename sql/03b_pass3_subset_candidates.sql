-- Pass 3b: one to many without a shared reference (lump deposits, batch payments).
-- This query only builds the bounded candidate pool for each open bank line: open cash
-- documents with the same sign, smaller absolute amount, within $window days. The subset
-- sum search itself (group size <= max_group_size, unique solution only) runs in Python.
SELECT b.txn_id, b.amount AS bank_amount, b.counterparty, s.entry_id, s.amount, s.entity_id, s.entity_name,
       abs(date_diff('day', s.doc_date, b.post_date)) AS day_gap
FROM bank_open b
JOIN sub_open s
  ON sign(b.amount) = sign(s.amount)
 AND abs(s.amount) < abs(b.amount)
 AND b.post_date BETWEEN s.doc_date - to_days(CAST($window AS INTEGER)) AND s.doc_date + to_days(CAST($window AS INTEGER))
WHERE b.amount <> 0;
