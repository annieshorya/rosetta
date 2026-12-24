-- The agent's only tools: Unity Catalog SQL functions over gold tables (ADR 005).
--
-- {catalog} is filled in by src/notebooks/create_agent_tools.py. The comments are not decoration: the
-- LLM reads them to decide which function to call and what to pass.
--
-- Rules, checked by tests/test_agent_tools.py:
--   * read gold only, never bronze or silver. search_call_notes also asks the AI Search index for note ids
--   * never return a name, email, phone number or date of birth
--   * cap the rows returned, because every row is put into the prompt
--   * read the text 'null' as no filter: models send it for an optional parameter
--
-- Parameter names differ from every column name on purpose: inside a SQL function a column wins over a
-- parameter with the same name, so `WHERE customer_key = customer_key` would match every row.

CREATE OR REPLACE FUNCTION {catalog}.ai.get_customer_summary(
  customer_id BIGINT COMMENT 'Customer number, for example 1234'
)
RETURNS TABLE (
  customer_key BIGINT, segment STRING, customer_status STRING, plan_codes STRING, tenure_months INT,
  active_service_count BIGINT, avg_monthly_spend_aud DECIMAL(12, 2), billed_6m_aud DECIMAL(22, 2),
  late_payments_6m BIGINT, data_mb_30d DOUBLE, data_mb_prev_30d DOUBLE, data_change_pct DOUBLE,
  has_usage_drop BOOLEAN, pays_late BOOLEAN, risk_band STRING, as_of_date DATE
)
COMMENT 'One customer: segment, active or inactive status, plans, number of active services, tenure in months, average monthly spend and 6-month billing in AUD, late payments in 6 months, mobile data in the last 30 days and the 30 days before, percentage change, and churn risk band (high, medium or low) with its two signals. Returns no rows if the customer does not exist. Never returns contact details.'
RETURN
  SELECT
    c.customer_key, c.segment, c.status, array_join(c.plan_codes, ', '), c.tenure_months,
    c.active_service_count, c.avg_monthly_spend_aud, c.billed_6m_aud,
    c.late_payments_6m, c.data_mb_30d, c.data_mb_prev_30d, r.data_change_pct,
    r.has_usage_drop, r.pays_late, r.risk_band, c.as_of_date
  FROM {catalog}.gold.customer_360 c
  JOIN {catalog}.gold.customer_risk r ON r.customer_key = c.customer_key
  WHERE c.customer_key = customer_id;

CREATE OR REPLACE FUNCTION {catalog}.ai.get_billing_history(
  customer_id BIGINT COMMENT 'Customer number, for example 1234',
  months_back INT DEFAULT 6 COMMENT 'How many months of invoices to return, from 1 to 12'
)
RETURNS TABLE (
  invoice_id STRING, plan_code STRING, issue_date DATE, due_date DATE, paid_date DATE,
  amount_aud DECIMAL(12, 2), payment_status STRING
)
COMMENT 'Invoices for one customer, newest first, with amounts in AUD. payment_status is paid_on_time, paid_late, overdue (unpaid past the due date) or not_yet_due. Returns no rows if the customer does not exist or has no invoices in the period.'
RETURN
  SELECT
    h.invoice_id, h.plan_code, h.issue_date, h.due_date, h.paid_date, h.amount_aud, h.payment_status
  FROM {catalog}.gold.invoice_history h
  WHERE h.customer_key = customer_id
    AND h.issue_date > add_months(h.as_of_date, -least(greatest(months_back, 1), 12))
  ORDER BY h.issue_date DESC, h.invoice_id;

CREATE OR REPLACE FUNCTION {catalog}.ai.get_usage_trend(
  customer_id BIGINT COMMENT 'Customer number, for example 1234',
  weeks_back INT DEFAULT 8 COMMENT 'How many 7-day periods to return, from 1 to 12'
)
RETURNS TABLE (
  period_start DATE, period_end DATE, data_mb DOUBLE, voice_minutes DOUBLE, sms_count BIGINT
)
COMMENT 'Mobile usage for one customer in 7-day periods, newest first: data in MB, voice in minutes and SMS count, added up over all of their services. A period with no usage is returned as zeros. Returns no rows if the customer does not exist.'
RETURN
  WITH periods AS (
    SELECT c.customer_key, c.as_of_date, explode(sequence(0, 11)) AS weeks_ago
    FROM {catalog}.gold.customer_360 c
    WHERE c.customer_key = customer_id
  )
  SELECT
    date_sub(p.as_of_date, 7 * p.weeks_ago + 6), date_sub(p.as_of_date, 7 * p.weeks_ago),
    round(coalesce(sum(u.data_mb), 0), 1), round(coalesce(sum(u.voice_minutes), 0), 1),
    CAST(coalesce(sum(u.sms_count), 0) AS BIGINT)
  FROM periods p
  LEFT JOIN {catalog}.gold.usage_daily u
    ON u.customer_key = p.customer_key
    AND u.usage_date BETWEEN date_sub(p.as_of_date, 7 * p.weeks_ago + 6) AND date_sub(p.as_of_date, 7 * p.weeks_ago)
  WHERE p.weeks_ago < least(greatest(weeks_back, 1), 12)
  GROUP BY p.as_of_date, p.weeks_ago
  ORDER BY p.weeks_ago;

