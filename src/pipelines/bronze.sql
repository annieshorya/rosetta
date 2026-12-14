-- Bronze: the landed files exactly as delivered, loaded incrementally with Auto Loader.
--
-- Every column stays a string (inferColumnTypes => false), so a malformed value never blocks a load.
-- Typing and cleaning happen in silver, where failures are visible (ADR 001).
-- ${landing_path} comes from the pipeline configuration in resources/medallion.pipeline.yml.

CREATE OR REFRESH STREAMING TABLE bronze.crm_customers_raw
COMMENT 'CRM customer records exactly as delivered (CSV). All columns are strings.'
TBLPROPERTIES ('quality' = 'bronze')
AS SELECT
  *,
  _metadata.file_path AS _source_file,
  current_timestamp() AS _ingested_at
FROM STREAM read_files(
  '${landing_path}/crm/',
  format => 'csv',
  header => true,
  inferColumnTypes => false
);

CREATE OR REFRESH STREAMING TABLE bronze.billing_accounts_raw
COMMENT 'Billing accounts (one per service) exactly as delivered (JSON lines). All columns are strings.'
TBLPROPERTIES ('quality' = 'bronze')
AS SELECT
  *,
  _metadata.file_path AS _source_file,
  current_timestamp() AS _ingested_at
FROM STREAM read_files(
  '${landing_path}/billing_accounts/',
  format => 'json',
  inferColumnTypes => false
);

CREATE OR REFRESH STREAMING TABLE bronze.billing_invoices_raw
COMMENT 'Billing invoices exactly as delivered (JSON lines). All columns are strings.'
TBLPROPERTIES ('quality' = 'bronze')
AS SELECT
  *,
  _metadata.file_path AS _source_file,
  current_timestamp() AS _ingested_at
FROM STREAM read_files(
  '${landing_path}/billing_invoices/',
  format => 'json',
  inferColumnTypes => false
);

CREATE OR REFRESH STREAMING TABLE bronze.usage_events_raw
COMMENT 'Network usage events (data, voice, SMS) exactly as delivered (JSON lines). All columns are strings.'
TBLPROPERTIES ('quality' = 'bronze')
AS SELECT
  *,
  _metadata.file_path AS _source_file,
  current_timestamp() AS _ingested_at
FROM STREAM read_files(
  '${landing_path}/usage/',
  format => 'json',
  inferColumnTypes => false
);
