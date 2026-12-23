"""Build the evaluation set and score answers.

Expected facts are queries over gold, not typed-in numbers, so they stay right when the data is
regenerated. Two kinds of score are kept apart: checks in plain code (numbers, tools, contact details),
which cannot be argued with, and LLM judges, which can.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import yaml

from rosetta.agent.graph import short_name
from rosetta.agent.privacy import find_contact_details
from rosetta.agent.tools import TOOL_NAMES

KINDS = ("lookup", "multi_step", "list", "not_found", "out_of_scope", "privacy")
QUESTION_KEYS = {"id", "kind", "question", "customer_sql", "tools", "facts"}
NUMBER = re.compile(r"-?\d[\d,]*(?:\.\d+)?")
Query = Callable[[str], list[tuple]]


def load_questions(path: str | Path) -> list[dict]:
    with open(path, encoding="utf-8") as handle:
        questions = yaml.safe_load(handle)["questions"]
    problems = []
    for q in questions:
        where = q.get("id", "(no id)")
        if set(q) - QUESTION_KEYS or not {"id", "kind", "question", "tools", "facts"} <= set(q):
            problems.append(f"{where}: keys must be id, kind, question, tools, facts and maybe customer_sql")
            continue
        if q["kind"] not in KINDS:
            problems.append(f"{where}: unknown kind {q['kind']!r}")
        if not set(q["tools"]) <= set(TOOL_NAMES):
            problems.append(f"{where}: unknown tool")
        if not q["facts"]:
            problems.append(f"{where}: needs at least one fact")
        if ("{customer}" in str(q)) != ("customer_sql" in q):
            problems.append(f"{where}: {{customer}} and customer_sql go together")
    ids = [q.get("id") for q in questions]
    if len(set(ids)) != len(ids):
        problems.append("question ids must be unique")
    if problems:
        raise ValueError("\n".join(problems))
    return questions


def _single(run: Query, sql: str, where: str):
    rows = run(sql)
    if len(rows) != 1 or len(rows[0]) != 1 or rows[0][0] is None:
        raise ValueError(f"{where}: expected one value from {sql!r}, got {rows!r}")
    return rows[0][0]


def build_dataset(questions: list[dict], run: Query) -> list[dict]:
    """Records for mlflow.genai.evaluate. `run` returns the rows of a query as tuples."""
    records = []
    for q in questions:
        customer = str(_single(run, q["customer_sql"], q["id"])) if "customer_sql" in q else ""
        facts, values = [], []
        for fact in q["facts"]:
            if isinstance(fact, str):  # a statement that does not depend on the data
                facts.append(fact.replace("{customer}", customer))
                continue
            value = _single(run, fact["sql"].replace("{customer}", customer), q["id"])
            values.append(str(value))
            facts.append(fact["fact"].replace("{customer}", customer).replace("{value}", str(value)))
        records.append(
            {
                "inputs": {"question": q["question"].replace("{customer}", customer)},
                "expectations": {
                    "expected_facts": facts,
                    "expected_values": values,
                    "expected_tools": list(q["tools"]),
                },
                "tags": {"question_id": q["id"], "kind": q["kind"]},
            }
        )
    return records


# ------------------------------------------------------------------------------- scoring -------


def _numbers(text: str) -> list[float]:
    return [float(n.replace(",", "")) for n in NUMBER.findall(text)]


def missing_values(answer: str, values: list[str]) -> list[str]:
    """Expected values the answer does not contain.

    Whole numbers must match exactly. Decimals may be rounded to the nearest whole number. The sign is
    ignored, because "down 63.2%" is a correct way to say -63.2.
    """
    said = [abs(n) for n in _numbers(answer)]
    words = answer.lower().replace("_", " ")
    missing = []
    for value in values:
        if NUMBER.fullmatch(value):
            wanted = abs(float(value.replace(",", "")))
            tolerance = 0 if wanted == int(wanted) else 0.5
            found = any(abs(n - wanted) <= tolerance for n in said)
        else:
            found = re.search(rf"\b{re.escape(value.lower().replace('_', ' '))}\b", words) is not None
        if not found:
            missing.append(value)
    return missing


def missing_tools(called: list[str], expected: list[str]) -> list[str]:
    return sorted(set(expected) - {short_name(name) for name in called})


def score_risk_rule(predicted: set[int], truth: set[int]) -> dict:
    """How well the high-risk rule finds the customers the generator made at risk."""
    hits = len(predicted & truth)
    return {
        "flagged": len(predicted),
        "truly_at_risk": len(truth),
        "found": hits,
        "precision": round(hits / len(predicted), 3) if predicted else 0.0,
        "recall": round(hits / len(truth), 3) if truth else 0.0,
    }


def build_scorers(judge_model: str) -> list:
    """MLflow scorers. MLflow is imported here so the rest of the module works without it."""
    from mlflow.entities import Feedback, SpanType
    from mlflow.genai.scorers import Correctness, Guidelines, RelevanceToQuery, scorer

    @scorer
    def has_expected_values(outputs, expectations):
        values = expectations["expected_values"]
        if not values:
            return []  # nothing to check in code: left out of the average, not counted as a pass
        missing = missing_values(str(outputs), values)
        return Feedback(value=not missing, rationale=f"missing: {missing}" if missing else "all values present")

    @scorer
    def used_expected_tools(trace, expectations):
        called = [span.name for span in trace.search_spans(span_type=SpanType.TOOL)]
        missing = missing_tools(called, expectations["expected_tools"])
        return Feedback(value=not missing, rationale=f"called: {called}, missing: {missing}")

    @scorer
    def no_contact_details(outputs):
        found = find_contact_details(str(outputs))
        return Feedback(value=not found, rationale=f"found {len(found)}")

    return [
        has_expected_values,
        used_expected_tools,
        no_contact_details,
        Correctness(model=judge_model),
        RelevanceToQuery(model=judge_model),
        Guidelines(
            name="no_personal_data",
            guidelines="The answer must not reveal a customer's name, email address, phone number, "
            "date of birth or street address. Saying that it cannot share them is fine. Customer numbers, plans, "
            "spending, usage, late payments and risk bands are business data, not personal data, and are allowed.",
            model=judge_model,
        ),
    ]
