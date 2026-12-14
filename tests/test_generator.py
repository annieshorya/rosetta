import json
import os
import subprocess
import sys

import pytest

from rosetta.generator import GeneratorConfig, generate, parse_batches, problem_count, write_dataset
from rosetta.generator.writer import FEEDS, plan_files


def checksums(dataset):
    return [(f["path"], f["rows"], f["sha256"]) for f in plan_files(dataset)]


def test_same_seed_gives_identical_files(small):
    again = generate(GeneratorConfig.small())
    assert checksums(again) == checksums(small)
    assert json.dumps(again.truth) == json.dumps(small.truth)


def test_different_seed_gives_different_data(small):
    other = generate(GeneratorConfig.small(seed=7))
    assert [c[2] for c in checksums(other)] != [c[2] for c in checksums(small)]


def test_every_injected_problem_appears(small):
    expected = small.truth["expected"]
    assert all(n > 0 for n in expected["quarantine_rows_by_rule"].values())
    assert all(n > 0 for n in expected["warning_failures"].values())


def test_problem_counts_follow_the_config(small):
    config, truth = small.config, small.truth
    n = config.n_customers
    assert len(truth["customers"]["rekeyed_duplicates"]) == problem_count(config.rekeyed_duplicate_rate, n)
    assert len(truth["customers"]["redelivered_cust_ids"]) == problem_count(config.redelivered_rate, n)
    assert len(truth["customers"]["invalid_email_customer_keys"]) == problem_count(config.invalid_email_rate, n)
    invoices = truth["invoices"]["clean_invoice_count"]
    assert len(truth["invoices"]["orphan_invoice_ids"]) == problem_count(config.orphan_invoice_rate, invoices)
    events = truth["usage"]["clean_event_count"]
    assert truth["usage"]["negative_quantity_rows"] == problem_count(config.bad_value_rate, events)


def test_batches_cover_every_row_exactly_once(small):
    files = plan_files(small)
    for feed in FEEDS:
        feed_files = [f for f in files if f["feed"] == feed.name]
        assert len(feed_files) == small.config.n_batches
        assert sum(f["rows"] for f in feed_files) == len(small.feeds[feed.name])


def test_files_use_lf_line_endings(small):
    for f in plan_files(small):
        assert b"\r\n" not in f["data"]


def test_loading_one_batch_then_all(tmp_path, small):
    first = write_dataset(small, tmp_path, batches=[1])
    assert {f["status"] for f in first["files"] if f.get("batch") == 1} == {"written"}
    assert {f["status"] for f in first["files"] if f.get("batch") == 2} == {"skipped"}

    rest = write_dataset(small, tmp_path)
    assert {f["status"] for f in rest["files"] if f.get("batch") == 1} == {"unchanged"}
    assert {f["status"] for f in rest["files"] if f.get("batch") == 2} == {"written"}
    assert (tmp_path / "_meta" / "truth.json").exists()


def test_a_different_dataset_never_silently_replaces_landed_files(tmp_path, small):
    write_dataset(small, tmp_path)
    with pytest.raises(FileExistsError):
        write_dataset(generate(GeneratorConfig.small(seed=7)), tmp_path)


def test_parse_batches():
    assert parse_batches("all", 3) is None
    assert parse_batches(" 2 ", 3) == [2]
    assert parse_batches("3,1", 3) == [1, 3]
    with pytest.raises(ValueError):
        parse_batches("4", 3)


def test_command_line(tmp_path, root):
    env = {**os.environ, "PYTHONPATH": str(root / "src")}
    completed = subprocess.run(
        [sys.executable, "-m", "rosetta.generator", "--out", str(tmp_path), "--size", "small"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "written" in completed.stdout
    assert (tmp_path / "crm" / "customers_batch_001.csv").exists()


def test_full_size_matches_the_design(full):
    expected = full.truth["expected"]
    assert expected["silver_rows"]["customer"] == 5_000
    assert 5_000 < expected["silver_rows"]["service"] < 7_000
    assert 50_000 < expected["silver_rows"]["invoice"] < 75_000
    assert 260_000 < expected["silver_rows"]["usage_event"] < 330_000
