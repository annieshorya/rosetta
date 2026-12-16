"""Build the proposal prompt for one column from its profile and the semantic model."""

from __future__ import annotations

from pathlib import Path

from rosetta.semantic.model import SemanticModel
from rosetta.semantic.profile import only_shapes

PROMPT_FIELDS = ("row_count", "null_pct", "distinct_pct", "min_len", "max_len", "inferred_type")


def read_template(semantic_dir: str | Path, version: str) -> str:
    return (Path(semantic_dir) / "prompts" / f"propose_mapping_{version}.txt").read_text(encoding="utf-8")


def target_list(model: SemanticModel) -> str:
    """One line per attribute the model can choose: `customer.email: Customer's contact email ...`."""
    return "\n".join(f"- {a.target}: {a.description}" for a in model.attributes())


def build_prompt(template: str, model: SemanticModel, table: str, column: str, profile: dict) -> str:
    """Fill the template. Refuses a profile that contains anything other than shapes."""
    if not only_shapes(profile):
        raise ValueError(f"Profile for {table}.{column} contains characters that are not shapes; refusing to send it")
    missing = [f for f in PROMPT_FIELDS if f not in profile]
    if missing:
        raise ValueError(f"Profile for {table}.{column} is missing {missing}")
    patterns = ", ".join(f"{p['pattern']} ({p['pct']}%)" for p in profile["top_patterns"]) or "(no values)"
    samples = " | ".join(profile["masked_samples"]) or "(no values)"
    source = model.sources.get(table)
    return template.format(
        targets=target_list(model),
        table=table,
        source_system=source.source_system if source else "unknown",
        column=column,
        patterns=patterns,
        samples=samples,
        **{f: profile[f] for f in PROMPT_FIELDS},
    )
