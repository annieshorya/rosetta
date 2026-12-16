"""Score raw LLM proposals against the hand-labelled answer key (eval/mapping_answer_key.yaml).

Recall matters more than precision for PII: a missed personal-data column is the costly mistake,
a false alarm only costs a reviewer a second look.
"""

from __future__ import annotations

from pathlib import Path

from rosetta.semantic.model import PROPOSABLE_PII, read_yaml

LOW_CONFIDENCE = 0.6


def load_answer_key(path: str | Path) -> dict[tuple[str, str], dict]:
    doc = read_yaml(path)
    return {
        (table, column): {"maps_to": [t.lower() for t in answer["maps_to"]], "pii": answer["pii"]}
        for table, columns in doc["columns"].items()
        for column, answer in columns.items()
    }


def _ratio(part: int, whole: int) -> float | None:
    return round(part / whole, 3) if whole else None


def score(proposals: list[dict], answer_key: dict[tuple[str, str], dict]) -> dict:
    """proposals: dicts with table, column, target, pii_category and confidence."""
    by_column = {(p["table"], p["column"]): p for p in proposals}
    details = []
    for (table, column), answer in sorted(answer_key.items()):
        proposal = by_column.get((table, column))
        target = (proposal or {}).get("target")
        pii = (proposal or {}).get("pii_category")
        details.append(
            {
                "table": table,
                "column": column,
                "proposed_target": target,
                "accepted_targets": answer["maps_to"],
                "mapping_correct": target in answer["maps_to"],
                "proposed_pii": pii,
                "expected_pii": answer["pii"],
                # An unreadable answer did not flag anything: it counts against recall, not for it.
                "pii_flagged": pii in PROPOSABLE_PII and pii != "none",
                "confidence": (proposal or {}).get("confidence"),
                "missing": proposal is None,
            }
        )
    pii_rows = [d for d in details if d["expected_pii"] != "none"]
    flagged = [d for d in details if d["pii_flagged"]]
    category_right = sum(d["proposed_pii"] == d["expected_pii"] for d in pii_rows)
    return {
        "columns": len(details),
        "proposals_missing": sum(d["missing"] for d in details),
        "mapping_correct": sum(d["mapping_correct"] for d in details),
        "mapping_accuracy": _ratio(sum(d["mapping_correct"] for d in details), len(details)),
        "pii_columns": len(pii_rows),
        "pii_flagged": sum(d["pii_flagged"] for d in pii_rows),
        "pii_recall": _ratio(sum(d["pii_flagged"] for d in pii_rows), len(pii_rows)),
        "pii_category_correct": category_right,
        "pii_category_accuracy": _ratio(category_right, len(pii_rows)),
        "false_pii": sum(d["expected_pii"] == "none" for d in flagged),
        "pii_precision": _ratio(sum(d["expected_pii"] != "none" for d in flagged), len(flagged)),
        "low_confidence": sum((d["confidence"] or 0) < LOW_CONFIDENCE for d in details if not d["missing"]),
        "details": details,
    }


def summary_lines(result: dict) -> list[str]:
    def pct(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.0%}"

    return [
        f"Mappings correct: {result['mapping_correct']} of {result['columns']} ({pct(result['mapping_accuracy'])})",
        f"PII columns flagged (recall): {result['pii_flagged']} of {result['pii_columns']} "
        f"({pct(result['pii_recall'])})",
        f"PII category exactly right: {result['pii_category_correct']} of {result['pii_columns']} "
        f"({pct(result['pii_category_accuracy'])})",
        f"Non-PII columns flagged as PII: {result['false_pii']} (precision {pct(result['pii_precision'])})",
        f"Low-confidence proposals (< {LOW_CONFIDENCE}): {result['low_confidence']}",
    ]
