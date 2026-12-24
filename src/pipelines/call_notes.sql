-- Call notes, bronze to gold (Phase 6). Databricks only: AI Search has no equivalent in the Phase 4 targets,
-- so this file is not part of what the compiler translates.
--
-- The text as typed stays in bronze and silver, tagged as personal data and hidden from everyone but the
-- approved readers. Gold, the search index and the agent only ever get redacted_note.

CREATE OR REFRESH STREAMING TABLE bronze.call_notes_raw
COMMENT 'Notes support agents typed after a customer contact, exactly as delivered (JSON lines). All columns are strings.'
TBLPROPERTIES ('quality' = 'bronze')
AS SELECT
  *,
  _metadata.file_path AS _source_file,
  current_timestamp() AS _ingested_at
FROM STREAM read_files(
  '${landing_path}/call_notes/',
  format => 'json',
  inferColumnTypes => false
);

-- The patterns are the ones in src/rosetta/normalise.py (redact_note). A name or address can only be found by
-- knowing whose note it is, so a note about an unknown customer gets no redacted text at all.
-- Not covered: other people mentioned in a note, such as a partner's name.
CREATE OR REFRESH MATERIALIZED VIEW silver.call_note
COMMENT 'One row per call note, linked to its customer, with the text as typed and a redacted copy.'
TBLPROPERTIES ('quality' = 'silver')
AS
WITH parsed AS (
  SELECT
    trim(note_no)                                                                 AS note_id,
    try_cast(nullif(regexp_extract(trim(cust_ref), '([0-9]+)$', 1), '') AS BIGINT) AS customer_key,
    CASE
      WHEN trim(logged_at) RLIKE '^[0-9]+$' THEN timestamp_millis(try_cast(trim(logged_at) AS BIGINT))
      ELSE try_to_timestamp(trim(logged_at))
    END                                                                           AS logged_at,
    lower(trim(channel))                                                          AS channel,
    trim(note)                                                                    AS note_text,
    _source_file,
    _ingested_at
  FROM bronze.call_notes_raw
),
patterns_removed AS (
  SELECT
    *,
    regexp_replace(
      regexp_replace(
        regexp_replace(note_text, r'[\w.+-]+@[\w-]+(?:\.[\w-]+)*', '[email]'),
        r'(?<![\w.])(?:\+?61[ -]?|0)4\d{2}[ -]?\d{3}[ -]?\d{3}(?!\d)', '[phone]'),
      r'\b\d{1,2}/\d{1,2}/\d{4}\b', '[date]') AS text_1
  FROM parsed
)
SELECT
  p.note_id,
  p.customer_key,
  p.logged_at,
  p.channel,
  p.note_text,
  -- \Q...\E reads the value as plain text, whatever characters it has. A NULL name or address gives NULL.
  regexp_replace(
    regexp_replace(p.text_1, concat(r'(?i)\b\Q', nullif(c.address_line, ''), r'\E\b'), '[address]'),
    concat(
      r'(?i)\b(?:\Q', nullif(c.first_name, ''), r'\E\s+\Q', nullif(c.last_name, ''),
      r'\E|\Q', nullif(c.first_name, ''), r'\E|\Q', nullif(c.last_name, ''), r'\E)\b'),
    '[name]') AS redacted_note,
  p._source_file,
  p._ingested_at
FROM patterns_removed p
LEFT JOIN silver.customer c ON c.customer_key = p.customer_key;

CREATE OR REFRESH MATERIALIZED VIEW gold.call_notes
COMMENT 'Call notes with personal details removed, one row per note. The agent and AI Search read this table.'
TBLPROPERTIES ('quality' = 'gold')
AS SELECT
  n.note_id,
  n.customer_key,
  c.state,
  CAST(n.logged_at AS DATE) AS note_date,
  n.channel,
  n.redacted_note
FROM silver.call_note n
JOIN silver.customer c ON c.customer_key = n.customer_key;
