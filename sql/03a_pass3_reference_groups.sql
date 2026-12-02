-- Pass 3a: many to one by shared reference. Sub-ledger documents that carry the same batch
-- reference (a processor payout, a payment run) are summed and matched to one bank line
-- with that reference and exactly that amount.
WITH grp AS (
    SELECT ref_norm, round(sum(amount), 2) AS total, count(*) AS n, max(doc_date) AS last_date,
           list(entry_id ORDER BY entry_id) AS entry_ids
    FROM sub_open
    WHERE ref_norm <> ''
    GROUP BY ref_norm
    HAVING count(*) > 1
)
SELECT b.txn_id, g.entry_ids, g.n, abs(date_diff('day', g.last_date, b.post_date)) AS day_gap
FROM bank_open b
JOIN grp g
  ON b.amount = g.total
 AND (b.ref_norm = g.ref_norm
      OR (length(b.ref_norm) >= 6 AND starts_with(g.ref_norm, b.ref_norm)))
 AND b.post_date BETWEEN g.last_date - to_days(CAST($window AS INTEGER)) AND g.last_date + to_days(CAST($window AS INTEGER))
ORDER BY day_gap, b.txn_id, g.ref_norm;
