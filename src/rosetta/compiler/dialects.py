"""Translate Databricks SQL to Snowflake and BigQuery: sqlglot, plus the cases it gets wrong.

sqlglot passes a function it does not know straight through, which would only fail on the platform.
So `translate` checks every function in its output against a list of functions known to exist there,
and raises if one is missing. A new Databricks function in the pipeline therefore needs a rewrite here
or an entry in KNOWN_FUNCTIONS before the build passes.
"""

from __future__ import annotations

import re

import sqlglot
from sqlglot import exp

PLATFORMS = ("snowflake", "bigquery")

# Functions checked against each platform's documentation.
KNOWN_FUNCTIONS = {
    "snowflake": {
        "ARRAY_CONSTRUCT_COMPACT", "ARRAY_SORT", "ARRAY_TO_STRING", "ARRAY_UNIQUE_AGG", "CAST", "COALESCE", "CONCAT",
        "COUNT", "COUNT_IF", "CURRENT_TIMESTAMP", "DATEADD", "DATE_TRUNC", "DECIMAL", "FIRST_VALUE", "FLOOR", "IFF",
        "LOWER", "MAX", "MONTHS_BETWEEN", "NULLIF", "OBJECT_CONSTRUCT", "REGEXP_LIKE", "REGEXP_REPLACE",
        "REGEXP_SUBSTR", "ROUND", "ROW_NUMBER", "SUBSTRING", "SUM", "TO_JSON", "TO_TIMESTAMP_NTZ", "TRIM",
        "TRY_CAST", "TRY_TO_TIMESTAMP_NTZ", "UPPER",
    },
    "bigquery": {
        "ARRAY_AGG", "ARRAY_TO_STRING", "CAST", "COALESCE", "CONCAT", "COUNT", "COUNTIF", "CURRENT_TIMESTAMP",
        "DATE_DIFF", "DATE_SUB", "DATE_TRUNC", "EXTRACT", "FIRST_VALUE", "IF", "LAST_DAY", "LOWER", "MAX", "NULLIF",
        "REGEXP_CONTAINS", "REGEXP_EXTRACT", "REGEXP_REPLACE", "ROUND", "ROW_NUMBER", "SAFE.PARSE_TIMESTAMP",
        "SAFE_CAST", "SUBSTRING", "SUM", "TIMESTAMP_ADD", "TIMESTAMP_MILLIS", "TO_JSON_STRING", "TRIM", "UPPER",
    },
}  # fmt: skip
KEYWORDS = {"AND", "AS", "BY", "EXCEPT", "EXCLUDE", "FROM", "IN", "NOT", "ON", "OR", "OVER", "THEN", "WHEN", "WHERE"}

ISO = None  # try_to_timestamp without a format: the feeds send 2026-10-03T14:22:05Z
FORMATS = {
    "snowflake": {"yyyy-MM-dd": "YYYY-MM-DD", "dd/MM/yyyy": "DD/MM/YYYY", ISO: 'YYYY-MM-DD"T"HH24:MI:SS"Z"'},
    "bigquery": {"yyyy-MM-dd": "%Y-%m-%d", "dd/MM/yyyy": "%d/%m/%Y", ISO: "%Y-%m-%dT%H:%M:%SZ"},
}


class TranslationError(ValueError):
    """The compiler has no safe translation for something in the Databricks SQL."""


def _call(name: str, *args) -> exp.Expression:
    if "." in name:
        prefix, function = name.split(".")
        return exp.Dot(this=exp.Var(this=prefix), expression=exp.Anonymous(this=function, expressions=list(args)))
    return exp.Anonymous(this=name, expressions=list(args))


def _raw(sql: str, platform: str) -> exp.Expression:
    return sqlglot.parse_one(sql, read=platform)


def _interval(number: str, unit: str) -> exp.Interval:
    """INTERVAL 6 MONTH. BigQuery documents the number unquoted; sqlglot quotes it when it parses one."""
    return exp.Interval(this=exp.Literal.number(number), unit=exp.Var(this=unit))


def _whole_months(node: exp.MonthsBetween) -> exp.Expression:
    """floor(months_between(a, b)) for BigQuery, which has no MONTHS_BETWEEN.

    DATE_DIFF counts month boundaries, so take one off when the last month is not complete. As in
    Databricks, two month-ends count as whole months apart (31 January to 28 February is 1).
    """
    a, b = node.this.sql("bigquery"), node.expression.sql("bigquery")
    return _raw(
        f"DATE_DIFF({a}, {b}, MONTH) - IF(EXTRACT(DAY FROM {a}) < EXTRACT(DAY FROM {b}) "
        f"AND NOT ({a} = LAST_DAY({a}) AND {b} = LAST_DAY({b})), 1, 0)",
        "bigquery",
    )


def _add_months(node: exp.AddMonths, platform: str) -> exp.Expression:
    # Not Snowflake's ADD_MONTHS: it moves a month-end to a month-end (30 November - 6 months = 31 May),
    # while Databricks keeps the day (30 May). DATEADD keeps the day too.
    months = node.expression.sql(platform)
    if not re.fullmatch(r"-\d+", months):
        raise TranslationError(f"Only add_months with a literal negative number is supported: {months}")
    if platform == "snowflake":
        return _raw(f"DATEADD(MONTH, {months}, {node.this.sql(platform)})", platform)
    return _call("DATE_SUB", node.this, _interval(months[1:], "MONTH"))


