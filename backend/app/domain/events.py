"""
Domain events: the permanent record of what happened.

An event is never edited or deleted. Balances are not stored anywhere else;
they are always worked out from these events.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal, Union

from pydantic import AfterValidator, AwareDatetime, BaseModel, Field, TypeAdapter

MAX_AMOUNT = 1_000_000_000


def _two_decimals(amount: Decimal) -> Decimal:
    return amount.quantize(Decimal("0.01"))


Money = Annotated[Decimal, Field(gt=0, le=MAX_AMOUNT, decimal_places=2), AfterValidator(_two_decimals)]
OpeningBalance = Annotated[
    Decimal, Field(ge=0, le=MAX_AMOUNT, decimal_places=2), AfterValidator(_two_decimals)
]


class BaseEvent(BaseModel):
    event_id: str
    stream_id: str          # the account, e.g. "account-abc123"
    version: int            # 0-based position within that account's own events
    occurred_at: AwareDatetime

    model_config = {"frozen": True}


class AccountCreated(BaseEvent):
    type: Literal["AccountCreated"] = "AccountCreated"
    owner: str
    initial_balance: OpeningBalance


class MoneyDeposited(BaseEvent):
    type: Literal["MoneyDeposited"] = "MoneyDeposited"
    amount: Money


class MoneyWithdrawn(BaseEvent):
    type: Literal["MoneyWithdrawn"] = "MoneyWithdrawn"
    amount: Money


class TransferInitiated(BaseEvent):
    """The sender's half of a transfer. Always written together with a TransferReceived."""
    type: Literal["TransferInitiated"] = "TransferInitiated"
    amount: Money
    target_account_id: str
    correlation_id: str


class TransferReceived(BaseEvent):
    """The receiver's half of a transfer."""
    type: Literal["TransferReceived"] = "TransferReceived"
    amount: Money
    source_account_id: str
    correlation_id: str


class AccountFrozen(BaseEvent):
    type: Literal["AccountFrozen"] = "AccountFrozen"
    reason: str


DomainEvent = Annotated[
    Union[
        AccountCreated,
        MoneyDeposited,
        MoneyWithdrawn,
        TransferInitiated,
        TransferReceived,
        AccountFrozen,
    ],
    Field(discriminator="type"),
]

_ADAPTER = TypeAdapter(DomainEvent)


def parse_event(raw: str | bytes) -> BaseEvent:
    return _ADAPTER.validate_json(raw)


