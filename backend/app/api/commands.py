"""
Command API: the write side. Each call adds events and returns what was written.
Balances are read separately, from /queries.

`request_id` is optional. Send the same one again after a lost reply and the
money moves only once.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, Field, StringConstraints

from app.domain.events import Money, OpeningBalance
from app.engine import ledger

router = APIRouter(prefix="/commands", tags=["Commands"])

AccountId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9-]{1,48}$")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]


class Request(BaseModel):
    request_id: UUID | None = None


class CreateAccountRequest(Request):
    owner: Name
    initial_balance: OpeningBalance = Field(default=0, validate_default=True)
    account_id: AccountId | None = None


class AmountRequest(Request):
    amount: Money


class TransferRequest(AmountRequest):
    target_account_id: AccountId


class FreezeRequest(Request):
    reason: Annotated[str, StringConstraints(max_length=200)] = "Administrative freeze"


@router.post("/accounts", status_code=201)
def create_account(body: CreateAccountRequest):
    event = ledger.create_account(
        body.owner, body.initial_balance, body.account_id, body.request_id
    )
    return {"account_id": event.stream_id, "event_id": event.event_id, "version": event.version}


@router.post("/accounts/{account_id}/deposit", status_code=201)
def deposit(account_id: str, body: AmountRequest):
    event = ledger.deposit(account_id, body.amount, body.request_id)
    return {"event_id": event.event_id, "version": event.version}


@router.post("/accounts/{account_id}/withdraw", status_code=201)
def withdraw(account_id: str, body: AmountRequest):
    event = ledger.withdraw(account_id, body.amount, body.request_id)
    return {"event_id": event.event_id, "version": event.version}


@router.post("/accounts/{account_id}/transfer", status_code=201)
def transfer(account_id: str, body: TransferRequest):
    debit, credit = ledger.transfer(
        account_id, body.target_account_id, body.amount, body.request_id
    )
    return {
        "correlation_id": debit.correlation_id,
        "debit_event_id": debit.event_id,
        "credit_event_id": credit.event_id,
    }


@router.post("/accounts/{account_id}/freeze", status_code=201)
def freeze_account(account_id: str, body: FreezeRequest):
    event = ledger.freeze(account_id, body.reason, body.request_id)
    return {"event_id": event.event_id, "version": event.version}
