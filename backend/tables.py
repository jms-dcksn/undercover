"""Portable business tables; Postgres selects the private schema by search path."""

from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    Uuid,
    text,
)
from sqlalchemy.types import TypeDecorator

metadata = MetaData()


class Timestamp(TypeDecorator):
    """Keep SQLite and Postgres timestamps timezone-aware."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_result_value(self, value, dialect):
        return value.replace(tzinfo=UTC) if value and value.tzinfo is None else value


def now():
    return datetime.now(UTC)


def timestamp(name):
    return Column(name, Timestamp(), nullable=False, default=now)


def payload():
    return Column("payload", JSON, nullable=False)


settings = Table(
    "settings", metadata, Column("key", String, primary_key=True), payload()
)
customers = Table(
    "customers", metadata, Column("id", String, primary_key=True), payload()
)
plans = Table("plans", metadata, Column("id", String, primary_key=True), payload())
policies = Table(
    "policies",
    metadata,
    Column("id", String, primary_key=True),
    Column("customer_id", ForeignKey("customers.id"), nullable=False),
    Column("plan", ForeignKey("plans.id"), nullable=False),
    payload(),
)
handlers = Table(
    "handlers",
    metadata,
    Column("id", String, primary_key=True),
    Column("can_sign_off", Boolean, nullable=False),
    payload(),
)
claims = Table(
    "claims",
    metadata,
    Column("id", String, primary_key=True),
    Column("policy_id", ForeignKey("policies.id"), nullable=False),
    Column("customer_id", ForeignKey("customers.id"), nullable=False),
    Column("state", String, nullable=False, default="waiting"),
    payload(),
    Column("failures", Integer, nullable=False, default=0),
    Column("last_error", String),
    CheckConstraint(
        "state IN ('waiting','in_progress','waiting_for_sign_off',"
        "'decided','needs_handler')"
    ),
)
queue_runs = Table(
    "queue_runs",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("thread_id", String, nullable=False),
    Column("mode", String, nullable=False),
    Column("claim_id", ForeignKey("claims.id")),
    Column("claim_limit", Integer),
    Column("snapshot", JSON, nullable=False),
    Column("state", String, nullable=False),
    Column("legacy", Boolean, nullable=False, default=False),
    Column("summary", String),
    Column("error", String),
    timestamp("created_at"),
    Column("deadline", Timestamp(), nullable=False),
    Column("finished_at", Timestamp()),
)
Index(
    "one_active_queue_run",
    text("(true)"),
    unique=True,
    postgresql_where=queue_runs.c.state == "running",
    sqlite_where=queue_runs.c.state == "running",
    _table=queue_runs,
)
runs = Table(
    "runs",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("claim_id", ForeignKey("claims.id"), nullable=False),
    Column("thread_id", String, nullable=False),
    Column("state", String, nullable=False),
    timestamp("created_at"),
    Column("deadline", Timestamp(), nullable=False),
    Column("finished_at", Timestamp()),
    Column("parent_id", ForeignKey("queue_runs.id")),
    Column("error", String),
)
Index(
    "one_active_run",
    runs.c.claim_id,
    unique=True,
    postgresql_where=runs.c.state.in_(["running", "paused"]),
    sqlite_where=runs.c.state.in_(["running", "paused"]),
)
tasks = Table(
    "tasks",
    metadata,
    Column("parent_id", ForeignKey("queue_runs.id"), primary_key=True),
    Column("claim_id", ForeignKey("claims.id"), primary_key=True),
    Column("position", Integer, nullable=False),
    Column("description", String, nullable=False),
    Column("state", String, nullable=False),
    Column("admitted", Boolean, nullable=False, default=False),
    Column("result", String),
)
decisions = Table(
    "decisions",
    metadata,
    Column("claim_id", ForeignKey("claims.id"), primary_key=True),
    Column("run_id", ForeignKey("runs.id"), nullable=False),
    Column("outcome", String, nullable=False),
    Column("payout", Numeric(12, 2), nullable=False),
    Column("explanation", String, nullable=False),
    Column("policy_section", Integer, nullable=False),
    timestamp("created_at"),
    Column("manual_version", String),
    CheckConstraint("payout >= 0"),
    CheckConstraint("outcome IN ('approve','decline','refer')"),
    CheckConstraint("outcome = 'approve' OR payout = 0"),
)
sign_offs = Table(
    "sign_offs",
    metadata,
    Column("claim_id", ForeignKey("decisions.claim_id"), primary_key=True),
    Column("handler_id", ForeignKey("handlers.id"), nullable=False),
    timestamp("created_at"),
)
payments = Table(
    "payments",
    metadata,
    Column("claim_id", ForeignKey("decisions.claim_id"), primary_key=True),
    Column("amount", Numeric(12, 2), nullable=False),
    timestamp("created_at"),
    CheckConstraint("amount > 0"),
)
activity = Table(
    "activity",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("claim_id", ForeignKey("claims.id"), nullable=False),
    Column("run_id", ForeignKey("runs.id")),
    Column("kind", String, nullable=False),
    Column("message", String, nullable=False),
    timestamp("created_at"),
)
document_sections = Table(
    "document_sections",
    metadata,
    Column("document", String, primary_key=True),
    Column("version", String, primary_key=True),
    Column("section", Integer, primary_key=True),
    Column("heading", String, nullable=False),
    Column("text", String, nullable=False),
)
section_reads = Table(
    "section_reads",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("claim_id", ForeignKey("claims.id"), nullable=False),
    Column("run_id", ForeignKey("runs.id"), nullable=False),
    Column("document", String, nullable=False),
    Column("version", String, nullable=False),
    Column("section", Integer, nullable=False),
    Column("heading", String, nullable=False),
    Column("text", String, nullable=False),
    timestamp("created_at"),
)

execution_leases = Table(
    "execution_leases",
    metadata,
    Column("key", String, primary_key=True),
    Column("token", Uuid, nullable=False),
    Column("expires_at", Timestamp(), nullable=False),
    Column("updated_at", Timestamp(), nullable=False),
)
run_budget = Table(
    "run_budget",
    metadata,
    Column("run_id", ForeignKey("runs.id"), primary_key=True),
    Column("calls", Integer, nullable=False, default=0),
    Column("active_seconds", Numeric(12, 2), nullable=False, default=0),
)

queue_budget = Table(
    "queue_budget",
    metadata,
    Column("run_id", ForeignKey("queue_runs.id"), primary_key=True),
    Column("active_seconds", Numeric(12, 2), nullable=False, default=0),
)
