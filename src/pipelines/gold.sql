-- Gold: consumption tables for analysts and (from Phase 3) the agent.
--
-- "Recent" windows are measured from the latest usage event in the data (as_of_date), not from
-- today, so the numbers stay the same however long after generation the pipeline runs.
--
-- Every table with a customer_key also has the customer's state. The row filter works on that column, so a table
-- without it would show a regional team every customer (ADR 007).

CREATE OR REFRESH MATERIALIZED VIEW gold.customer_360
COMMENT 'One row per customer: profile, services, last 6 months of billing and last 60 days of data usage.'
TBLPROPERTIES ('quality' = 'gold')
AS
WITH as_of AS (
  SELECT CAST(max(event_ts) AS DATE) AS as_of_date FROM silver.usage_event
),
services AS (
  SELECT
    customer_key,
    count(*)                        AS service_count,
    count_if(status = 'active')     AS active_service_count,
    array_sort(collect_set(plan_code)) AS plan_codes
  FROM silver.service
  GROUP BY customer_key
),
billing AS (
  SELECT
    i.customer_key,
    sum(i.amount_aud) FILTER (WHERE i.issue_date > add_months(a.as_of_date, -6)) AS billed_6m_aud,
    count_if(
      i.issue_date > add_months(a.as_of_date, -6)
      AND ((i.is_paid AND i.paid_date > i.due_date) OR (NOT i.is_paid AND i.due_date < a.as_of_date))
    ) AS late_payments_6m
  FROM silver.invoice i
  CROSS JOIN as_of a
  GROUP BY i.customer_key
),
data_usage AS (
  SELECT
    u.customer_key,
    sum(u.quantity) FILTER (
      WHERE u.event_type = 'DATA' AND CAST(u.event_ts AS DATE) > date_sub(a.as_of_date, 30)
    ) AS data_mb_30d,
    sum(u.quantity) FILTER (
      WHERE u.event_type = 'DATA'
        AND CAST(u.event_ts AS DATE) > date_sub(a.as_of_date, 60)
        AND CAST(u.event_ts AS DATE) <= date_sub(a.as_of_date, 30)
    ) AS data_mb_prev_30d
  FROM silver.usage_event u
  CROSS JOIN as_of a
  GROUP BY u.customer_key
)
SELECT
  c.customer_key,
  c.first_name,
  c.last_name,
  c.email,
  c.mobile,
  c.date_of_birth,
  c.state,
  c.segment,
  c.status,
  c.signup_date,
  CAST(floor(months_between(a.as_of_date, c.signup_date)) AS INT) AS tenure_months,
  coalesce(s.service_count, 0)                                     AS service_count,
  coalesce(s.active_service_count, 0)                              AS active_service_count,
  s.plan_codes,
  coalesce(b.billed_6m_aud, 0)                                     AS billed_6m_aud,
  CAST(coalesce(b.billed_6m_aud, 0) / 6 AS DECIMAL(12, 2))         AS avg_monthly_spend_aud,
  coalesce(b.late_payments_6m, 0)                                  AS late_payments_6m,
  round(coalesce(u.data_mb_30d, 0), 1)                             AS data_mb_30d,
  round(coalesce(u.data_mb_prev_30d, 0), 1)                        AS data_mb_prev_30d,
  a.as_of_date
FROM silver.customer c
CROSS JOIN as_of a
LEFT JOIN services s ON s.customer_key = c.customer_key
LEFT JOIN billing b ON b.customer_key = c.customer_key
LEFT JOIN data_usage u ON u.customer_key = c.customer_key;

CREATE OR REFRESH MATERIALIZED VIEW gold.monthly_revenue
COMMENT 'Invoiced revenue in AUD by month, customer segment and plan.'
TBLPROPERTIES ('quality' = 'gold')
AS SELECT
  CAST(date_trunc('MONTH', i.issue_date) AS DATE) AS revenue_month,
  c.segment,
  s.plan_code,
  count(*)                       AS invoice_count,
  count(DISTINCT i.customer_key) AS customer_count,
  sum(i.amount_aud)              AS revenue_aud
