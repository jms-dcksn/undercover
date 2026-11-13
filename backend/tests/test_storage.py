from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.pool import QueuePool

from backend import db, manage, queries
from backend import tables as t


def test_seed_is_repeatable_and_preserves_state(database):
    with db.connect() as connection:
        connection.execute(
            t.claims.update().where(t.claims.c.id == "CLM-1001").values(state="decided")
        )
        connection.execute(
            t.settings.insert().values(
                key="cents", payload={"items": [{"amount": "1000.01"}]}
            )
        )
    manage.initialize()
    manage.seed()
    assert len(queries.queue()) == 25
    assert queries.detail("CLM-1001").summary.state == "decided"
    with db.connect() as connection:
        row = connection.execute(
            select(t.settings.c.payload).where(t.settings.c.key == "cents")
        ).fetchone()
        assert Decimal(row["payload"]["items"][0]["amount"]) == Decimal("1000.01")


def test_seed_reads_only_allowed_files(database, monkeypatch):
    paths = []
    read = Path.read_text

    def tracked(path, *args, **kwargs):
        paths.append(path.name)
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", tracked)
    manage.seed()
    assert set(paths) == {
        "plans.json",
        "company.json",
        "customers.json",
        "policies.json",
        "handlers.json",
        "claims.json",
        "policy_wording.md",
        "instructions.md",
        "queue_instructions.md",
        "claims_manual.md",
    }


def test_rebuild_rolls_back_if_loading_fails(database, monkeypatch, tmp_path):
    with db.connect() as connection:
        connection.execute(
            t.claims.update().where(t.claims.c.id == "CLM-1001").values(state="decided")
        )
    monkeypatch.setattr(manage, "DATA", tmp_path)
    with pytest.raises(FileNotFoundError):
        manage.rebuild()
    assert queries.detail("CLM-1001").summary.state == "decided"
    assert len(queries.queue()) == 25


def test_rebuild_reloads_only_owned_records(database):
    with db.connect() as connection:
        connection.execute(t.claims.update().values(state="decided"))
    manage.rebuild()
    assert {claim.state for claim in queries.queue()} == {"waiting"}
    with db.connect() as connection:
        assert connection.execute(
            select(t.settings.c.payload).where(t.settings.c.key == "purpose")
        ).fetchone()["payload"] == {"value": "test"}


def test_database_selection_and_pool_bounds(monkeypatch):
    assert db.database_url().startswith("sqlite:")
    engine = db.engine("postgresql://postgres:synthetic@localhost/test")
    assert isinstance(engine.pool, QueuePool)
    assert engine.pool.size() == 4
    assert engine.pool._max_overflow == 0
    assert engine.url.drivername == "postgresql+psycopg"
    engine.dispose()
    monkeypatch.setenv("DATABASE_URL", "postgresql://postgres:synthetic@host/project")
    assert db.database_url().endswith("/project")
    with pytest.raises(RuntimeError, match="SQLite"):
        manage.initialize_test()


def test_portable_lock_and_money_compilation():
    statement = select(t.claims).where(t.claims.c.id == "x").with_for_update()
    assert "FOR UPDATE" in str(statement.compile(dialect=postgresql.dialect()))
    assert str(t.decisions.c.payout.type) == "NUMERIC(12, 2)"


@pytest.mark.parametrize("command", ["init", "seed", "init-test", "rebuild"])
def test_manage_command(command, database, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["manage", command])
    manage.main()
    assert f"Database {command} complete." in capsys.readouterr().out
