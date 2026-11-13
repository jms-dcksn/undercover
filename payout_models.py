"""Shared HTTP/tool contracts for payout calculations."""

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, Field

type Money = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]
type Text = Annotated[str, Field(min_length=1, max_length=4000)]

type Benefit = Literal[
    "trip_cancellation",
    "trip_interruption",
    "trip_delay",
    "baggage_delay",
    "baggage",
    "passport",
    "emergency_medical",
]


class Line(BaseModel):
    """One covered expense; a pair or set counts as one item."""

    description: Text
    amount: Money
    quantity: Annotated[int, Field(ge=1, strict=True)]
    kind: Literal[
        "item", "electronics", "cash", "expense", "hotel", "meals_without_receipts"
    ]
    nights: Annotated[int, Field(ge=0, strict=True)]
    hours: Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]


class CalculationInput(BaseModel):
    benefit: Benefit
    lines: Annotated[list[Line], Field(max_length=1000)]
    paid_by_others: Money


class Step(BaseModel):
    step: str
    amount: Decimal


class Payout(BaseModel):
    calculation: list[Step]
    payout: Money
    needs_sign_off: bool
