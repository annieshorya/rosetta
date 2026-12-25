"""Write a generated dataset to a landing folder (local disk or a Unity Catalog volume)."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from dataclasses import dataclass
from pathlib import Path

from rosetta.generator.build import Dataset


@dataclass(frozen=True)
class Feed:
    name: str  # bronze table is bronze.<name>_raw
    folder: str  # folder under the landing path
    file_prefix: str
    fmt: str  # "csv" or "json" (JSON lines)
    databricks_only: bool = False  # not loaded on Snowflake and BigQuery


FEEDS = (
    Feed("crm_customers", "crm", "customers", "csv"),
    Feed("billing_accounts", "billing_accounts", "accounts", "json"),
    Feed("billing_invoices", "billing_invoices", "invoices", "json"),
    Feed("usage_events", "usage", "events", "json"),
    Feed("call_notes", "call_notes", "notes", "json", databricks_only=True),
)
PORTABLE_FEEDS = tuple(f for f in FEEDS if not f.databricks_only)

CRM_COLUMNS = (
    "cust_id", "first_name", "last_name", "email", "mobile", "dob", "address_line",
    "suburb", "state", "postcode", "signup_date", "segment", "status",
)


def chunk(rows: list[dict], n: int) -> list[list[dict]]:
    """Split rows into n contiguous batches whose sizes differ by at most one."""
    size, extra = divmod(len(rows), n)
    batches, start = [], 0
    for i in range(n):
        end = start + size + (1 if i < extra else 0)
        batches.append(rows[start:end])
        start = end
    return batches


def encode(rows: list[dict], fmt: str) -> bytes:
    """Serialise with LF line endings on every OS, so checksums match everywhere."""
    if fmt == "csv":
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=CRM_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
        return buffer.getvalue().encode("utf-8")
    return "".join(json.dumps(row, separators=(",", ":")) + "\n" for row in rows).encode("utf-8")


def parse_batches(value: str, n_batches: int) -> list[int] | None:
    """'all' -> None (every batch); '2' -> [2]; '1,3' -> [1, 3]."""
    value = str(value).strip().lower()
    if value in ("", "all"):
        return None
    batches = sorted({int(part) for part in value.split(",")})
    if not all(1 <= b <= n_batches for b in batches):
        raise ValueError(f"Batch numbers must be between 1 and {n_batches}, got {value!r}")
    return batches


def plan_files(dataset: Dataset) -> list[dict]:
    """Every file the dataset produces, with its bytes, row count and checksum."""
    files = []
    for feed in FEEDS:
        for number, rows in enumerate(chunk(dataset.feeds[feed.name], dataset.config.n_batches), start=1):
            data = encode(rows, feed.fmt)
            files.append(
                {
                    "path": f"{feed.folder}/{feed.file_prefix}_batch_{number:03d}.{feed.fmt}",
                    "feed": feed.name,
                    "batch": number,
                    "rows": len(rows),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "data": data,
                }
            )
    return files


def write_bytes_once(path: Path, data: bytes, overwrite: bool) -> str:
    """Write a file unless an identical one is already there. Never silently replace a different one."""
    if path.exists():
        if path.read_bytes() == data:
            return "unchanged"
        if not overwrite:
            raise FileExistsError(
                f"{path} already exists with different content (another seed or generator version?). "
                "Delete the landed files first (reset=true in the load_data job), then fully refresh "
                "the pipeline, or pass overwrite=True."
            )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return "written"


def write_dataset(
    dataset: Dataset,
    out_dir: str | Path,
    batches: list[int] | None = None,
    overwrite: bool = False,
) -> dict:
    """Write the chosen batches (all by default) plus _meta/truth.json and _meta/manifest.json.

    Returns the manifest, with a status per file: written, unchanged or skipped.
    """
    out = Path(out_dir)
    files = plan_files(dataset)
    manifest = {
        "generator_version": dataset.truth["generator_version"],
        "seed": dataset.config.seed,
        "n_batches": dataset.config.n_batches,
        "files": [{k: v for k, v in f.items() if k != "data"} for f in files],
    }
    meta = {
        "_meta/truth.json": json.dumps(dataset.truth, indent=2).encode("utf-8") + b"\n",
        "_meta/manifest.json": json.dumps(manifest, indent=2).encode("utf-8") + b"\n",
    }

    result_files = []
    for f in files:
        if batches is not None and f["batch"] not in batches:
            status = "skipped"
        else:
            status = write_bytes_once(out / f["path"], f["data"], overwrite)
        result_files.append({k: v for k, v in f.items() if k != "data"} | {"status": status})
    for path, data in meta.items():
        status = write_bytes_once(out / path, data, overwrite)
        result_files.append({"path": path, "rows": 0, "status": status})
    return {**manifest, "files": result_files}