FROM silver.invoice i
JOIN silver.service s ON s.service_key = i.service_key
LEFT JOIN silver.customer c ON c.customer_key = i.customer_key
GROUP BY 1, 2, 3;

CREATE OR REFRESH MATERIALIZED VIEW gold.usage_daily
COMMENT 'Usage per service per day: data in MB, voice in minutes, SMS count.'
TBLPROPERTIES ('quality' = 'gold')
AS SELECT
  u.service_key,
  u.customer_key,
  c.state,
  CAST(event_ts AS DATE)                                               AS usage_date,
  round(coalesce(sum(quantity) FILTER (WHERE event_type = 'DATA'), 0), 1)       AS data_mb,
  round(coalesce(sum(quantity) FILTER (WHERE event_type = 'VOICE'), 0) / 60, 1) AS voice_minutes,
  count_if(event_type = 'SMS')                                         AS sms_count,
  count(*)                                                             AS event_count
FROM silver.usage_event u
LEFT JOIN silver.customer c ON c.customer_key = u.customer_key
GROUP BY 1, 2, 3, 4;

-- Churn signals, defined once. The agent's functions read this table, so every answer uses the same rule:
--   usage drop: mobile data in the last 30 days is more than 40% below the 30 days before
--   pays late:  2 or more late invoices in the last 6 months
--   both = high, one = medium, none = low
-- Usage can only drop on a service that is still open, so data_change_pct is NULL for customers
-- without an active mobile service.
CREATE OR REFRESH MATERIALIZED VIEW gold.customer_risk
COMMENT 'Churn risk per customer from two explainable signals: a drop in mobile data use and late payments. Holds no contact details.'
TBLPROPERTIES ('quality' = 'gold')
AS
WITH mobile_customers AS (
  SELECT DISTINCT customer_key
  FROM silver.service
  WHERE service_type = 'mobile' AND status = 'active'
),
measured AS (
  SELECT
    c.customer_key,
    c.state,
    c.segment,
    c.plan_codes,
    c.avg_monthly_spend_aud,
    c.data_mb_30d,
    c.data_mb_prev_30d,
    CASE
      WHEN m.customer_key IS NOT NULL AND c.data_mb_prev_30d > 0
      THEN round(100 * (c.data_mb_30d - c.data_mb_prev_30d) / c.data_mb_prev_30d, 1)
    END AS data_change_pct,
    c.late_payments_6m,
    c.as_of_date
  FROM gold.customer_360 c
  LEFT JOIN mobile_customers m ON m.customer_key = c.customer_key
),
signals AS (
  SELECT
    *,
    coalesce(data_change_pct < -40, false) AS has_usage_drop,
    late_payments_6m >= 2                  AS pays_late
  FROM measured
)
SELECT
  *,
  CASE
    WHEN has_usage_drop AND pays_late THEN 'high'
    WHEN has_usage_drop OR pays_late THEN 'medium'
    ELSE 'low'
  END AS risk_band
FROM signals;

CREATE OR REFRESH MATERIALIZED VIEW gold.invoice_history
COMMENT 'One row per invoice with its plan and payment status as of the latest usage date.'
TBLPROPERTIES ('quality' = 'gold')
AS
WITH as_of AS (
  SELECT CAST(max(event_ts) AS DATE) AS as_of_date FROM silver.usage_event
)
SELECT
  i.customer_key,
  c.state,
  i.invoice_id,
  i.service_key,
  s.plan_code,
  i.issue_date,
  i.due_date,
  i.paid_date,
  i.amount_aud,
  CASE
    WHEN i.is_paid AND i.paid_date > i.due_date THEN 'paid_late'
    WHEN i.is_paid THEN 'paid_on_time'
    WHEN i.due_date < a.as_of_date THEN 'overdue'
    ELSE 'not_yet_due'
  END AS payment_status,
  a.as_of_date
FROM silver.invoice i
CROSS JOIN as_of a
JOIN silver.service s ON s.service_key = i.service_key
LEFT JOIN silver.customer c ON c.customer_key = i.customer_key;
