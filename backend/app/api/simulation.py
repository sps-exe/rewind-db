"""
Failure lab API.

POST /simulate/seed          add three sample accounts
POST /simulate/crash         throw away the saved snapshot, so only the events are left
POST /simulate/duplicate     deliver an event twice
POST /simulate/out-of-order  swap two events
POST /simulate/missing       leave an event out
POST /simulate/corruption    change a balance in memory
POST /simulate/double-spend  two withdrawals of the same money

Everything except /seed and /crash works on a copy.
"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from app.engine import ledger, simulator
from app.engine.snapshot import delete_snapshot

router = APIRouter(prefix="/simulate", tags=["Failure lab"])


class AccountRequest(BaseModel):
    account_id: str


@router.post("/seed", status_code=201)
def seed_demo():
    alice, bob, carol = (
        ledger.create_account(owner, amount).stream_id
        for owner, amount in (("Alice", 1000), ("Bob", 500), ("Carol", 250))
    )
    ledger.deposit(alice, 200)
    ledger.transfer(alice, bob, 150)
    ledger.withdraw(bob, 80)
    ledger.transfer(bob, carol, 45)
    ledger.deposit(carol, 60)
    return {"seeded_accounts": [alice, bob, carol]}


@router.post("/crash")
def simulate_crash():
    delete_snapshot()
    return {
        "scenario": "crash",
        "injected": "The saved copy of the balances was deleted.",
        "system_response": "Only the list of events is left. The next replay reads all of it.",
        "recovered": True,
    }


@router.post("/duplicate")
def duplicate(body: AccountRequest):
    return simulator.simulate_duplicate(body.account_id).to_dict()


@router.post("/out-of-order")
def out_of_order(body: AccountRequest):
    return simulator.simulate_out_of_order(body.account_id).to_dict()


@router.post("/missing")
def missing(body: AccountRequest):
    return simulator.simulate_missing_event(body.account_id).to_dict()


@router.post("/corruption")
def corruption(body: AccountRequest):
    return simulator.simulate_state_corruption(body.account_id).to_dict()


@router.post("/double-spend")
def double_spend(body: AccountRequest):
    return simulator.simulate_double_spend(body.account_id).to_dict()
