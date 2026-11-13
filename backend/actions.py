"""Transactional decisions, handler sign-off and simulated payments."""

from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select

from backend import queries
from backend import tables as t
from backend.db import Connection, connect
from backend.models import (
    ClaimDetail,
    DecisionInput,
    PaymentInput,
    SignOffInput,
    SignOffRecord,
)
from backend.records import active_run, activity, lock_claim, required, setting


def approval_limit(connection: Connection) -> Decimal:
    return Decimal(str(setting(connection, "company")["payout_approval_limit"]))


def decide(claim_id: str, request: DecisionInput) -> ClaimDetail:
    """Record once; identical replay returns the current claim."""
    with connect() as connection:
        claim = lock_claim(connection, claim_id)
        stored = connection.execute(
            select(t.decisions).where(t.decisions.c.claim_id == claim_id)
        ).fetchone()
        if stored:
            if any(stored[key] != value for key, value in request.model_dump().items()):
                raise HTTPException(409, "The claim already has a different decision.")
            return queries.detail_in(connection, claim_id)
        active_run(connection, claim_id, request.run_id)
        if claim["state"] != "in_progress":
            raise HTTPException(409, "Only the active claim run can decide.")
        if (
            f"## {request.policy_section}. "
            not in setting(connection, "wording")["text"]
        ):
            raise HTTPException(422, "The cited policy section does not exist.")
        state = "decided"
        if request.outcome == "approve" and request.payout > approval_limit(connection):
            state = "waiting_for_sign_off"
        connection.execute(
            t.decisions.insert().values(
                claim_id=claim_id,
                **request.model_dump(),
                manual_version=setting(connection, "manual_version")["version"],
            )
        )
        connection.execute(
            t.claims.update().where(t.claims.c.id == claim_id).values(state=state)
        )
        activity(
            connection,
            claim_id,
            request.run_id,
            "decision",
            f"Decision recorded: {request.outcome}, ${request.payout:,.2f}; "
            f"policy section {request.policy_section}.",
        )
        return queries.detail_in(connection, claim_id)


def sign_off(claim_id: str, request: SignOffInput) -> SignOffRecord:
    """Save handler approval; execution resumes only after this commits."""
    with connect() as connection:
        lock_claim(connection, claim_id)
        decision = required(
            connection.execute(
                select(t.decisions).where(t.decisions.c.claim_id == claim_id)
            ).fetchone(),
            "Decision",
        )
        if decision["outcome"] != "approve" or decision["payout"] <= approval_limit(
            connection
        ):
            raise HTTPException(409, "This decision does not require sign-off.")
        handler = required(
            connection.execute(
                select(t.handlers).where(t.handlers.c.id == request.handler_id)
            ).fetchone(),
            "Handler",
        )
        if not handler["can_sign_off"]:
            raise HTTPException(403, "This handler cannot sign off over-limit payouts.")
        row = connection.execute(
            select(t.sign_offs).where(t.sign_offs.c.claim_id == claim_id)
        ).fetchone()
        if row:
            if row["handler_id"] != request.handler_id:
                raise HTTPException(409, "A different handler already signed off.")
        else:
            row = connection.execute(
                t.sign_offs.insert()
                .values(claim_id=claim_id, handler_id=request.handler_id)
                .returning(t.sign_offs)
            ).fetchone()
            connection.execute(
                t.claims.update()
                .where(t.claims.c.id == claim_id)
                .values(state="in_progress")
            )
            activity(
                connection,
                claim_id,
                decision["run_id"],
                "sign_off",
                f"{handler['payload']['name']} signed off the approved payout.",
            )
        return SignOffRecord.model_validate(
            {**required(row, "Sign-off"), "handler_name": handler["payload"]["name"]}
        )


def pay(claim_id: str, request: PaymentInput) -> ClaimDetail:
    with connect() as connection:
        lock_claim(connection, claim_id)
        return pay_in(connection, claim_id, request)


def pay_in(connection: Connection, claim_id: str, request: PaymentInput) -> ClaimDetail:
    decision = connection.execute(
        select(t.decisions).where(t.decisions.c.claim_id == claim_id)
    ).fetchone()
    if not decision or decision["outcome"] != "approve" or decision["payout"] <= 0:
        raise HTTPException(409, "A positive approved payout is required.")
    if request.amount != decision["payout"]:
        raise HTTPException(409, "Payment must equal the full approved payout.")
    signed = connection.execute(
        select(t.sign_offs).where(t.sign_offs.c.claim_id == claim_id)
    ).fetchone()
    if decision["payout"] > approval_limit(connection) and not signed:
        raise HTTPException(409, "A handler must sign off before payment.")
    paid = connection.execute(
        select(t.payments).where(t.payments.c.claim_id == claim_id)
    ).fetchone()
    if not paid:
        connection.execute(
            t.payments.insert().values(claim_id=claim_id, amount=request.amount)
        )
        connection.execute(
            t.claims.update().where(t.claims.c.id == claim_id).values(state="decided")
        )
        activity(
            connection,
            claim_id,
            decision["run_id"],
            "payment",
            f"Simulated payment recorded: ${request.amount:,.2f}.",
        )
    return queries.detail_in(connection, claim_id)


def pay_scoped(claim_id: str, run_id: UUID, request: PaymentInput) -> ClaimDetail:
    with connect() as connection:
        lock_claim(connection, claim_id)
        active_run(connection, claim_id, run_id)
        return pay_in(connection, claim_id, request)
