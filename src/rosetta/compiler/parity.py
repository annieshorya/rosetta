"""The parity test: the same questions asked on every platform must get the same answers.

Each metric is one Databricks SQL query that returns (key, value). It is compiled for the other platforms
like the pipeline itself. Counts and amounts must match exactly. Sums of floating-point usage may differ in
the last digits, because each engine adds the rows in a different order, so those allow a tiny difference.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import sqlglot
from sqlglot import exp

from rosetta.compiler import dialects

RELATIVE_TOLERANCE = 1e-9


@dataclass(frozen=True)
class Metric:
    name: str
    title: str
    sql: str  # Databricks SQL returning key, value
    exact: bool = True


METRICS = (
    Metric("customers", "Customers", "SELECT 'all' AS k, count(*) AS v FROM silver.customer"),
    Metric(
        "revenue_by_month", "Revenue by month (AUD)",
        "SELECT CAST(revenue_month AS STRING) AS k, sum(revenue_aud) AS v FROM gold.monthly_revenue GROUP BY 1",
    ),
    Metric(
        "data_mb_by_month", "Mobile data by month (MB)",
        "SELECT CAST(CAST(date_trunc('MONTH', event_ts) AS DATE) AS STRING) AS k, sum(quantity) AS v "
        "FROM silver.usage_event WHERE event_type = 'DATA' GROUP BY 1",
        exact=False,
    ),
    Metric(
        "quarantine_by_rule", "Quarantined rows by failed rules",
        "SELECT concat(entity, ':', failed_rules) AS k, count(*) AS v FROM silver.quarantine GROUP BY 1",
    ),
    Metric(
        "services_per_customer", "Customers by number of services",
        "SELECT CAST(service_count AS STRING) AS k, count(*) AS v FROM gold.customer_360 GROUP BY 1",
    ),
    Metric(
        "late_payments", "Customers by late payments in 6 months",
        "SELECT CAST(late_payments_6m AS STRING) AS k, count(*) AS v FROM gold.customer_360 GROUP BY 1",
    ),
    Metric(
        "billed_6m", "Billed in the last 6 months (AUD)",
        "SELECT 'all' AS k, sum(billed_6m_aud) AS v FROM gold.customer_360",
    ),
    Metric(
        "tenure_months", "Total customer tenure (months)",
        "SELECT 'all' AS k, sum(tenure_months) AS v FROM gold.customer_360",
    ),
    Metric(
        "payment_status", "Invoices by payment status",
        "SELECT payment_status AS k, count(*) AS v FROM gold.invoice_history GROUP BY 1",
    ),
    Metric(
        "risk_band", "Customers by churn risk",
        "SELECT risk_band AS k, count(*) AS v FROM gold.customer_risk GROUP BY 1",
    ),
)  # fmt: skip


def for_databricks(sql: str, catalog: str) -> str:
    tree = sqlglot.parse_one(sql, read="databricks")
    for table in tree.find_all(exp.Table):
        table.set("catalog", exp.to_identifier(catalog))
    return tree.sql("databricks")


def _plain(value) -> int | float | str:
    """A JSON-safe value. Exact decimals stay text, so nothing is lost on the way to the file."""
    if isinstance(value, Decimal):
        return str(value.normalize() if value else Decimal(0))
    return value


def as_mapping(rows) -> dict:
    return {str(key): _plain(value) for key, value in sorted(rows, key=lambda r: str(r[0]))}


def measure(platform) -> dict[str, dict]:
    """Every metric on Snowflake or BigQuery."""
    return {m.name: as_mapping(platform.execute(dialects.translate(m.sql, platform.name))) for m in METRICS}


def measure_databricks(catalog: str = "rosetta", profile: str | None = None) -> dict[str, dict]:
    from rosetta.semantic.warehouse import query

    # One statement, because each call to the SQL API waits for the warehouse again.
    union = " UNION ALL ".join(
        f"SELECT '{m.name}' AS metric, k, CAST(v AS STRING) AS v FROM ({for_databricks(m.sql, catalog)})"
        for m in METRICS
    )
    rows = query(union, profile)
    return {m.name: as_mapping((r["k"], r["v"]) for r in rows if r["metric"] == m.name) for m in METRICS}


def same(a, b, exact: bool) -> bool:
    if a is None or b is None:
        return a is b
    x, y = Decimal(str(a)), Decimal(str(b))
    if exact:
        return x == y
    return abs(x - y) <= Decimal(str(RELATIVE_TOLERANCE)) * max(abs(x), abs(y))


def differences(results: dict[str, dict[str, dict]], reference: str = "databricks") -> list[str]:
    """Every value that differs from the reference platform, in words. Empty means parity."""
    if reference not in results:
        raise ValueError(f"No results for {reference} to compare with")
    found = []
    for platform in sorted(set(results) - {reference}):
        for metric in METRICS:
            if metric.name not in results[reference] or metric.name not in results[platform]:
                found.append(f"{metric.name}: not measured on both {reference} and {platform}")
                continue
            want, got = results[reference][metric.name], results[platform][metric.name]
            if not want:
                found.append(f"{metric.name}: {reference} returned no rows")
            for key in sorted(set(want) | set(got)):
                if key not in want or key not in got or not same(want[key], got[key], metric.exact):
                    found.append(
                        f"{metric.name} [{key}]: {reference} {want.get(key, 'missing')}, "
                        f"{platform} {got.get(key, 'missing')}"
                    )
    return found


def save(folder: Path, platform: str, metrics: dict[str, dict]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{platform}.json"
    path.write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def read(folder: Path) -> dict[str, dict[str, dict]]:
    return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))}
