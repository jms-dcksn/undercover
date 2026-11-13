from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend import tables as t
from backend.db import connect
from backend.main import app
from backend.payout import CalculationInput, Line, calculate
from backend.records import setting

client = TestClient(app)


def line(amount="1000.00", kind="expense", quantity=1, nights=0, hours="0"):
    return {
        "description": "Covered expense",
        "amount": amount,
        "kind": kind,
        "quantity": quantity,
        "nights": nights,
        "hours": hours,
    }


@pytest.fixture
def terms(database):
    with connect() as connection:
        return (
            connection.execute(
                select(t.policies.c.payload).where(t.policies.c.id == "POL-2001")
            ).fetchone()["payload"],
            connection.execute(
                select(t.plans.c.payload).where(t.plans.c.id == "premium")
            ).fetchone()["payload"],
            setting(connection, "plan_terms"),
        )


@pytest.mark.parametrize(
    ("benefit", "expected"),
    [
        ("trip_cancellation", "5000.00"),
        ("trip_interruption", "5000.00"),
        ("trip_delay", "800.00"),
        ("baggage_delay", "300.00"),
        ("baggage", "1500.00"),
        ("passport", "250.00"),
        ("emergency_medical", "99950.00"),
    ],
)
def test_benefit_limits(terms, benefit, expected):
    policy, plan, config = terms
    policy["trip"]["trip_cost"] = 10000
    request = CalculationInput(
        benefit=benefit,
        lines=[Line.model_validate(line("100000.00"))],
        paid_by_others=Decimal("0"),
    )
    assert calculate(request, policy, plan, config, Decimal(1000)).payout == Decimal(
        expected
    )


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        (line("900", "item", 2), "550.00"),
        (line("900", "electronics"), "250.00"),
        (line("300", "cash"), "50.00"),
        (line("900", "hotel", nights=1), "300.00"),
        (line("900", "meals_without_receipts", hours="25"), "90.00"),
    ],
)
def test_line_limits(terms, item, expected):
    policy, plan, config = terms
    policy["travelers"] = ["One", "Two"]
    policy["add_ons"] = []
    request = CalculationInput(
        benefit="baggage",
        lines=[Line.model_validate(item)],
        paid_by_others=Decimal("0"),
    )
    assert calculate(request, policy, plan, config, Decimal(1000)).payout == Decimal(
        expected
    )


def test_electronics_cash_reimbursements_and_zero(terms):
    policy, plan, config = terms
    policy["add_ons"] = ["electronics_plus"]
    request = CalculationInput(
        benefit="baggage",
        lines=[
            Line.model_validate(item)
            for item in [
                line("1500", "electronics"),
                line("90", "cash"),
                line("90", "cash"),
            ]
        ],
        paid_by_others=Decimal("50.01"),
    )
    assert calculate(request, policy, plan, config, Decimal(1000)).payout == Decimal(
        "1199.99"
    )
    request.paid_by_others = Decimal("2000")
    assert calculate(request, policy, plan, config, Decimal(1000)).payout == 0
    request = CalculationInput(
        benefit="trip_interruption",
        lines=[Line.model_validate(line("2000"))],
        paid_by_others=Decimal("0"),
    )
    policy["trip"]["trip_cost"] = 1234.56
    assert calculate(request, policy, plan, config, Decimal(1000)).payout == Decimal(
        "1234.56"
    )


def test_payout_api_settings_and_validation(database):
    path = "/api/claims/CLM-1001/payout-calculation"
    body = {
        "benefit": "emergency_medical",
        "lines": [line("1250.01")],
        "paid_by_others": "0",
    }
    assert client.post(path, json=body).json()["needs_sign_off"]
    with connect() as connection:
        row = connection.execute(
            select(t.settings.c.payload).where(t.settings.c.key == "company")
        ).fetchone()
        connection.execute(
            t.settings.update()
            .where(t.settings.c.key == "company")
            .values(payload={**row["payload"], "payout_approval_limit": 2000})
        )
    assert not client.post(path, json=body).json()["needs_sign_off"]
    assert (
        client.post(path.replace("CLM-1001", "missing"), json=body).status_code == 404
    )
    for invalid in ("-1", "NaN", "Infinity"):
        body["lines"] = [line(invalid)]
        assert client.post(path, json=body).status_code == 422
    body["lines"] = [line(quantity=0)]
    assert client.post(path, json=body).status_code == 422
    assert (
        client.post(path, json={"benefit": "passport", "lines": []}).status_code == 422
    )
