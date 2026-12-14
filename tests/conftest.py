from pathlib import Path

import pytest

from rosetta.generator import GeneratorConfig, generate

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def small():
    """200 customers: every problem appears at least once."""
    return generate(GeneratorConfig.small())


@pytest.fixture(scope="session")
def full():
    """The default dataset the pipeline loads (about 5,000 customers)."""
    return generate(GeneratorConfig())


@pytest.fixture(scope="session")
def root() -> Path:
    return ROOT
