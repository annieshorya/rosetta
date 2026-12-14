-- Silver, step 1: parse and normalise each source.
--
-- No rows are removed in this file. Duplicates and bad rows are flagged here and removed in
-- silver.sql, and every removed row lands in silver.quarantine, so for each entity:
--   rows in *_conformed = rows in silver + rows in quarantine        (checked by rosetta-verify)
--
-- The Python mirror of these rules is src/rosetta/normalise.py; tests use it to check the generator.

-- ---------------------------------------------------------------- customers (CRM) ----------------
CREATE OR REFRESH MATERIALIZED VIEW silver.customer_conformed
COMMENT 'CRM customers with keys, dates, phones and codes normalised. Duplicates are flagged (dedupe_rank > 1), not removed.'
AS
WITH parsed AS (
  SELECT
    -- CUST-000123 -> 123. The same number appears in billing as C123 or c-000123.
    try_cast(nullif(regexp_extract(trim(cust_id), '([0-9]+)$', 1), '') AS BIGINT) AS customer_key,
    nullif(trim(cust_id), '')                                AS source_customer_id,
    trim(first_name)                                         AS first_name,
    trim(last_name)                                          AS last_name,
    lower(trim(email))                                       AS email,
    regexp_replace(mobile, '[^0-9]', '')                     AS mobile_digits,
    CAST(coalesce(try_to_timestamp(trim(dob), 'yyyy-MM-dd'),
                  try_to_timestamp(trim(dob), 'dd/MM/yyyy')) AS DATE)         AS date_of_birth,
    trim(address_line)                                       AS address_line,
    trim(suburb)                                             AS suburb,
    upper(trim(state))                                       AS state,
    trim(postcode)                                           AS postcode,
    CAST(coalesce(try_to_timestamp(trim(signup_date), 'yyyy-MM-dd'),
                  try_to_timestamp(trim(signup_date), 'dd/MM/yyyy')) AS DATE) AS signup_date,
    CASE lower(trim(segment))
      WHEN 'cons' THEN 'consumer'
      WHEN 'consumer' THEN 'consumer'
      WHEN 'smb' THEN 'small_business'
      WHEN 'small business' THEN 'small_business'
    END                                                      AS segment,
    CASE lower(trim(status))
      WHEN 'a' THEN 'active'
      WHEN 'active' THEN 'active'
      WHEN '1' THEN 'active'
      WHEN 'i' THEN 'inactive'
      WHEN 'inactive' THEN 'inactive'
      WHEN '0' THEN 'inactive'
    END                                                      AS status,
    _source_file,
    _ingested_at
  FROM bronze.crm_customers_raw
),
keyed AS (
  SELECT
    *,
    -- Australian mobiles to E.164: 0412 345 678 and +61 412 345 678 both become +61412345678
    CASE
      WHEN mobile_digits RLIKE '^614[0-9]{8}$' THEN concat('+', mobile_digits)
      WHEN mobile_digits RLIKE '^04[0-9]{8}$' THEN concat('+61', substr(mobile_digits, 2))
    END AS mobile,
    -- The same person entered twice has the same email and date of birth, even under a new id.
    coalesce(
      concat(email, '|', CAST(date_of_birth AS STRING)),
      concat('key:', CAST(customer_key AS STRING)),
      concat_ws(':', 'row', _source_file, source_customer_id, email, first_name, last_name)
    ) AS dedupe_key
  FROM parsed
)
SELECT
  customer_key,
  source_customer_id,
  first_name,
  last_name,
  email,
  mobile,
  date_of_birth,
  address_line,
  suburb,
  state,
  postcode,
  signup_date,
  segment,
  status,
  dedupe_key,
  -- The lowest customer key wins: it is the original record, the others were entered later.
  row_number() OVER (
    PARTITION BY dedupe_key ORDER BY customer_key ASC NULLS LAST, _ingested_at, _source_file
  ) AS dedupe_rank,
  -- The key of the record that wins; for a duplicate, the customer it duplicates.
  first_value(customer_key) OVER (
    PARTITION BY dedupe_key ORDER BY customer_key ASC NULLS LAST, _ingested_at, _source_file
  ) AS survivor_customer_key,
  _source_file,
  _ingested_at
FROM keyed;

