-- Pass 4a: NSF / returned item pairs. An open negative bank line that mirrors an earlier,
-- already matched deposit (same reference, equal and opposite amount, within $nsf_window
-- days). If the sub-ledger holds a matching reversal for the same entity it is matched here;
-- if not, the line becomes an exception with the original deposit as a candidate.
WITH matched_deposit AS (
    SELECT b.txn_id, b.post_date, b.amount, ref_norm(b.reference) AS ref_norm, s.entry_id, s.entity_id
    FROM bank_txn b
    JOIN match_line mb ON mb.side = 'bank' AND mb.record_id = b.txn_id
    JOIN match_line ms ON ms.side = 'sub' AND ms.match_id = mb.match_id
    JOIN subledger_txn s ON s.entry_id = ms.record_id
    WHERE b.amount > 0
),
returned AS (
    SELECT r.txn_id AS return_txn_id, r.post_date, r.amount, d.txn_id AS deposit_txn_id,
           d.entry_id AS deposit_entry_id, d.entity_id
    FROM bank_open r
    JOIN matched_deposit d
      ON d.amount = -r.amount
     AND d.ref_norm = r.ref_norm
     AND r.post_date BETWEEN d.post_date AND d.post_date + to_days(CAST($nsf_window AS INTEGER))
    WHERE r.amount < 0 AND r.ref_norm <> ''
)
SELECT rt.*, s.entry_id AS reversal_entry_id
FROM returned rt
LEFT JOIN sub_open s
  ON s.entity_id = rt.entity_id
 AND s.amount = rt.amount
 AND s.doc_type = 'reversal'
 AND s.doc_date BETWEEN rt.post_date - INTERVAL 3 DAY AND rt.post_date + INTERVAL 7 DAY
ORDER BY rt.return_txn_id, rt.deposit_txn_id, reversal_entry_id NULLS LAST;
