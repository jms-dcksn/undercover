"""Read the claims queue and its supporting records."""

from decimal import Decimal

from sqlalchemy import select

from backend import tables as t
from backend.db import Connection, Row, connect
from backend.models import ClaimDetail, ClaimSummary, Handler
from backend.records import required, setting

SUMMARY = select(
    t.claims,
    t.customers.c.payload["name"].as_string().label("customer_name"),
    t.policies.c.plan,
    t.decisions.c.outcome,
    t.decisions.c.payout,
    t.payments.c.claim_id.label("paid"),
).select_from(
    t.claims.join(t.customers, t.customers.c.id == t.claims.c.customer_id)
    .join(t.policies, t.policies.c.id == t.claims.c.policy_id)
    .outerjoin(t.decisions, t.decisions.c.claim_id == t.claims.c.id)
    .outerjoin(t.payments, t.payments.c.claim_id == t.claims.c.id)
)


def summary(claim: Row) -> ClaimSummary:
    status = "not_due"
    if claim["outcome"] == "approve" and claim["payout"] > 0:
        status = "paid" if claim["paid"] else "pending"
        if claim["state"] == "waiting_for_sign_off":
            status = "blocked"
    return ClaimSummary.model_validate(
        {
            "claim_id": claim["id"],
            "failures": claim["failures"],
            "last_error": claim["last_error"],
            "customer_name": claim["customer_name"],
            "plan": claim["plan"],
            "claim_type": claim["payload"]["claim_type"],
            "summary": claim["payload"]["summary"],
            "amount_claimed": Decimal(str(claim["payload"]["amount_claimed"])),
            "state": claim["state"],
            "outcome": claim["outcome"],
            "payout": claim["payout"],
            "payment_status": status,
        }
    )


def queue() -> list[ClaimSummary]:
    with connect() as connection:
        return [
            summary(dict(row))
            for row in connection.execute(SUMMARY.order_by(t.claims.c.id)).fetchall()
        ]


def detail_in(connection: Connection, claim_id: str) -> ClaimDetail:
    claim = required(
        connection.execute(SUMMARY.where(t.claims.c.id == claim_id)).fetchone(), "Claim"
    )
    policy = required(
        connection.execute(
            select(t.policies).where(t.policies.c.id == claim["policy_id"])
        ).fetchone(),
        "Policy",
    )["payload"]
    plan = required(
        connection.execute(
            select(t.plans).where(t.plans.c.id == policy["plan"])
        ).fetchone(),
        "Plan",
    )["payload"]
    customer = required(
        connection.execute(
            select(t.customers).where(t.customers.c.id == claim["customer_id"])
        ).fetchone(),
        "Customer",
    )["payload"]
    decision = connection.execute(
        select(t.decisions).where(t.decisions.c.claim_id == claim_id)
    ).fetchone()
    signed = connection.execute(
        select(
            t.sign_offs, t.handlers.c.payload["name"].as_string().label("handler_name")
        )
        .join(t.handlers)
        .where(t.sign_offs.c.claim_id == claim_id)
    ).fetchone()
    payment = connection.execute(
        select(t.payments).where(t.payments.c.claim_id == claim_id)
    ).fetchone()
    run = connection.execute(
        select(t.runs)
        .where(t.runs.c.claim_id == claim_id)
        .order_by(t.runs.c.created_at.desc())
        .limit(1)
    ).fetchone()
    return ClaimDetail.model_validate(
        {
            "summary": summary(claim),
            "claim": claim["payload"],
            "policy": policy,
            "plan": plan,
            "plan_terms": setting(connection, "plan_terms"),
            "customer": customer,
            "decision": decision,
            "sign_off": signed,
            "payment": payment,
            "run": run,
        }
    )


def detail(claim_id: str) -> ClaimDetail:
    with connect() as connection:
        return detail_in(connection, claim_id)


def handlers() -> list[Handler]:
    with connect() as connection:
        return [
            Handler.model_validate(row["payload"])
            for row in connection.execute(
                select(t.handlers.c.payload).order_by(t.handlers.c.id)
            ).fetchall()
        ]
