import importlib
import importlib.metadata
import io
import sqlite3

import pandas as pd
import yaml
from pydantic import BaseModel


def test_research_package_imports():
    modules = [
        "ingestion",
        "digital_twin",
        "personalization",
        "gamification",
        "governance",
        "interaction",
        "audit",
        "schemas",
        "persistence",
        "simulation",
    ]

    for module in modules:
        importlib.import_module(f"sa_dtag.{module}")

    assert importlib.metadata.version("sa-dtag")


def test_configuration_and_data_validation():
    class ExampleRecord(BaseModel):
        identifier: str
        version: int

    configuration = yaml.safe_load(
        "identifier: synthetic-001\nversion: 1"
    )

    record = ExampleRecord.model_validate(configuration)

    assert record.identifier == "synthetic-001"
    assert record.version == 1


def test_sqlite_transaction_support():
    connection = sqlite3.connect(":memory:")

    try:
        connection.execute(
            "CREATE TABLE records (id INTEGER PRIMARY KEY)"
        )
        connection.commit()

        connection.execute("BEGIN")
        connection.execute("INSERT INTO records VALUES (1)")
        connection.rollback()

        count = connection.execute(
            "SELECT COUNT(*) FROM records"
        ).fetchone()[0]

        assert count == 0

        connection.execute("BEGIN")
        connection.execute("INSERT INTO records VALUES (2)")
        connection.commit()

        count = connection.execute(
            "SELECT COUNT(*) FROM records"
        ).fetchone()[0]

        assert count == 1

    finally:
        connection.close()


def test_experimental_data_analysis():
    data = pd.DataFrame({"value": [1, 2, 3]})

    assert len(data) == 3
    assert data["value"].sum() == 6


def test_headless_visualization():
    import matplotlib

    matplotlib.use("Agg")

    import matplotlib.pyplot as plt

    figure, axis = plt.subplots()

    try:
        axis.plot([1, 2, 3], [1, 4, 9])

        output = io.BytesIO()
        figure.savefig(output, format="png")

        assert output.getvalue().startswith(b"\x89PNG")

    finally:
        plt.close(figure)
