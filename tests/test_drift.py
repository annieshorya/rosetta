"""Schema drift: a source adds a column, the check finds it, and the export proposes it once."""

import json
from dataclasses import replace

from rosetta.generator import GeneratorConfig, generate
from rosetta.generator.writer import chunk, plan_files
from rosetta.semantic import __main__ as cli
from rosetta.semantic import drift, model, parse
from rosetta.semantic.drift import MISSING, NEW, RESCUED, Drift, find_drift
from semantic_fixtures import COLUMNS, model_doc, perfect_mappings

BRONZE = {t: c for t, c in COLUMNS.items() if t.startswith("bronze.")}
ACCOUNTS = "bronze.billing_accounts_raw"
NEW_COLUMN = Drift(ACCOUNTS, "billing_email", NEW)


def test_nothing_is_reported_while_bronze_matches_the_mappings():
    assert find_drift(parse(model_doc(), perfect_mappings()), BRONZE, {ACCOUNTS: set()}) == []


def test_new_missing_and_rescued_fields_are_told_apart():
    tables = {**BRONZE, ACCOUNTS: [c for c in BRONZE[ACCOUNTS] if c != "opened"] + ["billing_email"]}
    found = find_drift(parse(model_doc(), perfect_mappings()), tables, {ACCOUNTS: {"Plan_Code"}})
    assert found == sorted([NEW_COLUMN, Drift(ACCOUNTS, "opened", MISSING), Drift(ACCOUNTS, "Plan_Code", RESCUED)])


def test_drift_adds_one_field_in_the_last_batch_and_changes_nothing_else(small):
    drifted = generate(replace(GeneratorConfig.small(), schema_drift=True))
    before = {f["path"]: f["data"] for f in plan_files(small)}
    after = {f["path"]: f["data"] for f in plan_files(drifted)}
    last = f"billing_accounts/accounts_batch_{small.config.n_batches:03d}.json"
    assert {p for p in before if before[p] != after[p]} == {last}
    rows = [json.loads(line) for line in after[last].splitlines()]
    assert all("billing_email" in r for r in rows)
    assert any(r["billing_email"] for r in rows)
    assert len(rows) == len(chunk(small.feeds["billing_accounts"], small.config.n_batches)[-1])
    assert [{k: v for k, v in r.items() if k != "billing_email"} for r in rows] == [
        json.loads(line) for line in before[last].splitlines()
    ]
    assert small.truth["expected"] == drifted.truth["expected"]
    assert "schema_drift" not in small.truth["config"]  # so truth.json is the one earlier versions wrote


def test_the_branch_depends_only_on_the_columns():
    a, b = ("bronze.x", "one"), ("bronze.x", "two")
    assert drift.branch_name([a, b]) == drift.branch_name([b, a]) != drift.branch_name([a])
    assert drift.title([b, a]) == "Schema drift: new column x.one and 1 more"


def _repo(tmp_path, root):
    """A copy of the files the exporter reads and writes, with every source column approved."""
    import shutil

    for name in ("semantic", "eval", "src/pipelines", "generated"):
        shutil.copytree(root / name, tmp_path / name)
    text = json.dumps(perfect_mappings())  # JSON is YAML
    (tmp_path / "semantic" / "mappings.yaml").write_text(text, encoding="utf-8")
    return tmp_path


PROPOSAL = {
    "table": ACCOUNTS, "column": "billing_email", "target": "customer.email", "target_raw": "customer.email",
    "description": "Email address bills are sent to.", "pii_category": "email", "confidence": 0.9,
    "rationale": "Email shapes.", "problems": [], "model": "m", "prompt_version": "v1", "run_id": "123",
}


def test_a_new_column_becomes_a_pending_mapping_and_generated_sql(tmp_path, root, monkeypatch):
    repo = _repo(tmp_path, root)
    monkeypatch.setattr(cli, "fetch_drift", lambda *_: ([NEW_COLUMN], [dict(PROPOSAL)]))
    assert cli.main(["--root", str(repo), "export", "--drift", "--no-pr"]) == 0
    mapping = model.load(repo / "semantic").mappings[(ACCOUNTS, "billing_email")]
    assert (mapping.maps_to, mapping.pii, mapping.approved_in) == ("customer.email", "email", "pending")
    body = (repo / "semantic" / "proposals" / "123.pr.md").read_text(encoding="utf-8")
    assert body.startswith("A source system changed.")
    assert "| New | `bronze.billing_accounts_raw` | `billing_email` |" in body
    assert "answer key" not in body
    assert "billing_email" in (repo / "generated" / "snowflake" / "01_bronze.sql").read_text(encoding="utf-8")


def test_an_approved_column_is_not_proposed_again(tmp_path, root, monkeypatch, capsys):
    repo = _repo(tmp_path, root)
    monkeypatch.setattr(cli, "fetch_drift", lambda *_: ([Drift(ACCOUNTS, "opened", NEW)], []))
    assert cli.main(["--root", str(repo), "export", "--drift", "--no-pr"]) == 0
    assert "Nothing to propose" in capsys.readouterr().out
    assert not (repo / "semantic" / "proposals" / "123.yaml").exists()
