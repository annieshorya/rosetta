"""Command line for Phase 4.

    python -m rosetta.compiler build [--check]           # write generated/ (CI checks it is up to date)
    python -m rosetta.compiler deploy snowflake          # load data/landing and build every table
    python -m rosetta.compiler protect                   # Snowflake tags and masking policies
    python -m rosetta.compiler measure databricks        # save the parity metrics of one platform
    python -m rosetta.compiler parity                    # compare the saved metrics; exit 1 on a difference
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from rosetta.compiler import parity, pipeline, platforms, render
from rosetta.semantic import model


def cmd_build(args) -> int:
    wanted = render.files(args.root, model.load(args.root / "semantic"))
    folder = args.root / "generated"
    have = {
        p.relative_to(folder).as_posix(): p.read_text(encoding="utf-8") for p in folder.rglob("*.sql")
    }
    stale = sorted(k for k in set(wanted) | set(have) if wanted.get(k) != have.get(k))
    if args.check:
        if stale:
            print("Out of date: " + ", ".join(stale) + "\nRun: python -m rosetta.compiler build")
        return 1 if stale else 0
    for path in stale:
        if path not in wanted:
            (folder / path).unlink()
            continue
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_text(wanted[path], encoding="utf-8", newline="\n")
    print(f"{len(wanted)} files in {folder}, {len(stale)} changed")
    return 0


def check_against_truth(platform, truth: dict) -> list[str]:
    """The same checks as the rosetta-verify job: compare the tables with what the generator injected."""
    expected = truth["expected"]
    problems = []

    def check(name: str, actual, wanted) -> None:
        if int(actual or 0) != int(wanted):
            problems.append(f"{name}: got {actual}, expected {wanted}")

    for layer in ("bronze", "silver", "gold"):
        for table, wanted in expected[f"{layer}_rows"].items():
            check(f"{layer}.{table} rows", platform.execute(f"SELECT count(*) FROM {layer}.{table}")[0][0], wanted)
    caught: dict[str, int] = {}
    query = "SELECT entity, failed_rules, count(*) FROM silver.quarantine GROUP BY entity, failed_rules"
    for entity, rules, rows in platform.execute(query):
        for rule in rules.split(","):
            caught[f"{entity}:{rule}"] = caught.get(f"{entity}:{rule}", 0) + rows
    wanted_rules = expected["quarantine_rows_by_rule"]
    for key in sorted(set(caught) | set(wanted_rules)):
        check(f"quarantine {key}", caught.get(key, 0), wanted_rules.get(key, 0))
    results = platform.execute("SELECT rule_name, action, failed_rows FROM silver.rule_results")
    for rule, action, failed in results:
        check(f"rule {rule}", failed, 0 if action == "fail" else expected["warning_failures"][rule])
    return problems


def deploy(platform, root: Path, landing: Path) -> list[str]:
    semantic, views = model.load(root / "semantic"), pipeline.load(root)
    platform.prepare()
    print("Loading bronze")
    platform.load_bronze(landing, semantic)
    for view, statement in zip([*(v.name for v in views), "silver.rule_results"],
                               render.tables(platform.name, views), strict=True):  # fmt: skip
        print(f"Building {view}")
        platform.execute(statement)
    print("Describing columns")
    for statement in render.descriptions(platform.name, views, semantic):
        platform.execute(statement)
    truth = json.loads((landing / "_meta" / "truth.json").read_text(encoding="utf-8"))
    return check_against_truth(platform, truth)


def cmd_deploy(args) -> int:
    problems = deploy(platforms.connect(args.platform), args.root, args.data)
    if problems:
        print(f"{len(problems)} checks against the truth file failed:\n  " + "\n  ".join(problems))
        return 1
    print("Every table matches the truth file.")
    return 0


def cmd_protect(args) -> int:
    platform = platforms.connect("snowflake")
    platform.use()
    views, semantic = pipeline.load(args.root), model.load(args.root / "semantic")
    statements = render.snowflake_protection(views, semantic, masking=not args.tags_only)
    for statement in statements:
        platform.execute(statement)
    if args.tags_only:
        print(f"{len(statements)} statements run. Personal data is tagged but NOT masked.")
    else:
        print(f"{len(statements)} statements run. Only roles granted {render.PII_READER} now see personal data.")
    return 0


def cmd_measure(args) -> int:
    if args.platform == "databricks":
        metrics = parity.measure_databricks(args.catalog, args.profile)
    else:
        platform = platforms.connect(args.platform)
        platform.use()
        metrics = parity.measure(platform)
    print(f"Saved {parity.save(args.results, args.platform, metrics)}")
    return 0


def cmd_parity(args) -> int:
    results = parity.read(args.results)
    missing = sorted({"databricks", *args.platforms} - set(results))
    if missing:
        print(f"No saved metrics for {', '.join(missing)}. Run: python -m rosetta.compiler measure <platform>")
        return 1
    results = {k: v for k, v in results.items() if k in {"databricks", *args.platforms}}
    found = parity.differences(results)
    if found:
        print(f"{len(found)} differences:\n  " + "\n  ".join(found))
        return 1
    values = sum(len(v) for v in results["databricks"].values())
    print(f"Parity: {len(parity.METRICS)} metrics, {values} values, the same on {', '.join(sorted(results))}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m rosetta.compiler", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    parser.add_argument("--root", type=Path, default=Path("."), help="repository folder")
    commands = parser.add_subparsers(dest="command", required=True)

    build = commands.add_parser("build", help="write generated/")
    build.add_argument("--check", action="store_true", help="change nothing; exit 1 if generated/ is out of date")
    build.set_defaults(run=cmd_build)

    deploy_ = commands.add_parser("deploy", help="load the data and build every table")
    deploy_.add_argument("platform", choices=["snowflake", "bigquery"])
    deploy_.add_argument("--data", type=Path, default=Path("data/landing"))
    deploy_.set_defaults(run=cmd_deploy)

    protect = commands.add_parser("protect", help="Snowflake tags and masking policies")
    protect.add_argument("--tags-only", action="store_true", help="no masking policies (they need Enterprise Edition)")
    protect.set_defaults(run=cmd_protect)

    measure = commands.add_parser("measure", help="save the parity metrics of one platform")
    measure.add_argument("platform", choices=["databricks", "snowflake", "bigquery"])
    measure.add_argument("--catalog", default="rosetta")
    measure.add_argument("--profile", default=None, help="Databricks CLI profile")
    measure.set_defaults(run=cmd_measure)

    compare = commands.add_parser("parity", help="compare the saved metrics")
    compare.add_argument("platforms", nargs="*", default=["snowflake", "bigquery"])
    compare.set_defaults(run=cmd_parity)

    for command in (measure, compare):
        command.add_argument("--results", type=Path, default=Path("eval/parity"))
    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
