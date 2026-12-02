-- Working state for a matching run. Everything the passes read is derived from the
-- canonical tables (bank_txn, subledger_txn, gl_entry, entity); matching writes only to
-- match_header / match_line / exceptions.
CREATE OR REPLACE MACRO ref_norm(r) AS regexp_replace(upper(coalesce(r, '')), '[^A-Z0-9]', '', 'g');

CREATE OR REPLACE TABLE match_header (
    match_id INTEGER, pass INTEGER, rule VARCHAR, bank_total DECIMAL(14,2), sub_total DECIMAL(14,2),
    variance DECIMAL(14,2), status VARCHAR, hint VARCHAR);
CREATE OR REPLACE TABLE match_line (match_id INTEGER, side VARCHAR, record_id VARCHAR);

CREATE OR REPLACE VIEW bank_open AS
SELECT b.*, ref_norm(b.reference) AS ref_norm
FROM bank_txn b
WHERE b.txn_id NOT IN (SELECT record_id FROM match_line WHERE side = 'bank');

CREATE OR REPLACE VIEW sub_open AS
SELECT s.*, ref_norm(s.reference) AS ref_norm, e.name AS entity_name
FROM subledger_txn s LEFT JOIN entity e USING (entity_id)
WHERE s.is_cash
  AND s.entry_id NOT IN (SELECT record_id FROM match_line WHERE side = 'sub');