def _date_sub(node: exp.TsOrDsAdd, platform: str) -> exp.Expression:
    days = node.expression
    if not (isinstance(days, exp.Mul) and days.expression.sql() == "-1" and isinstance(days.this, exp.Literal)):
        raise TranslationError(f"Only date_sub with a literal number of days is supported: {node.sql('databricks')}")
    if platform == "snowflake":
        return _raw(f"DATEADD(DAY, -{days.this}, {node.this.sql(platform)})", platform)
    return _call("DATE_SUB", node.this, _interval(str(days.this), "DAY"))


def _anonymous(node: exp.Anonymous, platform: str) -> exp.Expression:
    name, args = node.name.lower(), node.expressions
    if name == "try_to_timestamp":
        source = args[1].name if len(args) > 1 else ISO
        if source not in FORMATS[platform]:
            raise TranslationError(f"No {platform} equivalent for the timestamp format {source!r}")
        target = exp.Literal.string(FORMATS[platform][source])
        if platform == "snowflake":
            return _call("TRY_TO_TIMESTAMP_NTZ", args[0], target)
        return _call("SAFE.PARSE_TIMESTAMP", target, args[0])
    if name == "timestamp_millis":
        if platform == "snowflake":
            return _call("TO_TIMESTAMP_NTZ", args[0], exp.Literal.number(3))
        return _call("TIMESTAMP_MILLIS", args[0])
    return node


def _rewrite(node: exp.Expression, platform: str) -> exp.Expression:
    snowflake = platform == "snowflake"
    if isinstance(node, exp.Anonymous):
        return _anonymous(node, platform)
    if isinstance(node, exp.ConcatWs):
        # Databricks skips NULLs. Snowflake's CONCAT_WS returns NULL instead, and BigQuery has none.
        separator, *parts = node.expressions
        values = _call("ARRAY_CONSTRUCT_COMPACT", *parts) if snowflake else exp.Array(expressions=parts)
        return _call("ARRAY_TO_STRING", values, separator)
    if isinstance(node, exp.AddMonths):
        return _add_months(node, platform)
    if isinstance(node, exp.TsOrDsAdd):
        return _date_sub(node, platform)
    if isinstance(node, exp.JSONFormat) and isinstance(node.this, exp.Struct):
        if snowflake:
            return _call("TO_JSON", _call("OBJECT_CONSTRUCT", exp.Star()))
        table = node.find_ancestor(exp.Select).find(exp.Table)
        return _call("TO_JSON_STRING", exp.column(table.alias_or_name))
    if snowflake:
        return node

    # BigQuery only from here.
    if isinstance(node, exp.Floor) and isinstance(node.this, exp.MonthsBetween):
        return exp.Paren(this=_whole_months(node.this))
    if isinstance(node, exp.ArraySort) and isinstance(node.this, exp.ArrayUniqueAgg):
        column = node.this.this.sql("bigquery")
        return _raw(f"ARRAY_AGG(DISTINCT {column} IGNORE NULLS ORDER BY {column})", platform)
    if isinstance(node, exp.Cast) and isinstance(node.this, exp.TimestampTrunc):
        # In this pipeline date_trunc is always cast back to a date, and its argument is a date or timestamp.
        date = exp.cast(node.this.this.copy(), "DATE").sql("bigquery")
        return _raw(f"CAST(DATE_TRUNC({date}, {node.this.text('unit')}) AS DATE)", platform)
    if type(node) is exp.Cast and node.to.is_type("decimal") and node.to.expressions:
        # sqlglot drops the scale, and with it the rounding.
        scale = node.to.expressions[1].name if len(node.to.expressions) > 1 else "0"
        return _raw(f"ROUND(CAST({node.this.sql('bigquery')} AS NUMERIC), {scale})", platform)
    if isinstance(node, exp.Add) and isinstance(node.expression, exp.Interval):
        interval = node.expression
        unit = interval.text("unit").upper().removesuffix("S")
        return _call("TIMESTAMP_ADD", node.this, _interval(interval.this.name, unit))
    return node


def _transform(node: exp.Expression, platform: str) -> exp.Expression:
    """Children first, so a rewrite that renders its arguments sees them already translated."""
    for child in list(node.iter_expressions()):
        new = _transform(child, platform)
        if new is not child:
            child.replace(new)
    return _rewrite(node, platform)


def functions_in(sql: str) -> set[str]:
    without_strings = re.sub(r"'(?:[^'\\]|\\.|'')*'", "''", sql)
    return set(re.findall(r"\b((?:SAFE\.)?[A-Za-z_][A-Za-z0-9_]*)\(", without_strings))


def check_functions(sql: str, platform: str) -> None:
    unknown = {f for f in functions_in(sql) if f.upper() not in KNOWN_FUNCTIONS[platform]}
    if unknown:
        raise TranslationError(
            f"Not known to exist in {platform}: {', '.join(sorted(unknown))}. "
            "Add a rewrite in rosetta/compiler/dialects.py, or add it to KNOWN_FUNCTIONS after checking the docs."
        )


def translate(sql: str, platform: str) -> str:
    """One Databricks SELECT (or expression) as formatted SQL for the platform."""
    tree = _transform(sqlglot.parse_one(sql, read="databricks"), platform)
    options = {"dialect": platform, "pretty": True, "unsupported_level": sqlglot.ErrorLevel.RAISE}
    try:
        plain = tree.sql(**options, comments=False)
        result = tree.sql(**options)
    except sqlglot.errors.UnsupportedError as err:
        raise TranslationError(f"sqlglot cannot translate this to {platform}: {err}") from err
    check_functions(plain, platform)
    sqlglot.parse_one(result, read=platform)
    return result
