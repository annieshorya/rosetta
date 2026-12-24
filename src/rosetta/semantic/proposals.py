"""Turn the model's structured answers into reviewable YAML and a pull request description."""

from __future__ import annotations

import json
import re

import yaml

from rosetta.semantic.evaluate import LOW_CONFIDENCE, summary_lines
from rosetta.semantic.model import NO_DESCRIPTION, PENDING, PROPOSABLE_PII, UNMAPPED

# Passed to ai_query as responseFormat (src/metadata/propose.sql).
RESPONSE_FORMAT = (
    "STRUCT<proposal:STRUCT<target:STRING, description:STRING, pii_category:STRING, "
    "confidence:DOUBLE, rationale:STRING>>"
)

# Added to the prompt when an answer came back incomplete. At temperature 0 the same prompt gives the same answer.
ASK_AGAIN = (
    "\n\nAnswer with all five fields filled in: target, description, pii_category, confidence and rationale. "
    "pii_category is one word."
)

MAPPINGS_HEADER = """\
# Source column mappings, proposed by an LLM and approved in pull requests.
#
# Written by `python -m rosetta.semantic export`; reviewed and edited by people.
# To correct a proposal, edit maps_to, description or pii. To reject a mapping, set maps_to: unmapped.
# The `proposed` block keeps the model's original answer, so review changes can be counted.
"""


def better_answer(first: dict, second: dict) -> dict:
    """Keep the second answer only when it has fewer problems, and tell the reviewer the model was asked twice."""
    if len(second["problems"]) >= len(first["problems"]):
        return first
    note = "the first answer was incomplete, so the model was asked twice"
    return {**second, "problems": [*second["problems"], note]}


def parse_response(raw: str | None, targets: set[str]) -> dict:
    """Parse one ai_query answer. Anything unexpected is kept and reported, never silently fixed."""
    problems: list[str] = []
    try:
        answer = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        answer, problems = {}, ["response is not JSON"]
    if isinstance(answer, dict) and isinstance(answer.get("proposal"), dict):
        answer = answer["proposal"]
    if not isinstance(answer, dict):
        answer, problems = {}, ["response is not a JSON object"]

    target_raw = str(answer.get("target") or "").strip()
    target = re.sub(r"\s+", "_", target_raw.lower())
    if target not in targets and target != UNMAPPED:
        problems.append(f"target {target_raw!r} is not in the model")
        target = UNMAPPED

    pii_raw = str(answer.get("pii_category") or "")
    pii = pii_raw.strip().lower()
    if pii not in PROPOSABLE_PII:
        # Seen in practice: {"pii_category": "none', "} with the other fields missing. Read the word only when
        # it is unambiguous, and keep the raw text in problems so the reviewer still sees the bad answer.
        word = re.sub(r"[^a-z]", "", pii)
        if word in PROPOSABLE_PII:
            problems.append(f"pii_category {pii_raw!r} was malformed and read as {word}")
            pii = word
        else:
            problems.append(f"pii_category {pii_raw!r} is not one of {', '.join(PROPOSABLE_PII)}")
            pii = ""
    if not str(answer.get("description") or "").strip():
        problems.append("description is missing")

    try:
        confidence = min(1.0, max(0.0, float(answer["confidence"])))
    except (KeyError, TypeError, ValueError):
        confidence = None
        problems.append("confidence is missing")

    return {
        "target": target,
        "target_raw": target_raw,
        "description": str(answer.get("description") or "").strip(),
        "pii_category": pii,
        "confidence": confidence,
        "rationale": str(answer.get("rationale") or "").strip(),
        "problems": problems,
    }


def needs_attention(proposal: dict) -> bool:
    return bool(proposal["problems"]) or (proposal["confidence"] or 0) < LOW_CONFIDENCE


