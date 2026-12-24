"""Command line for Phases 2 and 5.

    python -m rosetta.semantic validate                 # check semantic/*.yaml (CI runs this)
    python -m rosetta.semantic export [--no-pr]         # latest proposals -> YAML -> pull request
    python -m rosetta.semantic export --drift            # new source columns -> YAML -> pull request
    python -m rosetta.semantic evaluate FILE            # score a saved proposals file against the answer key
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from rosetta.semantic import drift, evaluate, model, proposals, protect

SAFE = re.compile(r"^[A-Za-z0-9_-]+$")
PROPOSAL_COLUMNS = (
    "SELECT table_name, column_name, target, target_raw, description, pii_category, confidence, rationale, "
    "to_json(problems) AS problems, model, prompt_version, run_id"
)


def _paths(root: Path) -> dict[str, Path]:
    return {
        "semantic": root / "semantic",
        "mappings": root / "semantic" / "mappings.yaml",
        "proposals": root / "semantic" / "proposals",
        "answer_key": root / "eval" / "mapping_answer_key.yaml",
    }


def cmd_validate(args) -> int:
    paths = _paths(args.root)
    try:
        semantic = model.load(paths["semantic"])
        access = protect.load_access(paths["semantic"], semantic)
    except model.ModelError as err:
        print(err)
        return 1
    attributes = semantic.attributes()
    pending = sum(m.approved_in == model.PENDING for m in semantic.mappings.values())
    print(f"OK: {len(semantic.entities)} entities, {len(attributes)} attributes, "
          f"{len(semantic.datasets)} other tables, {len(semantic.mappings) - pending} approved source mappings"
          + (f", {pending} pending review" if pending else ""))
    print(f"Access: clear personal data for {access.pii_readers}, {len(access.row_filters)} row filter(s)")
    unclassified = semantic.unclassified_attributes()
    if unclassified:
        print(f"{len(unclassified)} attributes have no PII decision yet (they get one when a mapping is approved):")
        print("  " + ", ".join(unclassified))
    return 0


def fetch_proposals(catalog: str, run_id: str, profile: str | None) -> tuple[str, list[dict]]:
    from rosetta.semantic.warehouse import query

    if run_id == "latest":
        rows = query(f"SELECT max_by(run_id, proposed_at) AS run_id FROM {catalog}.meta.mapping_proposals", profile)
        run_id = rows[0]["run_id"] if rows and rows[0]["run_id"] else None
        if not run_id:
            raise SystemExit("No proposals found. Run the profile_and_propose job first.")
    rows = query(
        f"{PROPOSAL_COLUMNS} FROM {catalog}.meta.mapping_proposals WHERE run_id = '{run_id}' "
        "ORDER BY table_name, column_name",
        profile,
    )
    return run_id, _as_proposals(rows)


def _as_proposals(rows: list[dict]) -> list[dict]:
    return [
        {
            "table": r["table_name"],
            "column": r["column_name"],
            "target": r["target"],
            "target_raw": r["target_raw"],
            "description": r["description"] or "",
            "pii_category": r["pii_category"] or "",
            "confidence": float(r["confidence"]) if r["confidence"] is not None else None,
            "rationale": r["rationale"] or "",
            "problems": json.loads(r["problems"] or "[]"),
            "model": r["model"],
            "prompt_version": r["prompt_version"],
            "run_id": r["run_id"],
        }
        for r in rows
    ]


def fetch_drift(catalog: str, profile: str | None) -> tuple[list[drift.Drift], list[dict]]:
    """What the latest check found, and the newest proposal for each new column."""
    from rosetta.semantic.warehouse import query

    rows = query(
        f"""
        SELECT table_name, column_name, kind FROM {catalog}.meta.schema_drift
        WHERE run_id = (SELECT max_by(run_id, detected_at) FROM {catalog}.meta.schema_drift)
        """,
        profile,
    )
    if not rows:
        raise SystemExit("No drift check found. Run the detect_drift job first.")
    drifts = sorted(
        drift.Drift(r["table_name"], r["column_name"], r["kind"]) for r in rows if r["kind"] != drift.NONE
    )
    new = {(d.table, d.column) for d in drifts if d.kind == drift.NEW}
    if not new:
        return drifts, []
    rows = query(
        f"{PROPOSAL_COLUMNS} FROM {catalog}.meta.mapping_proposals "
        "QUALIFY row_number() OVER (PARTITION BY table_name, column_name ORDER BY proposed_at DESC) = 1",
        profile,
    )
    return drifts, [p for p in _as_proposals(rows) if (p["table"], p["column"]) in new]


def _rebuild_generated(root: Path) -> str | None:
    """generated/ is compiled from the mappings and CI checks it is current. Returns why it could not be built."""
    try:
        from rosetta.compiler.__main__ import main as compiler
    except ImportError as err:
        return f"generated/ was not rebuilt ({err}). Run `python -m rosetta.compiler build`"
    try:
        compiler(["--root", str(root), "build"])
    except ValueError as err:
        reason = str(err).splitlines()[0]
        return f"generated/ was not rebuilt ({reason}). Fix that, then run `python -m rosetta.compiler build`"
    return None


def _git(*args: str, root: Path) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def _open_pull_request(root: Path, run_id: str, body: str, base: str, branch: str, title: str) -> int:
    _git("switch", "-c", branch, root=root)
    _git("add", "semantic/mappings.yaml", f"semantic/proposals/{run_id}.yaml", "generated", root=root)
    _git("commit", "-m", title, root=root)
    _git("push", "-u", "origin", branch, root=root)
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as handle:
        handle.write(body)
    url = subprocess.run(
        ["gh", "pr", "create", "--base", base, "--head", branch,
         "--title", title, "--body-file", handle.name],
        cwd=root, check=True, capture_output=True, text=True,
    ).stdout.strip().splitlines()[-1]
    number = int(url.rstrip("/").rsplit("/", 1)[-1])
    mappings = root / "semantic" / "mappings.yaml"
    mappings.write_text(proposals.set_pr_number(mappings.read_text(encoding="utf-8"), number), encoding="utf-8")
    _rebuild_generated(root)  # it names the pull request that approved each tag
    _git("add", "semantic/mappings.yaml", "generated", root=root)
    _git("commit", "-m", f"Record pull request #{number} on the proposed mappings", root=root)
    _git("push", root=root)
    print(f"Opened {url}")
    return number


def cmd_export(args) -> int:
    if not SAFE.match(args.catalog) or not SAFE.match(args.run_id):
        raise SystemExit("catalog and run id must be letters, digits, _ or -")
    root, paths = args.root, _paths(args.root)
    if not args.no_pr:
        if _git("status", "--porcelain", root=root):
            raise SystemExit("The working tree has uncommitted changes. Commit or stash them first.")
        current = _git("rev-parse", "--abbrev-ref", "HEAD", root=root)
        if current != args.base:
            raise SystemExit(f"Switch to {args.base} first: the proposals branch starts from it (now on {current}).")

    current = model.read_yaml(paths["mappings"]) if paths["mappings"].exists() else {}
    drifts: list[drift.Drift] = []
    if args.drift:
        drifts, found = fetch_drift(args.catalog, args.profile)
        for d in drifts:
            print(f"{d.kind}: {d.table}.{d.column}")
        mapped = {(t, c) for t, columns in (current.get("mappings") or {}).items() for c in columns or {}}
        waiting = {(d.table, d.column) for d in drifts if d.kind == drift.NEW} - mapped
        if not waiting:
            print("No new source columns. Nothing to propose.")
            return 0
        found = [p for p in found if (p["table"], p["column"]) in waiting]
        unanswered = waiting - {(p["table"], p["column"]) for p in found}
        if unanswered:
            raise SystemExit(f"No proposal yet for {sorted(unanswered)}. Run the detect_drift job first.")
        run_id = max(p["run_id"] for p in found)
        columns = sorted(waiting)
        branch, title = drift.branch_name(columns), drift.title(columns)
        if not args.no_pr and _git("ls-remote", "--heads", "origin", branch, root=root):
            print(f"Branch {branch} already exists, so these columns were already proposed. Nothing to do.")
            return 0
    else:
        run_id, found = fetch_proposals(args.catalog, args.run_id, args.profile)
        branch, title = f"proposals/{run_id}", f"Metadata proposals: run {run_id}"
    print(f"Run {run_id}: {len(found)} proposals")

    paths["proposals"].mkdir(parents=True, exist_ok=True)
    raw_file = paths["proposals"] / f"{run_id}.yaml"
    raw_file.write_text(
        proposals.dump(proposals.proposals_doc(run_id, found), "# Raw LLM proposals, exactly as answered.\n"),
        encoding="utf-8",
    )
    merged, added, skipped = proposals.merge(current, found, include_approved=args.include_approved)
    paths["mappings"].write_text(proposals.dump(merged, proposals.MAPPINGS_HEADER), encoding="utf-8")

    problems, unclassified = [], []
    try:
        unclassified = model.load(paths["semantic"]).unclassified_attributes()
    except model.ModelError as err:
        problems = err.problems
    not_built = _rebuild_generated(root)
    if not_built:
        problems = [*problems, not_built]
    # A column that has only just appeared has no answer to score against.
    result = None if args.drift else evaluate.score(found, evaluate.load_answer_key(paths["answer_key"]))
    body = (drift.pr_intro(drifts) if args.drift else "") + proposals.pr_body(
        run_id, added, skipped, result, unclassified
    )
    if problems:
        body = (
            "### Validation problems to fix before merging\n" + "\n".join(f"- {p}" for p in problems) + "\n\n" + body
        )
    if result:
        print("\n".join(evaluate.summary_lines(result)))
    print(f"Added {len(added)} mappings, skipped {len(skipped)} already approved.")
    if problems:
        print(f"{len(problems)} validation problems; they are listed at the top of the PR description.")

    if args.no_pr:
        (paths["proposals"] / f"{run_id}.pr.md").write_text(body, encoding="utf-8")
        print(f"Wrote {raw_file} and semantic/mappings.yaml. No pull request opened (--no-pr).")
        return 0
    _open_pull_request(root, run_id, body, args.base, branch, title)
    return 0


def cmd_evaluate(args) -> int:
    doc = model.read_yaml(args.file)
    found = [
        {"table": p["table"], "column": p["column"], "target": p["target"],
         "pii_category": p["pii_category"], "confidence": p.get("confidence")}
        for p in doc["proposals"]
    ]
    result = evaluate.score(found, evaluate.load_answer_key(_paths(args.root)["answer_key"]))
    print("\n".join(evaluate.summary_lines(result)))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m rosetta.semantic")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="repository root (default: current folder)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("validate", help="check semantic/model.yaml and semantic/mappings.yaml")

    export = sub.add_parser("export", help="turn the latest proposals into YAML and a pull request")
    export.add_argument("--run-id", default="latest")
    export.add_argument("--drift", action="store_true", help="only columns the latest drift check found")
    export.add_argument("--catalog", default="rosetta")
    export.add_argument("--profile", help="Databricks CLI profile (default: the CLI's default)")
    export.add_argument("--base", default="main", help="branch the pull request targets")
    export.add_argument("--include-approved", action="store_true", help="re-propose columns already approved")
    export.add_argument("--no-pr", action="store_true", help="write the files only")

    score = sub.add_parser("evaluate", help="score a saved proposals file against the answer key")
    score.add_argument("file", type=Path)

    args = parser.parse_args(argv)
    return {"validate": cmd_validate, "export": cmd_export, "evaluate": cmd_evaluate}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
