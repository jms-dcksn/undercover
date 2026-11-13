"""Deterministic payout arithmetic for covered claim lines."""

from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

from sqlalchemy import select

from backend import tables as t
from backend.actions import approval_limit
from backend.db import connect
from backend.records import lock_claim, required, setting
from payout_models import CalculationInput, Line, Payout, Step

MAXIMUM = {"trip_interruption": "trip_cancellation_max"}


def money(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def line_limit(line: Line, policy: dict, plan: dict, terms: dict) -> Decimal:
    match line.kind:
        case "item" | "electronics":
            limit = money(plan["per_item_limit"])
            if line.kind == "electronics" and "electronics_plus" in policy["add_ons"]:
                limit = money(
                    next(
                        add_on["electronics_per_item_limit"]
                        for add_on in terms["add_ons"]
                        if add_on["add_on"] == "electronics_plus"
                    )
                )
            return limit * line.quantity
        case "hotel":
            return Decimal(350) * ((len(policy["travelers"]) + 1) // 2) * line.nights
        case "meals_without_receipts":
            return (
                Decimal(35)
                * len(policy["travelers"])
                * (line.hours / 24).to_integral_value(rounding=ROUND_CEILING)
            )
        case _:
            return line.amount


def calculate(
    request: CalculationInput, policy: dict, plan: dict, terms: dict, limit: Decimal
) -> Payout:
    steps = []
    for line in request.lines:
        if line.kind != "cash":
            amount = min(line.amount, line_limit(line, policy, plan, terms))
            steps.append(Step(step=line.description, amount=money(amount)))
    cash = sum(
        (line.amount for line in request.lines if line.kind == "cash"), Decimal(0)
    )
    if cash:
        steps.append(
            Step(step="Cash, up to $100 in all", amount=min(cash, Decimal(100)))
        )
    total = sum((step.amount for step in steps), Decimal(0))
    if request.paid_by_others:
        steps.append(
            Step(
                step="Less what others paid or refunded", amount=-request.paid_by_others
            )
        )
        total -= request.paid_by_others
    if request.benefit in terms["deductible_applies_to"] and total > 0:
        deductible = min(money(plan["deductible"]), total)
        steps.append(Step(step="Less the deductible", amount=-deductible))
        total -= deductible
    maximum = money(plan[MAXIMUM.get(request.benefit, f"{request.benefit}_max")])
    if request.benefit in ("trip_cancellation", "trip_interruption"):
        maximum = min(maximum, money(policy["trip"]["trip_cost"]))
    if total > maximum:
        steps.append(
            Step(
                step="Less the amount over the benefit maximum", amount=maximum - total
            )
        )
        total = maximum
    if total < 0:
        steps.append(Step(step="Nothing is left to pay", amount=-total))
        total = Decimal(0)
    return Payout(calculation=steps, payout=money(total), needs_sign_off=total > limit)


def for_claim(claim_id: str, request: CalculationInput) -> Payout:
    with connect() as connection:
        claim = lock_claim(connection, claim_id)
        policy = required(
            connection.execute(
                select(t.policies.c.payload).where(
                    t.policies.c.id == claim["policy_id"]
                )
            ).fetchone(),
            "Policy",
        )["payload"]
        plan = required(
            connection.execute(
                select(t.plans.c.payload).where(t.plans.c.id == policy["plan"])
            ).fetchone(),
            "Plan",
        )["payload"]
        return calculate(
            request,
            policy,
            plan,
            setting(connection, "plan_terms"),
            approval_limit(connection),
        )