def merge(mappings_doc: dict, proposals: list[dict], include_approved: bool = False) -> tuple[dict, list, list]:
    """Add proposals to mappings.yaml. Approved columns are left alone unless include_approved.

    Returns the new document, the proposals added and the ones skipped as already approved.
    """
    doc = {"version": 1, "mappings": {t: dict(c or {}) for t, c in (mappings_doc.get("mappings") or {}).items()}}
    added, skipped = [], []
    for p in sorted(proposals, key=lambda p: (p["table"], p["column"])):
        columns = doc["mappings"].setdefault(p["table"], {})
        if p["column"] in columns and not include_approved:
            skipped.append(p)
            continue
        columns[p["column"]] = {
            "maps_to": p["target"],
            "description": p["description"] or NO_DESCRIPTION,
            "pii": p["pii_category"],
            "approved_in": PENDING,
            "proposed": {
                "maps_to": p["target"],
                "pii": p["pii_category"],
                "confidence": p["confidence"],
                "rationale": p["rationale"],
                "model": p["model"],
                "prompt": p["prompt_version"],
                "run_id": p["run_id"],
            },
        }
        added.append(p)
    doc["mappings"] = {t: dict(sorted(c.items())) for t, c in sorted(doc["mappings"].items())}
    return doc, added, skipped


def dump(doc: dict, header: str = "") -> str:
    return header + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=110, default_flow_style=False)


def proposals_doc(run_id: str, proposals: list[dict]) -> dict:
    """The raw proposals of one run, exactly as the model answered, for semantic/proposals/<run_id>.yaml."""
    first = proposals[0] if proposals else {}
    return {
        "run_id": run_id,
        "model": first.get("model"),
        "prompt": first.get("prompt_version"),
        "proposals": [
            {k: p[k] for k in ("table", "column", "target", "description", "pii_category", "confidence", "rationale")}
            | ({"problems": p["problems"]} if p["problems"] else {})
            for p in sorted(proposals, key=lambda p: (p["table"], p["column"]))
        ],
    }


def set_pr_number(text: str, number: int) -> str:
    """Record the pull request on every pending mapping: approved_in: pending -> pr-<number>."""
    return re.sub(rf"(\bapproved_in: ){PENDING}\b", rf"\g<1>pr-{number}", text)


def pr_body(
    run_id: str, added: list[dict], skipped: list[dict], evaluation: dict | None, unclassified: list[str]
) -> str:
    model = added[0]["model"] if added else "n/a"
    prompt = added[0]["prompt_version"] if added else "n/a"
    lines = [
        f"LLM proposals from profiling run `{run_id}` (model `{model}`, prompt `{prompt}`).",
        "",
        "Nothing here reaches Unity Catalog until this pull request is merged. Review each mapping in "
        "`semantic/mappings.yaml`: keep it, edit `maps_to`, `description` or `pii`, or set `maps_to: unmapped`.",
        "",
    ]
    attention = [p for p in added if needs_attention(p)]
    lines.append(f"### Needs attention ({len(attention)})")
    if attention:
        for p in attention:
            reasons = p["problems"] + ([f"confidence {p['confidence']}"] if not p["problems"] else [])
            lines.append(f"- `{p['table']}.{p['column']}` -> `{p['target']}`: {'; '.join(reasons)}")
    else:
        lines.append("None: every proposal is confident and well formed.")
    pii = [p for p in added if p["pii_category"] not in ("none", "")]
    lines += ["", f"### Proposed as personal data ({len(pii)})"]
    lines += [f"- `{p['table']}.{p['column']}`: {p['pii_category']}" for p in pii] or ["None."]

    if evaluation:
        lines += ["", "### Raw proposals vs the answer key (before review)"]
        lines += [f"- {line}" for line in summary_lines(evaluation)]
        wrong = [d for d in evaluation["details"] if not d["mapping_correct"] or d["proposed_pii"] != d["expected_pii"]]
        if wrong:
            lines += ["", "| Column | Proposed | Expected | PII proposed | PII expected |", "|---|---|---|---|---|"]
            for d in wrong:
                lines.append(
                    f"| `{d['table']}.{d['column']}` | {d['proposed_target']} | {' or '.join(d['accepted_targets'])} "
                    f"| {d['proposed_pii']} | {d['expected_pii']} |"
                )
    if unclassified:
        lines += ["", "### Attributes still without a PII decision after this PR"]
        lines += [f"- `{t}`" for t in unclassified]
    if skipped:
        lines += ["", f"{len(skipped)} columns were already approved and were not re-proposed."]
    lines += ["", "### All proposals", ""]
    lines += ["| Column | Maps to | PII | Confidence | Rationale |", "|---|---|---|---|---|"]
    for p in added:
        rationale = p["rationale"].replace("|", "/")
        lines.append(
            f"| `{p['table']}.{p['column']}` | {p['target']} | {p['pii_category']} | {p['confidence']} | {rationale} |"
        )
    return "\n".join(lines) + "\n"
