"""Run the real gold SQL and agent functions on a laptop, in DuckDB.

Silver is built from the generated feeds with rosetta.normalise (the Python mirror of the silver SQL).
gold.sql and tools.sql are then translated from Databricks SQL by sqlglot and executed, so the logic
that ships is the logic that is tested. It does not prove that Databricks accepts the syntax: only the
create_agent_tools job on a workspace does that.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path

import duckdb
import sqlglot

from rosetta import normalise as n
from rosetta.agent.tools import parse_functions

ROOT = Path(__file__).resolve().parents[1]
MATERIALIZED_VIEW = re.compile(
    r"CREATE OR REFRESH MATERIALIZED VIEW (gold\.\w+)\s+COMMENT '[^']*'\s+TBLPROPERTIES \([^)]*\)\s+AS\b(.*?);",
    re.DOTALL,
)


VECTOR_SEARCH = re.compile(r"vector_search\(index => '[^']+', query_text => (\w+), num_results => 100\)")


def to_duckdb(sql: str) -> str:
    return sqlglot.transpile(sql, read="databricks", write="duckdb")[0]


def _silver(feeds: dict[str, list[dict]]) -> dict[str, tuple[str, list[tuple]]]:
    """Rows that pass the drop rules, with the columns gold.sql reads."""
    customers: dict[tuple, tuple] = {}
    for r in feeds["crm_customers"]:
        key, signup = n.customer_key(r["cust_id"]), n.parse_date(r["signup_date"])
        if key is None or (signup and signup.year >= 2030):
            continue
        person = (n.email(r["email"]), n.parse_date(r["dob"]))
        if person not in customers or key < customers[person][0]:
            customers[person] = (
                key, r["first_name"], r["last_name"], person[0], n.e164_au(r["mobile"]), person[1], r["state"],
                n.segment(r["segment"]), n.status(r["status"]), signup,
            )

    services, by_msisdn = {}, {}
    for r in feeds["billing_accounts"]:
        plan, msisdn = r["plan_code"].upper(), n.e164_au(r["msisdn"])
        row = (
            r["account_no"], n.customer_key(r["client_ref"]), plan,
            "mobile" if plan.startswith("MOB-") else "broadband", msisdn, n.account_status(r["acct_status"]),
        )
        services[r["account_no"]] = row
        if msisdn:
            by_msisdn[msisdn] = row

    invoices = []
    for r in feeds["billing_invoices"]:
        service = services.get(r["account_no"])
        if r["invoice_no"] and r["amount_cents"] >= 0 and service:
            invoices.append((
                r["invoice_no"], r["account_no"], service[1], r["amount_cents"] / 100, n.parse_date(r["issue_date"]),
                n.parse_date(r["due_date"]), n.parse_date(r["paid_date"]), n.is_paid(r["paid_flag"]),
            ))

    events = []
    for r in feeds["usage_events"]:
        ts, quantity = n.parse_timestamp(r["event_ts"]), n.quantity_in_standard_unit(r["quantity"], r["unit"])
        if ts is None or ts.year >= 2030 or quantity < 0:
            continue
        service = by_msisdn[n.e164_au(r["msisdn"])]
        event_ts = ts.strftime("%Y-%m-%d %H:%M:%S")
        events.append((service[0], service[1], event_ts, n.event_type(r["event_type"]), quantity))

    return {
        "customer": (
            "customer_key BIGINT, first_name TEXT, last_name TEXT, email TEXT, mobile TEXT, date_of_birth DATE, "
            "state TEXT, segment TEXT, status TEXT, signup_date DATE",
            list(customers.values()),
        ),
        "service": (
            "service_key BIGINT, customer_key BIGINT, plan_code TEXT, service_type TEXT, msisdn TEXT, status TEXT",
            list(services.values()),
        ),
        "invoice": (
            "invoice_id TEXT, service_key BIGINT, customer_key BIGINT, amount_aud DECIMAL(12, 2), issue_date DATE, "
            "due_date DATE, paid_date DATE, is_paid BOOLEAN",
            invoices,
        ),
        "usage_event": (
            "service_key BIGINT, customer_key BIGINT, event_ts TIMESTAMP, event_type TEXT, quantity DOUBLE",
            events,
        ),
    }


class LocalWarehouse:
    def __init__(self, feeds: dict[str, list[dict]], folder: Path) -> None:
        self.db = duckdb.connect()
        self.folder = folder
        self.db.execute("CREATE SCHEMA silver; CREATE SCHEMA gold; CREATE SCHEMA ai")
        for table, (columns, rows) in _silver(feeds).items():
            path = folder / f"{table}.csv"
            with open(path, "w", newline="", encoding="utf-8") as handle:
                csv.writer(handle).writerows(rows)
            self.db.execute(f"CREATE TABLE silver.{table} ({columns})")
            self.db.execute(f"COPY silver.{table} FROM '{path.as_posix()}' (HEADER false)")
        gold = (ROOT / "src" / "pipelines" / "gold.sql").read_text(encoding="utf-8")
        self.gold_tables = []
        for name, body in MATERIALIZED_VIEW.findall(gold):
            self.db.execute(f"CREATE TABLE {name} AS {to_duckdb(body)}")
            self.gold_tables.append(name)
        self._call_notes(feeds)
        self.functions = {
            f.name: f for f in parse_functions((ROOT / "src" / "agent" / "tools.sql").read_text(encoding="utf-8"))
        }
        for f in self.functions.values():
            params = ", ".join(p.name + (f" := {p.default}" if p.default else "") for p in f.params)
            body = to_duckdb(VECTOR_SEARCH.sub(r"ai.word_search(\1)", f.body.replace("{catalog}.", "")))
            self.db.execute(f"CREATE MACRO ai.{f.name}({params}) AS TABLE {body}")

    def _call_notes(self, feeds: dict[str, list[dict]]) -> None:
        """gold.call_notes, redacted by the Python mirror, and a simple word count in place of AI Search."""
        found = self.db.execute("SELECT customer_key, first_name, last_name, state FROM silver.customer").fetchall()
        people = {key: (first, last, state) for key, first, last, state in found}
        address = {n.customer_key(r["cust_id"]): r["address_line"] for r in reversed(feeds["crm_customers"])}
        path = self.folder / "call_notes.csv"
        with open(path, "w", newline="", encoding="utf-8") as handle:
            for r in feeds["call_notes"]:
                key = n.customer_key(r["cust_ref"])
                first, last, state = people[key]
                day = n.parse_timestamp(r["logged_at"]).date()
                note = n.redact_note(r["note"], first, last, address[key])
                csv.writer(handle).writerow((r["note_no"], key, state, day, r["channel"], note))
        self.db.execute(
            "CREATE TABLE gold.call_notes "
            "(note_id TEXT, customer_key BIGINT, state TEXT, note_date DATE, channel TEXT, redacted_note TEXT)"
        )
        self.db.execute(f"COPY gold.call_notes FROM '{path.as_posix()}' (HEADER false)")
        self.db.execute(
            "CREATE MACRO ai.word_search(words) AS TABLE SELECT note_id, len(list_filter("
            "string_split(lower(words), ' '), lambda w: contains(lower(redacted_note), w))) AS search_score "
            "FROM gold.call_notes ORDER BY search_score DESC, note_id LIMIT 100"
        )

    def query(self, sql: str) -> list[tuple]:
        """Rows of a Databricks SQL query."""
        return self.db.execute(to_duckdb(sql)).fetchall()

    def columns(self, table: str) -> list[str]:
        return [d[0] for d in self.db.execute(f"SELECT * FROM {table} LIMIT 0").description]

    def call(self, function: str, **arguments) -> list[dict]:
        """Call an agent function the way Unity Catalog does: named arguments, defaults for the rest."""
        f = self.functions[function]
        required = [arguments.pop(p.name) for p in f.params if p.default is None]
        parts = ["?"] * len(required) + [f"{name} := ${i}" for i, name in enumerate(arguments, len(required) + 1)]
        parts[: len(required)] = [f"${i}" for i in range(1, len(required) + 1)]
        rows = self.db.execute(
            f"SELECT * FROM ai.{function}({', '.join(parts)})", [*required, *arguments.values()]
        ).fetchall()
        return [dict(zip(f.columns, row, strict=True)) for row in rows]
