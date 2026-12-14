-- Silver, step 2: the 12 data-quality expectations (ADR 002).
--
--   no ON VIOLATION      -> warn: keep the row, count the failure
--   ON VIOLATION DROP ROW -> drop: remove the row; silver.quarantine keeps it with the rule name
--   ON VIOLATION FAIL UPDATE -> fail: stop the update, because the pipeline logic itself is wrong
--
-- Every DROP rule here is written so it can never evaluate to NULL, and quarantine.sql uses the
-- exact same expression text. tests/test_pipeline_sql.py checks that the two files stay in step.

-- Rules 1, 3, 4: customers
CREATE OR REFRESH MATERIALIZED VIEW silver.customer (
  CONSTRAINT customer_key_not_null EXPECT (customer_key IS NOT NULL) ON VIOLATION DROP ROW,
  CONSTRAINT valid_email EXPECT (email RLIKE '^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$'),
  CONSTRAINT signup_not_in_future EXPECT (signup_date IS NULL OR signup_date <= current_date()) ON VIOLATION DROP ROW
)
COMMENT 'One row per real customer: de-duplicated CRM records that pass the customer data-quality rules.'
TBLPROPERTIES ('quality' = 'silver')
AS SELECT * EXCEPT (dedupe_key, dedupe_rank, survivor_customer_key)
FROM silver.customer_conformed
WHERE dedupe_rank = 1;

-- Rule 2: a duplicate key here means the de-duplication logic is broken, so stop the update.
CREATE OR REFRESH MATERIALIZED VIEW silver.customer_key_check (
  CONSTRAINT customer_key_unique EXPECT (key_count = 1) ON VIOLATION FAIL UPDATE
)
COMMENT 'Row count per customer_key in silver.customer. Fails the update if any key appears twice.'
AS SELECT customer_key, count(*) AS key_count
FROM silver.customer
GROUP BY customer_key;

-- Rules 5 to 8: invoices
CREATE OR REFRESH MATERIALIZED VIEW silver.invoice (
  CONSTRAINT invoice_id_not_null EXPECT (invoice_id IS NOT NULL) ON VIOLATION DROP ROW,
  CONSTRAINT amount_non_negative EXPECT (amount_aud IS NOT NULL AND amount_aud >= 0) ON VIOLATION DROP ROW,
  CONSTRAINT currency_accepted EXPECT (currency IN ('AUD')),
  CONSTRAINT invoice_has_known_customer EXPECT (customer_key IS NOT NULL) ON VIOLATION DROP ROW
)
COMMENT 'Invoices in AUD, one row per invoice, linked to a resolved service and customer.'
TBLPROPERTIES ('quality' = 'silver')
AS SELECT * FROM silver.invoice_conformed;

-- Rules 9 to 12: usage events
CREATE OR REFRESH MATERIALIZED VIEW silver.usage_event (
  CONSTRAINT event_ts_not_null EXPECT (event_ts IS NOT NULL) ON VIOLATION DROP ROW,
  CONSTRAINT event_ts_not_in_future EXPECT (event_ts IS NULL OR event_ts <= current_timestamp() + INTERVAL 5 MINUTES) ON VIOLATION DROP ROW,
  CONSTRAINT quantity_non_negative EXPECT (quantity IS NOT NULL AND quantity >= 0) ON VIOLATION DROP ROW,
  CONSTRAINT event_type_accepted EXPECT (event_type IN ('DATA', 'VOICE', 'SMS'))
)
COMMENT 'Usage events with data in MB, voice in seconds and SMS as counts, linked to a service and customer.'
TBLPROPERTIES ('quality' = 'silver')
AS SELECT * FROM silver.usage_event_conformed;
