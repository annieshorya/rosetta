-- One structured proposal per profiled column, from a workspace-hosted model (Databricks AI Functions).
--
-- {endpoint} and {response_format} are filled in by src/notebooks/propose_mappings.py, which also
-- builds proposal_requests: one row per column with a prompt made from the column's profile.
-- Prompts hold shapes and statistics only, never raw values.
-- Temperature 0, so the same profile gives the same answer as far as the model allows.
SELECT
  run_id,
  table_name,
  column_name,
  prompt,
  ai_query(
    '{endpoint}',
    prompt,
    modelParameters => named_struct('temperature', 0.0, 'max_tokens', 400),
    responseFormat => '{response_format}'
  ) AS response
FROM proposal_requests