-- ---------------------------------------------------------------- services (billing accounts) ----
-- No data-quality rules on services, so this is the silver table itself.
CREATE OR REFRESH MATERIALIZED VIEW silver.service
COMMENT 'One row per service (mobile or broadband), linked to its customer.'
AS
WITH parsed AS (
  SELECT
    try_cast(trim(account_no) AS BIGINT)                                            AS service_key,
    trim(account_no)                                                                AS account_no,
    try_cast(nullif(regexp_extract(trim(client_ref), '([0-9]+)$', 1), '') AS BIGINT) AS customer_key,
    upper(trim(plan_code))                                                          AS plan_code,
    regexp_replace(msisdn, '[^0-9]', '')                                            AS msisdn_digits,
    CASE upper(trim(acct_status))
      WHEN 'OPEN' THEN 'active'
      WHEN 'SUSP' THEN 'suspended'
      WHEN 'CLOSED' THEN 'closed'
    END                                                                             AS status,
    -- opened arrives as epoch milliseconds, dd/MM/yyyy or yyyy-MM-dd
    coalesce(
      timestamp_millis(try_cast(trim(opened) AS BIGINT)),
      try_to_timestamp(trim(opened), 'dd/MM/yyyy'),
      try_to_timestamp(trim(opened), 'yyyy-MM-dd')
    )                                                                               AS opened_at,
    _source_file,
    _ingested_at
  FROM bronze.billing_accounts_raw
)
SELECT
  service_key,
  account_no,
  customer_key,
  plan_code,
  CASE
    WHEN plan_code LIKE 'MOB-%' THEN 'mobile'
    WHEN plan_code LIKE 'NBN-%' THEN 'broadband'
  END AS service_type,
  CASE
    WHEN msisdn_digits RLIKE '^614[0-9]{8}$' THEN concat('+', msisdn_digits)
    WHEN msisdn_digits RLIKE '^04[0-9]{8}$' THEN concat('+61', substr(msisdn_digits, 2))
  END AS msisdn,
  status,
  opened_at,
  _source_file,
  _ingested_at
FROM parsed;

-- ---------------------------------------------------------------- invoices (billing) ------------
CREATE OR REFRESH MATERIALIZED VIEW silver.invoice_conformed
COMMENT 'Invoices with amounts in AUD dollars, parsed dates, and the customer resolved through the service.'
AS
WITH parsed AS (
  SELECT
    nullif(trim(invoice_no), '')                                             AS invoice_id,
    try_cast(trim(account_no) AS BIGINT)                                     AS service_key,
    CAST(try_cast(trim(amount_cents) AS DECIMAL(14, 0)) / 100 AS DECIMAL(12, 2)) AS amount_aud,
    upper(trim(currency))                                                    AS currency,
    CAST(coalesce(try_to_timestamp(trim(issue_date), 'dd/MM/yyyy'),
                  try_to_timestamp(trim(issue_date), 'yyyy-MM-dd')) AS DATE) AS issue_date,
    CAST(coalesce(try_to_timestamp(trim(due_date), 'dd/MM/yyyy'),
                  try_to_timestamp(trim(due_date), 'yyyy-MM-dd')) AS DATE)   AS due_date,
    CAST(coalesce(try_to_timestamp(trim(paid_date), 'dd/MM/yyyy'),
                  try_to_timestamp(trim(paid_date), 'yyyy-MM-dd')) AS DATE)  AS paid_date,
    CASE lower(trim(paid_flag))
      WHEN 'y' THEN true
      WHEN 'true' THEN true
      WHEN 'n' THEN false
      WHEN 'false' THEN false
    END                                                                      AS is_paid,
    _source_file,
    _ingested_at
  FROM bronze.billing_invoices_raw
)
SELECT
  i.invoice_id,
  i.service_key,
  s.customer_key,
  i.amount_aud,
  i.currency,
  i.issue_date,
  i.due_date,
  i.paid_date,
  i.is_paid,
  i._source_file,
  i._ingested_at
FROM parsed i
LEFT JOIN silver.service s ON s.service_key = i.service_key;

-- ---------------------------------------------------------------- usage events ------------------
CREATE OR REFRESH MATERIALIZED VIEW silver.usage_event_conformed
COMMENT 'Usage events with E.164 numbers, parsed timestamps, data in MB, and the service and customer resolved by phone number.'
AS
WITH parsed AS (
  SELECT
    nullif(trim(event_id), '')                         AS event_id,
    regexp_replace(msisdn, '[^0-9]', '')               AS msisdn_digits,
    -- event_ts arrives as epoch milliseconds or ISO 8601 (2026-10-03T14:22:05Z)
    coalesce(
      timestamp_millis(try_cast(trim(event_ts) AS BIGINT)),
      try_to_timestamp(trim(event_ts))
    )                                                  AS event_ts,
    upper(trim(event_type))                            AS event_type,
    try_cast(trim(quantity) AS DOUBLE)                 AS quantity_raw,
    lower(trim(unit))                                  AS unit_raw,
    _source_file,
    _ingested_at
  FROM bronze.usage_events_raw
),
normalised AS (
  SELECT
    *,
    CASE
      WHEN msisdn_digits RLIKE '^614[0-9]{8}$' THEN concat('+', msisdn_digits)
      WHEN msisdn_digits RLIKE '^04[0-9]{8}$' THEN concat('+61', substr(msisdn_digits, 2))
    END AS msisdn,
    CASE WHEN unit_raw = 'kb' THEN quantity_raw / 1024 ELSE quantity_raw END AS quantity,
    CASE
      WHEN unit_raw IN ('kb', 'mb') THEN 'MB'
      WHEN unit_raw = 'sec' THEN 'sec'
      WHEN unit_raw = 'count' THEN 'count'
    END AS unit
  FROM parsed
)
SELECT
  n.event_id,
  s.service_key,
  s.customer_key,
  n.msisdn,
  n.event_ts,
  n.event_type,
  n.quantity,
  n.unit,
  n._source_file,
  n._ingested_at
FROM normalised n
LEFT JOIN silver.service s ON s.msisdn = n.msisdn;