CREATE OR REPLACE FUNCTION {catalog}.ai.list_at_risk_customers(
  segment_filter STRING DEFAULT NULL COMMENT 'consumer or small_business. Leave out for every segment',
  plan_filter STRING DEFAULT NULL COMMENT 'Plan code: MOB-25, MOB-45, MOB-65, NBN-50 or NBN-100. Leave out for every plan',
  max_rows INT DEFAULT 10 COMMENT 'How many customers to list, from 1 to 50'
)
RETURNS TABLE (
  customer_key BIGINT, segment STRING, plan_codes STRING, avg_monthly_spend_aud DECIMAL(12, 2),
  data_change_pct DOUBLE, late_payments_6m BIGINT, total_matching BIGINT
)
COMMENT 'Customers at high risk of leaving: mobile data use down more than 40 percent in 30 days and 2 or more late payments in 6 months. Highest monthly spend first. total_matching is the number of customers that match in total, even when fewer are listed; use it to answer how many. Returns no rows if none match.'
RETURN
  WITH matching AS (
    SELECT
      r.*,
      count(*) OVER () AS total_matching,
      row_number() OVER (ORDER BY r.avg_monthly_spend_aud DESC, r.customer_key) AS call_order
    FROM {catalog}.gold.customer_risk r
    WHERE r.risk_band = 'high'
      AND (lower(trim(coalesce(segment_filter, ''))) IN ('', 'null', 'none', 'all')
        OR r.segment = replace(lower(trim(segment_filter)), ' ', '_'))
      AND (lower(trim(coalesce(plan_filter, ''))) IN ('', 'null', 'none', 'all')
        OR array_contains(r.plan_codes, upper(trim(plan_filter))))
  )
  SELECT
    m.customer_key, m.segment, array_join(m.plan_codes, ', '), m.avg_monthly_spend_aud,
    m.data_change_pct, m.late_payments_6m, m.total_matching
  FROM matching m
  WHERE m.call_order <= least(greatest(max_rows, 1), 50)
  ORDER BY m.call_order;

CREATE OR REPLACE FUNCTION {catalog}.ai.get_call_notes(
  customer_id BIGINT COMMENT 'Customer number, for example 1234',
  max_notes INT DEFAULT 5 COMMENT 'How many notes to return, from 1 to 10'
)
RETURNS TABLE (
  note_id STRING, note_date DATE, channel STRING, redacted_note STRING, total_notes BIGINT
)
COMMENT 'What support agents wrote after contacts with one customer, newest first, with personal details removed. Use it to find out what a customer called about or complained about. total_notes is the number of notes about the customer in total, even when fewer are listed. Returns no rows if there are none.'
RETURN
  WITH numbered AS (
    SELECT
      n.*,
      count(*) OVER () AS total_notes,
      row_number() OVER (ORDER BY n.note_date DESC, n.note_id DESC) AS note_order
    FROM {catalog}.gold.call_notes n
    WHERE n.customer_key = customer_id
  )
  SELECT m.note_id, m.note_date, m.channel, m.redacted_note, m.total_notes
  FROM numbered m
  WHERE m.note_order <= least(greatest(max_notes, 1), 10)
  ORDER BY m.note_order;

-- The index only ranks: it returns note ids, and the text comes from gold.call_notes. AI Search does not apply
-- masks or row filters, but the join does, so a member of a filtered team never gets another state's note (ADR 008).
CREATE OR REPLACE FUNCTION {catalog}.ai.search_call_notes(
  search_text STRING COMMENT 'What to look for, in plain words, for example calls dropping at home',
  max_results INT DEFAULT 5 COMMENT 'How many notes to return, from 1 to 20'
)
RETURNS TABLE (
  note_id STRING, customer_key BIGINT, note_date DATE, channel STRING, redacted_note STRING, risk_band STRING
)
COMMENT 'Searches the call notes of all customers by meaning and returns the closest matches, best first, with the customer number and churn risk band. Personal details are removed. Use it for questions such as who complained about coverage. It always returns the closest notes, even if none is about the topic, so check that the text fits. It cannot count how many customers have a problem.'
RETURN
  WITH ranked AS (
    SELECT
      n.note_id, n.customer_key, n.note_date, n.channel, n.redacted_note, r.risk_band,
      row_number() OVER (ORDER BY h.search_score DESC, n.note_id) AS hit_order
    FROM vector_search(index => '{catalog}.ai.call_note_index', query_text => search_text, num_results => 100) h
    JOIN {catalog}.gold.call_notes n ON n.note_id = h.note_id
    JOIN {catalog}.gold.customer_risk r ON r.customer_key = n.customer_key
  )
  SELECT k.note_id, k.customer_key, k.note_date, k.channel, k.redacted_note, k.risk_band
  FROM ranked k
  WHERE k.hit_order <= least(greatest(max_results, 1), 20)
  ORDER BY k.hit_order;
