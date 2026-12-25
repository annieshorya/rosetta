"""Connect to Snowflake and BigQuery, load the generated files, and run the compiled SQL.

Settings come from environment variables, never from the repository:

    Snowflake  SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER, and SNOWFLAKE_PRIVATE_KEY_PATH (a .p8 key file) or
               SNOWFLAKE_PRIVATE_KEY (its contents, for CI). Without a key, a browser window opens to sign in.
               Optional: SNOWFLAKE_ROLE, SNOWFLAKE_WAREHOUSE, SNOWFLAKE_DATABASE,
               SNOWFLAKE_PRIVATE_KEY_PASSPHRASE.
    BigQuery   BIGQUERY_PROJECT, and Google application default credentials.
               Optional: BIGQUERY_LOCATION.
"""

from __future__ import annotations

import csv
import io
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from rosetta.compiler import render
from rosetta.generator.writer import PORTABLE_FEEDS
from rosetta.semantic.model import SemanticModel

LAYERS = ("bronze", "silver", "gold")


def setting(name: str, default: str | None = None) -> str:
    value = os.environ.get(name) or default
    if not value:
        raise SystemExit(f"Set the {name} environment variable first (see src/rosetta/compiler/platforms.py).")
    return value


def feed_files(landing: Path, feed) -> list[Path]:
    files = sorted((landing / feed.folder).glob(f"{feed.file_prefix}_batch_*.{feed.fmt}"))
    if not files:
        raise SystemExit(f"No {feed.name} files under {landing}. Run: python -m rosetta.generator --out {landing}")
    return files


# ------------------------------------------------------------------------------- Snowflake -----


def _private_key(pem: bytes, passphrase: str | None) -> bytes:
    from cryptography.hazmat.primitives import serialization

    key = serialization.load_pem_private_key(pem, password=passphrase.encode() if passphrase else None)
    return key.private_bytes(
        serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


def snowflake_connection():
    import snowflake.connector

    options = {
        "account": setting("SNOWFLAKE_ACCOUNT"),
        "user": setting("SNOWFLAKE_USER"),
        "role": setting("SNOWFLAKE_ROLE", "SYSADMIN"),
        "session_parameters": {"TIMEZONE": "UTC", "QUERY_TAG": "rosetta"},
    }
    pem = os.environ.get("SNOWFLAKE_PRIVATE_KEY", "").encode()
    path = os.environ.get("SNOWFLAKE_PRIVATE_KEY_PATH")
    if path and not pem:
        pem = Path(path).expanduser().read_bytes()
    if pem:
        options["private_key"] = _private_key(pem, os.environ.get("SNOWFLAKE_PRIVATE_KEY_PASSPHRASE"))
    else:
        options["authenticator"] = "externalbrowser"
    return snowflake.connector.connect(**options)


class Snowflake:
    name = "snowflake"

    def __init__(self, connection=None, database: str | None = None, warehouse: str | None = None) -> None:
        self.connection = connection or snowflake_connection()
        self.database = database or setting("SNOWFLAKE_DATABASE", "ROSETTA")
        self.warehouse = warehouse or setting("SNOWFLAKE_WAREHOUSE", "ROSETTA_WH")

    def execute(self, sql: str) -> list[tuple]:
        with self.connection.cursor() as cursor:
            cursor.execute(sql)
            return cursor.fetchall()

    def use(self) -> None:
        self.execute(f"USE WAREHOUSE {self.warehouse}")
        self.execute(f"USE DATABASE {self.database}")

    def prepare(self) -> None:
        """An extra-small warehouse that stops after a minute idle, and a database of its own."""
        self.execute(
            f"CREATE WAREHOUSE IF NOT EXISTS {self.warehouse} WAREHOUSE_SIZE = 'XSMALL' "
            "AUTO_SUSPEND = 60 AUTO_RESUME = TRUE INITIALLY_SUSPENDED = TRUE"
        )
        self.execute(f"CREATE DATABASE IF NOT EXISTS {self.database}")
        self.use()
        for layer in LAYERS:
            self.execute(f"CREATE SCHEMA IF NOT EXISTS {layer}")

    def load_bronze(self, landing: Path, model: SemanticModel) -> None:
        for statement in render.bronze(self.name, model):
            self.execute(statement)
        self.execute(f"CREATE STAGE IF NOT EXISTS {render.STAGE}")
        self.execute(f"REMOVE @{render.STAGE}")  # files of an earlier seed or size must not be loaded again
        for feed in PORTABLE_FEEDS:
            for path in feed_files(landing, feed):
                source = f"file://{path.resolve().as_posix()}"
                self.execute(f"PUT '{source}' @{render.STAGE}/{feed.folder}/ OVERWRITE = TRUE")
        for statement in render.snowflake_copy(model):
            self.execute(statement)


# ------------------------------------------------------------------------------- BigQuery ------


def as_text_rows(path: Path, fmt: str, source: str, ingested_at: str) -> bytes:
    """The file's rows as JSON lines with every value as text, plus the two technical columns.

    BigQuery load jobs from a laptop cannot record the file name, and would convert the numbers.
    parse_int and parse_float keep each number exactly as it is written in the file.
    """
    text = path.read_text(encoding="utf-8")
    if fmt == "csv":
        rows = [{k: v or None for k, v in row.items()} for row in csv.DictReader(io.StringIO(text))]
    else:
        rows = [json.loads(line, parse_int=str, parse_float=str) for line in text.splitlines()]
    out = io.StringIO()
    for row in rows:
        values = {k: str(v).lower() if isinstance(v, bool) else v for k, v in row.items() if v is not None}
        out.write(json.dumps({**values, "_source_file": source, "_ingested_at": ingested_at}) + "\n")
    return out.getvalue().encode("utf-8")


class BigQuery:
    name = "bigquery"

    def __init__(self, client=None) -> None:
        if client is None:
            from google.cloud import bigquery

            client = bigquery.Client(
                project=setting("BIGQUERY_PROJECT"), location=setting("BIGQUERY_LOCATION", "US")
            )
        self.client = client

    def execute(self, sql: str) -> list[tuple]:
        return [tuple(row.values()) for row in self.client.query(sql).result()]

    def use(self) -> None:
        """Nothing to select: the project comes from the client."""

    def prepare(self) -> None:
        for layer in LAYERS:
            self.client.create_dataset(layer, exists_ok=True)

    def load_bronze(self, landing: Path, model: SemanticModel) -> None:
        from google.cloud import bigquery

        for statement in render.bronze(self.name, model):
            self.execute(statement)
        config = bigquery.LoadJobConfig(
            source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
            write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
        )
        now = datetime.now(timezone.utc).isoformat()
        jobs = []
        for feed in PORTABLE_FEEDS:
            target = f"{self.client.project}.bronze.{feed.name}_raw"
            for path in feed_files(landing, feed):
                data = as_text_rows(path, feed.fmt, f"{feed.folder}/{path.name}", now)
                jobs.append(self.client.load_table_from_file(io.BytesIO(data), target, job_config=config))
        for job in jobs:
            job.result()


def connect(name: str):
    return {"snowflake": Snowflake, "bigquery": BigQuery}[name]()
