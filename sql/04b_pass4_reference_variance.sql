-- Pass 4b: same reference, different amount. Pairs an open bank line with the open
-- sub-ledger document(s) that carry its reference within $window days when the amounts do
-- not agree. These are matched with a variance and always become amount_difference
-- exceptions (partial payments, short pays, discounts, FX, payouts net of fees or
-- chargebacks). Python labels net of fee payouts using the dataset's fee pattern.
WITH grp AS (
    SELECT ref_norm, round(sum(amount), 2) AS total, count(*) AS n, max(doc_date) AS last_date,
           list(entry_id ORDER BY entry_id) AS entry_ids,
           round(sum(CASE WHEN doc_type = 'payment' THEN amount ELSE 0 END), 2) AS gross_payments,
           sum(CASE WHEN doc_type = 'payment' THEN 1 ELSE 0 END) AS n_payments
    FROM sub_open
    WHERE ref_norm <> ''
    GROUP BY ref_norm
)
SELECT b.txn_id, b.amount AS bank_amount, g.total AS sub_total, round(b.amount - g.total, 2) AS variance,
       g.entry_ids, g.n, g.gross_payments, g.n_payments,
       abs(date_diff('day', g.last_date, b.post_date)) AS day_gap
FROM bank_open b
JOIN grp g
  ON (b.ref_norm = g.ref_norm OR (length(b.ref_norm) >= 6 AND starts_with(g.ref_norm, b.ref_norm)))
 AND sign(b.amount) = sign(g.total)
 AND b.amount <> g.total
 AND abs(b.amount - g.total) < 0.9 * abs(g.total)
 AND b.post_date BETWEEN g.last_date - to_days(CAST($window AS INTEGER)) AND g.last_date + to_days(CAST($window AS INTEGER))
WHERE b.ref_norm <> '';
