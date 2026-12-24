-- The two functions behind every mask and row filter (Phase 5, ADR 007).
--
-- {catalog} is filled in by src/notebooks/protect_data.py. The policies that use these functions are built
-- by src/rosetta/semantic/protect.py from semantic/access.yaml. The functions do not check who is asking:
-- the policy decides that, so there is one place to read for "who" and one for "what they see instead".

CREATE OR REPLACE FUNCTION {catalog}.governance.mask_pii(value STRING, category STRING)
RETURNS STRING
COMMENT 'Masked form of a personal value. Keeps an email provider, the last 3 digits of a phone number and a year of birth; everything else is hidden.'
RETURN
CASE
  WHEN value IS NULL THEN NULL
  WHEN category IN ('name', 'address') THEN '***'
  -- An address without exactly one @ is hidden completely, so a typing mistake cannot reveal the name in it.
  WHEN category = 'email' AND value RLIKE '^[^@]+@[^@]+$' THEN concat('***@', lower(trim(split_part(value, '@', 2))))
  WHEN category = 'email' THEN '***'
  WHEN category = 'phone' AND length(regexp_replace(value, '[^0-9]', '')) >= 9
    THEN concat('*** *** ', right(regexp_replace(value, '[^0-9]', ''), 3))
  WHEN category = 'phone' THEN '***'
  -- Bronze holds text in two formats and silver a DATE; the four-digit year is in all of them.
  WHEN category = 'dob' AND value RLIKE '[0-9]{4}' THEN concat(regexp_extract(value, '([0-9]{4})', 1), '-01-01')
  -- dob without a year, multiple, unreviewed, and any category added later
  ELSE NULL
END;

CREATE OR REPLACE FUNCTION {catalog}.governance.row_matches(value STRING, allowed STRING)
RETURNS BOOLEAN
COMMENT 'True if a row belongs to the one scope value a team may see. A missing value never matches.'
RETURN
coalesce(upper(trim(value)) = upper(allowed), false);
