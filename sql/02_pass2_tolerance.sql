-- Pass 2: tolerance. Same amount, dates within $window days, references that match after
-- normalization: equal, one a truncation of the other, or Jaro-Winkler >= $ref_sim.
-- Counterparty name similarity only breaks ties between equally good references.
WITH cand AS (
    SELECT b.txn_id, s.entry_id,
           CASE WHEN b.ref_norm = s.ref_norm THEN 1.0
                WHEN length(b.ref_norm) >= 6 AND starts_with(s.ref_norm, b.ref_norm) THEN 0.97
                WHEN length(s.ref_norm) >= 6 AND starts_with(b.ref_norm, s.ref_norm) THEN 0.97
                ELSE jaro_winkler_similarity(b.ref_norm, s.ref_norm) END AS ref_sim,
           abs(date_diff('day', s.doc_date, b.post_date)) AS day_gap,
           -- share of the bank payer's name tokens found in the sub-ledger entity name
           coalesce(len(list_intersect(regexp_extract_all(upper(b.counterparty), '[A-Z]{3,}'),
                                       regexp_extract_all(upper(s.entity_name), '[A-Z]{3,}')))
                    / greatest(1, len(regexp_extract_all(upper(b.counterparty), '[A-Z]{3,}'))), 0) AS name_sim
    FROM bank_open b
    JOIN sub_open s
      ON b.amount = s.amount
     AND b.post_date BETWEEN s.doc_date - to_days(CAST($window AS INTEGER)) AND s.doc_date + to_days(CAST($window AS INTEGER))
    WHERE b.ref_norm <> '' AND s.ref_norm <> ''
)
SELECT txn_id, entry_id, ref_sim + 0.5 * name_sim - 0.02 * day_gap AS score
FROM cand
WHERE ref_sim >= $ref_sim;
