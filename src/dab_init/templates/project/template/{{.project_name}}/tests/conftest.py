"""Shared test setup.

Tests in tests/common need no Spark and run anywhere, offline.
Tests that take the `spark` fixture run on Databricks through Databricks Connect: on serverless compute of
your default profile locally (`databricks auth login`), and of the dev workspace in pull-request checks.
Set DATABRICKS_CLUSTER_ID to use a cluster instead.
"""

import csv
import json
import os
from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


@pytest.fixture(scope="session")
def spark():
    """A Spark session on Databricks."""
    connect = pytest.importorskip("databricks.connect", reason="databricks-connect is not installed")
    builder = connect.DatabricksSession.builder
    if not os.environ.get("DATABRICKS_CLUSTER_ID"):
        builder = builder.serverless(True)
    return builder.getOrCreate()


@pytest.fixture
def load_fixture(spark):
    """load_fixture("orders.csv") -> a DataFrame from fixtures/ (.csv with a header row, or JSON lines)."""

    def _load(name: str):
        path = FIXTURES / name
        with path.open(encoding="utf-8", newline="") as f:
            if path.suffix == ".csv":
                rows = list(csv.DictReader(f))
            else:
                rows = [json.loads(line) for line in f if line.strip()]
        return spark.createDataFrame(rows)

    return _load
