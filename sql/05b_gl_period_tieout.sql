-- Pass 5b: sub-ledger to GL, period totals on the control account (AR or AP).
-- $sign is +1 for a receivable ledger (debit balance) and -1 for a payable ledger.
WITH sub AS (
    SELECT period, round(sum(control_effect), 2) AS sub_movement
    FROM subledger_txn GROUP BY period
),
gl AS (
    SELECT period, round(CAST($sign AS INTEGER) * sum(debit - credit), 2) AS gl_movement
    FROM gl_entry WHERE account = $control_account GROUP BY period
)
SELECT coalesce(sub.period, gl.period) AS period, coalesce(sub_movement, 0) AS sub_movement,
       coalesce(gl_movement, 0) AS gl_movement,
       round(coalesce(sub_movement, 0) - coalesce(gl_movement, 0), 2) AS variance
FROM sub FULL OUTER JOIN gl ON sub.period = gl.period
ORDER BY 1;
