"""Run the compiled Snowflake and BigQuery SQL on a laptop, in DuckDB.

Snowflake goes through fakesnow, an emulator behind the real Python connector. BigQuery SQL is translated
to DuckDB by sqlglot. This checks that the compiled logic gives the right answers. It does not prove that
the real platform accepts the syntax, and it does not run Snowflake's PUT and COPY INTO, which fakesnow only
partly supports: only a deploy does that.
"""

from __future__ import annotations

import contextlib
import json
import re
from pathlib import Path

import duckdb
import fakesnow
import sqlglot

from rosetta.compiler import platforms, render
from rosetta.generator.writer import PORTABLE_FEEDS

LOADED_AT = "2026-12-01 00:00:00"


def write_bronze_rows(landing: Path, feed, folder: Path) -> Path:
    """Every file of a feed as one JSON lines file, in the form BigQuery is sent."""
    out = folder / f"{feed.name}.jsonl"
    out.write_bytes(
        b"".join(
            platforms.as_text_rows(path, feed.fmt, f"{feed.folder}/{path.name}", LOADED_AT)
            for path in platforms.feed_files(landing, feed)
        )
    )
    return out


def column_types(model, feed, timestamp: str) -> str:
    names = [*render.bronze_columns(model)[f"bronze.{feed.name}_raw"], "_source_file"]
    return json.dumps({**{c: "VARCHAR" for c in names}, "_ingested_at": timestamp}).replace('"', "'")


class LocalSnowflake(platforms.Snowflake):
    folder: Path
    not_emulated = re.compile(r"CREATE WAREHOUSE|USE WAREHOUSE|ALTER TABLE \S+ MODIFY")

    def execute(self, sql: str) -> list[tuple]:
        # Snowflake's documentation recommends quoting literal letters in a format; fakesnow cannot read that.
        sql = sql.replace('"T"', "T").replace('"Z"', "Z")
        return [] if self.not_emulated.match(sql) else super().execute(sql)

    def load_bronze(self, landing: Path, model) -> None:
        for statement in render.bronze(self.name, model):
            self.execute(statement)
        for feed in PORTABLE_FEEDS:
            path = write_bronze_rows(landing, feed, self.folder)
            columns = column_types(model, feed, "TIMESTAMP")
            self.connection._duck_conn.execute(  # an INSERT through the emulator takes seconds per thousand rows
                f"INSERT INTO {self.database}.BRONZE.{feed.name}_raw BY NAME SELECT * FROM "
                f"read_json('{path.as_posix()}', format = 'newline_delimited', columns = {columns})"
            )


@contextlib.contextmanager
def snowflake(folder: Path):
    with fakesnow.patch():
        import snowflake.connector

        platform = LocalSnowflake(snowflake.connector.connect(), database="ROSETTA", warehouse="ROSETTA_WH")
        platform.folder = folder
        yield platform


class LocalBigQuery(platforms.BigQuery):
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.db = duckdb.connect()
        self.db.execute("SET TimeZone = 'UTC'")
        self.db.execute("CREATE MACRO safe_parse(format, x) AS try_strptime(x, format)::TIMESTAMPTZ")

    def execute(self, sql: str) -> list[tuple]:
        if re.match(r"ALTER TABLE \S+\n  ALTER COLUMN", sql):
            return []
        sql = sql.replace("SAFE.PARSE_TIMESTAMP(", "safe_parse(")
        return self.db.execute(sqlglot.transpile(sql, read="bigquery", write="duckdb")[0]).fetchall()

    def prepare(self) -> None:
        for layer in platforms.LAYERS:
            self.db.execute(f"CREATE SCHEMA {layer}")

    def load_bronze(self, landing: Path, model) -> None:
        for statement in render.bronze(self.name, model):
            self.execute(statement)
        for feed in PORTABLE_FEEDS:
            path = write_bronze_rows(landing, feed, self.folder)
            columns = column_types(model, feed, "TIMESTAMPTZ")
            self.db.execute(
                f"INSERT INTO bronze.{feed.name}_raw BY NAME SELECT * FROM "
                f"read_json('{path.as_posix()}', format = 'newline_delimited', columns = {columns})"
            )
