-- Pass 5a: sub-ledger to GL, line level. Every sub-ledger document should have a GL
-- journal whose source id points back to it, for the same amount. Also flags GL lines that
-- claim a sub-ledger source that does not exist.
WITH gl AS (
    SELECT source_id, round(sum(debit), 2) AS gl_amount, list(DISTINCT je_id) AS je_ids
    FROM gl_entry
    WHERE source_id <> ''
    GROUP BY source_id
)
SELECT s.entry_id, NULL::VARCHAR[] AS je_ids, s.entity_id, s.period, s.doc_date, abs(s.amount) AS sub_amount,
       0.0 AS gl_amount, 'missing_gl_posting' AS break_type, s.control_effect
FROM subledger_txn s LEFT JOIN gl ON gl.source_id = s.entry_id
WHERE gl.source_id IS NULL
UNION ALL
SELECT s.entry_id, gl.je_ids, s.entity_id, s.period, s.doc_date, abs(s.amount), gl.gl_amount,
       'gl_amount_differs', s.control_effect
FROM subledger_txn s JOIN gl ON gl.source_id = s.entry_id
WHERE abs(gl.gl_amount - abs(s.amount)) > 0.005
UNION ALL
SELECT NULL, gl.je_ids, NULL, NULL, NULL, 0.0, gl.gl_amount, 'gl_source_not_found', 0.0
FROM gl LEFT JOIN subledger_txn s ON s.entry_id = gl.source_id
WHERE s.entry_id IS NULL
ORDER BY break_type, entry_id;
