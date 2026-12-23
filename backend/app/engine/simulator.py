"""
Failure lab: breaks a copy of the ledger on purpose and reports what happened.

The real event list is only read. Anything that needs writing happens in a
temporary file that is thrown away.
"""

from __future__ import annotations

import tempfile
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from app.domain.events import BaseEvent, MoneyWithdrawn
from app.engine.errors import AccountNotFound, Conflict, OrderingViolation
from app.engine.event_store import SqliteEventStore, get_store
from app.engine.ledger import full_stream_id, rebuild
from app.engine.validator import validate_ledger


@dataclass
class FailureResult:
    scenario: str
    injected: str          # what we did
    system_response: str   # what the bank did
    recovered: bool

    def to_dict(self) -> dict:
        return asdict(self)


def _load(account_id: str) -> tuple[list[BaseEvent], list[BaseEvent], str]:
    stream_id = full_stream_id(account_id)
    events = get_store().read()
    own = [e for e in events if e.stream_id == stream_id]
    if not own:
        raise AccountNotFound(f"There is no account called {account_id}.")
    return events, own, stream_id


def _too_short(scenario: str, needed: int) -> FailureResult:
    return FailureResult(
        scenario,
        "Nothing was changed.",
        f"This account needs at least {needed} events first. Move some money and try again.",
        False,
    )


def simulate_duplicate(account_id: str) -> FailureResult:
    events, own, stream_id = _load(account_id)
    session = rebuild(events)
    before = session.ledger.accounts[stream_id].balance
    session.apply(own[-1])
    after = session.ledger.accounts[stream_id].balance
    ok = before == after
    return FailureResult(
        "duplicate_event",
        "The account's last event was delivered a second time.",
        f"The bank had already seen that event, so it skipped it. The balance stayed ${after:,.2f}."
        if ok
        else f"The balance changed from ${before:,.2f} to ${after:,.2f}.",
        ok,
    )


def _is_refused(events: list[BaseEvent]) -> bool:
    try:
        rebuild(events)
    except OrderingViolation:
        return True
    return False


def simulate_out_of_order(account_id: str) -> FailureResult:
    _, own, _ = _load(account_id)
    if len(own) < 2:
        return _too_short("out_of_order", 2)
    refused = _is_refused([own[1], own[0], *own[2:]])
    return FailureResult(
        "out_of_order",
        "The account's first two events were swapped.",
        "The bank saw that the numbers were out of order and refused to go on."
        if refused
        else "The swap was not noticed.",
        refused,
    )


def simulate_missing_event(account_id: str) -> FailureResult:
    _, own, _ = _load(account_id)
    if len(own) < 3:
        return _too_short("missing_event", 3)
    refused = _is_refused([own[0], *own[2:]])
    return FailureResult(
        "missing_event",
        "The account's second event was taken out of the list.",
        "The bank saw the gap in the numbers and refused to go on."
        if refused
        else "The gap was not noticed.",
        refused,
    )


def simulate_state_corruption(account_id: str) -> FailureResult:
    events, _, stream_id = _load(account_id)
    session = rebuild(events)
    account = session.ledger.accounts[stream_id]
    correct = account.balance
    account.balance += Decimal("9999.99")
    noticed = not validate_ledger(session.ledger).is_valid
    rebuilt = rebuild(events).ledger.accounts[stream_id].balance
    ok = noticed and rebuilt == correct
    return FailureResult(
        "state_corruption",
        f"The balance in memory was changed from ${correct:,.2f} to ${account.balance:,.2f}.",
        "The bank noticed that its accounts held more than was ever paid in. "
        f"Rebuilding from the events gave ${rebuilt:,.2f} again."
        if ok
        else "The wrong balance was not noticed.",
        ok,
    )


def simulate_double_spend(account_id: str) -> FailureResult:
    """Two withdrawals of the whole balance, both decided before either is written."""
    events, own, stream_id = _load(account_id)
    session = rebuild(events)
    balance = session.ledger.accounts[stream_id].balance
    if balance == 0:
        return FailureResult(
            "double_spend",
            "Nothing was changed.",
            "This account is empty. Pick one with money in it.",
            False,
        )

    with tempfile.TemporaryDirectory() as folder:
        store = SqliteEventStore(Path(folder) / "copy.db")
        store.append(events, expected=0)
        winners = 0
        for _ in range(2):
            withdrawal = MoneyWithdrawn(
                event_id=str(uuid4()),
                stream_id=stream_id,
                version=session.next_version(stream_id),
                occurred_at=events[-1].occurred_at,
                amount=balance,
            )
            try:
                store.append([withdrawal], expected=len(events))
                winners += 1
            except Conflict:
                pass
        left = rebuild(store.read()).ledger.accounts[stream_id].balance

    ok = winners == 1 and left == 0
    return FailureResult(
        "double_spend",
        f"Two people saw ${balance:,.2f} and both tried to take all of it at the same moment.",
        "Only the first one was written. The second was refused because the list had changed."
        if ok
        else f"{winners} withdrawals were written.",
        ok,
    )
