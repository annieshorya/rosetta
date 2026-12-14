-- Quarantine: every conformed row that did not reach silver, with the rule(s) it broke.
--
-- DROP ROW removes a row from the silver table without keeping it anywhere, which hides data loss.
-- This view keeps those rows. The conditions below must use the same expression text as the DROP
-- rules in silver.sql (tests/test_pipeline_sql.py checks this).

CREATE OR REFRESH MATERIALIZED VIEW silver.quarantine
COMMENT 'Rows removed on the way to silver, with the failed rules. For each entity, conformed rows = silver rows + quarantine rows.'
AS
-- Customers entered twice (a new id for the same person, or the same record delivered again)
SELECT
  'customer'                                   AS entity,
  coalesce(source_customer_id, '(missing id)') AS record_id,
  'duplicate'                                  AS failed_rules,
  to_json(struct(*))                           AS record,
  _source_file,
  _ingested_at
FROM silver.customer_conformed
WHERE dedupe_rank > 1

UNION ALL

SELECT
  'customer',
  coalesce(source_customer_id, '(missing id)'),
  concat_ws(',',
    IF(NOT (customer_key IS NOT NULL), 'customer_key_not_null', NULL),
    IF(NOT (signup_date IS NULL OR signup_date <= current_date()), 'signup_not_in_future', NULL)
  ),
  to_json(struct(*)),
  _source_file,
  _ingested_at
FROM silver.customer_conformed
WHERE dedupe_rank = 1
  AND (
    NOT (customer_key IS NOT NULL)
    OR NOT (signup_date IS NULL OR signup_date <= current_date())
  )

UNION ALL

SELECT
  'invoice',
  coalesce(invoice_id, '(missing id)'),
  concat_ws(',',
    IF(NOT (invoice_id IS NOT NULL), 'invoice_id_not_null', NULL),
    IF(NOT (amount_aud IS NOT NULL AND amount_aud >= 0), 'amount_non_negative', NULL),
    IF(NOT (customer_key IS NOT NULL), 'invoice_has_known_customer', NULL)
  ),
  to_json(struct(*)),
  _source_file,
  _ingested_at
FROM silver.invoice_conformed
WHERE NOT (invoice_id IS NOT NULL)
   OR NOT (amount_aud IS NOT NULL AND amount_aud >= 0)
   OR NOT (customer_key IS NOT NULL)

UNION ALL

SELECT
  'usage_event',
  coalesce(event_id, '(missing id)'),
  concat_ws(',',
    IF(NOT (event_ts IS NOT NULL), 'event_ts_not_null', NULL),
    IF(NOT (event_ts IS NULL OR event_ts <= current_timestamp() + INTERVAL 5 MINUTES), 'event_ts_not_in_future', NULL),
    IF(NOT (quantity IS NOT NULL AND quantity >= 0), 'quantity_non_negative', NULL)
  ),
  to_json(struct(*)),
  _source_file,
  _ingested_at
FROM silver.usage_event_conformed
WHERE NOT (event_ts IS NOT NULL)
   OR NOT (event_ts IS NULL OR event_ts <= current_timestamp() + INTERVAL 5 MINUTES)
   OR NOT (quantity IS NOT NULL AND quantity >= 0);
