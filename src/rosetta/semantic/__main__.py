"""Command line for Phase 2.

    python -m rosetta.semantic validate                 # check semantic/*.yaml (CI runs this)
    python -m rosetta.semantic export [--no-pr]         # latest proposals -> YAML -> pull request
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

from rosetta.semantic import evaluate, model, proposals

SAFE = re.compile(r"^[A-Za-z0-9_-]+$")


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
    except model.ModelError as err:
        print(err)
        return 1
    attributes = semantic.attributes()
    pending = sum(m.approved_in == model.PENDING for m in semantic.mappings.values())
    print(f"OK: {len(semantic.entities)} entities, {len(attributes)} attributes, "
          f"{len(semantic.datasets)} other tables, {len(semantic.mappings) - pending} approved source mappings"
          + (f", {pending} pending review" if pending else ""))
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
        f"""
        SELECT table_name, column_name, target, target_raw, description, pii_category, confidence,
               rationale, to_json(problems) AS problems, model, prompt_version, run_id
        FROM {catalog}.meta.mapping_proposals
        WHERE run_id = '{run_id}'
        ORDER BY table_name, column_name
        """,
        profile,
    )
    found = [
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
    return run_id, found


def _git(*args: str, root: Path) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def _open_pull_request(root: Path, run_id: str, body: str, base: str) -> int:
    branch = f"proposals/{run_id}"
    _git("switch", "-c", branch, root=root)
    _git("add", "semantic/mappings.yaml", f"semantic/proposals/{run_id}.yaml", root=root)
    _git("commit", "-m", f"Metadata proposals from run {run_id}", root=root)
    _git("push", "-u", "origin", branch, root=root)
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as handle:
        handle.write(body)
    url = subprocess.run(
        ["gh", "pr", "create", "--base", base, "--head", branch,
         "--title", f"Metadata proposals: run {run_id}", "--body-file", handle.name],
        cwd=root, check=True, capture_output=True, text=True,
    ).stdout.strip().splitlines()[-1]
    number = int(url.rstrip("/").rsplit("/", 1)[-1])
    mappings = root / "semantic" / "mappings.yaml"
    mappings.write_text(proposals.set_pr_number(mappings.read_text(encoding="utf-8"), number), encoding="utf-8")
    _git("add", "semantic/mappings.yaml", root=root)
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

    run_id, found = fetch_proposals(args.catalog, args.run_id, args.profile)
    print(f"Run {run_id}: {len(found)} proposals")

    paths["proposals"].mkdir(parents=True, exist_ok=True)
    raw_file = paths["proposals"] / f"{run_id}.yaml"
    raw_file.write_text(
        proposals.dump(proposals.proposals_doc(run_id, found), "# Raw LLM proposals, exactly as answered.\n"),
        encoding="utf-8",
    )
    current = model.read_yaml(paths["mappings"]) if paths["mappings"].exists() else {}
    merged, added, skipped = proposals.merge(current, found, include_approved=args.include_approved)
    paths["mappings"].write_text(proposals.dump(merged, proposals.MAPPINGS_HEADER), encoding="utf-8")

    problems, unclassified = [], []
    try:
        unclassified = model.load(paths["semantic"]).unclassified_attributes()
    except model.ModelError as err:
        problems = err.problems
    result = evaluate.score(found, evaluate.load_answer_key(paths["answer_key"]))
    body = proposals.pr_body(run_id, added, skipped, result, unclassified)
    if problems:
        body = (
            "### Validation problems to fix before merging\n" + "\n".join(f"- {p}" for p in problems) + "\n\n" + body
        )
    print("\n".join(evaluate.summary_lines(result)))
    print(f"Added {len(added)} mappings, skipped {len(skipped)} already approved.")
    if problems:
        print(f"{len(problems)} validation problems; they are listed at the top of the PR description.")

    if args.no_pr:
        (paths["proposals"] / f"{run_id}.pr.md").write_text(body, encoding="utf-8")
        print(f"Wrote {raw_file} and semantic/mappings.yaml. No pull request opened (--no-pr).")
        return 0
    _open_pull_request(root, run_id, body, args.base)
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
