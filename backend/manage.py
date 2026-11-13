"""Explicit database initialization, seeding and destructive rebuild."""

import argparse
import json
from pathlib import Path

from sqlalchemy import select, text

from backend import checkpoint_cleanup, documents
from backend import tables as t
from backend.db import Connection, Row, clear, connect, database_url, insert_missing

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"


def initialize() -> None:
    """Create storage without changing existing business outcomes."""
    with connect() as connection:
        if connection.raw.dialect.name == "postgresql":
            connection.raw.execute(text("CREATE SCHEMA IF NOT EXISTS undercover"))
            connection.raw.execute(text("REVOKE ALL ON SCHEMA undercover FROM PUBLIC"))
        t.metadata.create_all(connection.raw)
        if connection.raw.dialect.name == "postgresql":
            connection.raw.exec_driver_sql(
                Path(__file__).with_name("schema.sql").read_text(),
                execution_options={"no_parameters": True},
            )
        documents.load(connection, DATA)


def insert_records(
    connection: Connection, table: str, records: list[Row], keys: dict[str, str]
) -> None:
    for record in records:
        insert_missing(
            connection,
            t.metadata.tables[table],
            {
                **{key: record[source] for key, source in keys.items()},
                "payload": record,
            },
        )


def seed() -> None:
    with connect() as connection:
        seed_records(connection)


def seed_records(connection: Connection) -> None:
    documents.load(connection, DATA)
    plans = json.loads((DATA / "plans.json").read_text())
    company = json.loads((DATA / "company.json").read_text())
    settings = {
        "company": {
            key: company[key]
            for key in (
                "name",
                "currency",
                "payout_approval_limit",
                "policy_wording_version",
            )
        },
        "plan_terms": {key: value for key, value in plans.items() if key != "plans"},
        "wording": {"text": (DATA / "policy_wording.md").read_text()},
    }
    insert_records(
        connection,
        "customers",
        json.loads((DATA / "customers.json").read_text()),
        {"id": "customer_id"},
    )
    insert_records(connection, "plans", plans["plans"], {"id": "plan"})
    insert_records(
        connection,
        "policies",
        json.loads((DATA / "policies.json").read_text()),
        {"id": "policy_id", "customer_id": "customer_id", "plan": "plan"},
    )
    insert_records(
        connection,
        "handlers",
        json.loads((DATA / "handlers.json").read_text()),
        {"id": "handler_id", "can_sign_off": "can_approve_over_limit"},
    )
    insert_records(
        connection,
        "claims",
        json.loads((DATA / "claims.json").read_text()),
        {"id": "claim_id", "policy_id": "policy_id", "customer_id": "customer_id"},
    )
    for key, value in settings.items():
        insert_missing(connection, t.settings, {"key": key, "payload": value})


def rebuild() -> None:
    """Clear business records; unique attempt threads isolate prior checkpoints."""
    initialize()
    with connect() as connection:
        threads = [
            row["thread_id"]
            for row in connection.execute(select(t.runs.c.thread_id)).fetchall()
        ]
        if connection.raw.dialect.name == "postgresql":
            checkpoint_cleanup.clear_postgres(connection)
        clear(connection)
        connection.execute(t.settings.delete().where(t.settings.c.key != "purpose"))
        seed_records(connection)
    checkpoint_cleanup.clear_sqlite(threads)


def initialize_test() -> None:
    if not database_url().startswith("sqlite"):
        raise RuntimeError("Tests require isolated SQLite storage.")
    with connect() as connection:
        if connection.raw.dialect.name != "sqlite":
            raise RuntimeError("Tests require isolated SQLite storage.")
    initialize()
    with connect() as connection:
        insert_missing(
            connection, t.settings, {"key": "purpose", "payload": {"value": "test"}}
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["init", "seed", "init-test", "rebuild"])
    command = parser.parse_args().command
    {
        "init": initialize,
        "seed": seed,
        "init-test": initialize_test,
        "rebuild": rebuild,
    }[command]()
    print(f"Database {command} complete.")


if __name__ == "__main__":
    main()
