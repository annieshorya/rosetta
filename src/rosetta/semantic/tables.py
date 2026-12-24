"""DDL for the meta tables Phases 2, 3 and 5 write. Created by the setup job and, if missing, by each job."""

META_TABLES = {
    "column_profile": """
        CREATE TABLE IF NOT EXISTS {catalog}.meta.column_profile (
          run_id STRING, table_name STRING, column_name STRING, source_system STRING,
          inferred_type STRING, row_count BIGINT, null_pct DOUBLE, distinct_pct DOUBLE,
          min_len INT, max_len INT,
          top_patterns ARRAY<STRUCT<pattern: STRING, pct: DOUBLE>>,
          masked_samples ARRAY<STRING>,
          profiled_at TIMESTAMP)
        COMMENT 'One row per bronze source column per profiling run: statistics and value shapes, never raw values.'
    """,
    "mapping_proposals": """
        CREATE TABLE IF NOT EXISTS {catalog}.meta.mapping_proposals (
          run_id STRING, table_name STRING, column_name STRING,
          target STRING, target_raw STRING, description STRING, pii_category STRING,
          confidence DOUBLE, rationale STRING, problems ARRAY<STRING>,
          model STRING, prompt_version STRING, prompt STRING, response STRING,
          proposed_at TIMESTAMP)
        COMMENT 'LLM proposals per column per run, with the prompt and raw response. Applied only after a merged PR.'
    """,
    "proposal_eval": """
        CREATE TABLE IF NOT EXISTS {catalog}.meta.proposal_eval (
          run_id STRING, model STRING, prompt_version STRING,
          columns INT, mapping_correct INT, mapping_accuracy DOUBLE,
          pii_columns INT, pii_flagged INT, pii_recall DOUBLE,
          pii_category_correct INT, pii_category_accuracy DOUBLE,
          false_pii INT, pii_precision DOUBLE, low_confidence INT,
          details STRING, evaluated_at TIMESTAMP)
        COMMENT 'Raw LLM proposals scored against eval/mapping_answer_key.yaml, one row per proposal run.'
    """,
    "agent_eval": """
        CREATE TABLE IF NOT EXISTS {catalog}.meta.agent_eval (
          run_id STRING, mlflow_run_id STRING, model STRING, judge_model STRING, prompt_version STRING,
          questions INT, metrics MAP<STRING, DOUBLE>, scored MAP<STRING, INT>,
          risk_precision DOUBLE, risk_recall DOUBLE, evaluated_at TIMESTAMP)
        COMMENT 'One row per agent evaluation: average and coverage of each scorer and the risk rule against the truth.'
    """,
    "schema_drift": """
        CREATE TABLE IF NOT EXISTS {catalog}.meta.schema_drift (
          run_id STRING, table_name STRING, column_name STRING, kind STRING, detected_at TIMESTAMP)
        COMMENT 'Differences between bronze and the approved mappings, per check. Kind none: the check found nothing.'
    """,
    "audit_log": """
        CREATE TABLE IF NOT EXISTS {catalog}.meta.audit_log (
          audit_id STRING, action STRING, object STRING, before STRING, after STRING,
          pr STRING, git_sha STRING, actor STRING, run_id STRING, at TIMESTAMP)
        COMMENT 'Every proposal run, approval and metadata change applied to Unity Catalog.'
    """,
}


def ensure_meta_tables(spark, catalog: str) -> None:
    for ddl in META_TABLES.values():
        spark.sql(ddl.format(catalog=catalog))
