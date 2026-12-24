"""Generate the sources locally:  python -m rosetta.generator --out data/landing [--size small]"""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

from rosetta.generator import GeneratorConfig, generate, parse_batches, write_dataset


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m rosetta.generator",
        description="Write the seeded AcmeTel CRM, billing and usage files to a landing folder.",
    )
    parser.add_argument("--out", type=Path, required=True, help="landing folder to write into")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--size", choices=("full", "small"), default="full")
    parser.add_argument("--batch", default="all", help="'all', or batch numbers such as 1 or 1,2")
    parser.add_argument("--overwrite", action="store_true", help="replace files that differ")
    parser.add_argument("--schema-drift", action="store_true", help="billing adds a field in the last batch")
    args = parser.parse_args(argv)

    config = GeneratorConfig.small(seed=args.seed) if args.size == "small" else GeneratorConfig(seed=args.seed)
    dataset = generate(replace(config, schema_drift=args.schema_drift))
    result = write_dataset(dataset, args.out, parse_batches(args.batch, config.n_batches), args.overwrite)

    for item in result["files"]:
        print(f"{item['status']:>9}  {item['rows']:>8,} rows  {item['path']}")
    expected = dataset.truth["expected"]
    print(f"\nExpected silver rows: {expected['silver_rows']}")
    print(f"Expected quarantine rows by rule: {expected['quarantine_rows_by_rule']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
