"""
Failure lab: breaks a copy of the ledger on purpose and reports what happened.

The real event list is only read. Anything that needs writing happens in a
temporary file that is thrown away.

Each result also tells the story for the page: the broken list, every step the
bank took while reading it, and what would have happened without the check.
"""

from __future__ import annotations

import tempfile
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from app.domain.events import (
    AccountCreated,
    BaseEvent,
    MoneyDeposited,
    MoneyWithdrawn,
    TransferInitiated,
    TransferReceived,
)
from app.engine.errors import AccountNotFound, Conflict, OrderingViolation
from app.engine.event_store import SqliteEventStore, get_store
from app.engine.ledger import full_stream_id, rebuild
from app.engine.projector import ProjectorSession
from app.engine.validator import validate_ledger


@dataclass
class FailureResult:
    scenario: str
    injected: str          # what we did
    system_response: str   # what the bank did
    recovered: bool
    paper: list[dict] = field(default_factory=list)   # the account's moves, with the damage marked
    steps: list[dict] = field(default_factory=list)   # what the bank did, one line each
    without_check: str = ""                           # what a program without this check would do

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
        f"This account needs at least {needed} moves first. Move some money and try again.",
        False,
    )


def _money(amount: Decimal) -> str:
    return f"-${-amount:,.2f}" if amount < 0 else f"${amount:,.2f}"


def _change(event: BaseEvent) -> Decimal:
    """What an event does to its own account."""
    match event:
        case AccountCreated():
            return event.initial_balance
        case MoneyDeposited() | TransferReceived():
            return event.amount
        case MoneyWithdrawn() | TransferInitiated():
            return -event.amount
    return Decimal(0)


def _describe(event: BaseEvent) -> str:
    match event:
        case AccountCreated():
            return f"Opened with {_money(event.initial_balance)}"
        case MoneyDeposited():
            return f"Put in {_money(event.amount)}"
        case MoneyWithdrawn():
            return f"Took out {_money(event.amount)}"
        case TransferInitiated():
            return f"Sent {_money(event.amount)}"
        case TransferReceived():
            return f"Got {_money(event.amount)}"
    return "Account frozen"


def _row(event: BaseEvent, mark: str = "") -> dict:
    return {"number": event.version + 1, "text": _describe(event), "mark": mark}


def _step(kind: str, text: str) -> dict:
    return {"kind": kind, "text": text}


def _read(session: ProjectorSession, events: list[BaseEvent], stream_id: str) -> tuple[list[dict], bool]:
    """Reads events like a real replay and writes down what happened to one account."""
    steps = []
    for event in events:
        counted = session.ledger.total_events_processed
        number = event.version + 1
        try:
            session.apply(event)
        except OrderingViolation:
            expected = session.next_version(event.stream_id) + 1
            steps.append(_step("stop", f"Number {expected} should come next, but this is number {number}. Stop."))
            return steps, True
        if event.stream_id != stream_id:
            continue
        balance = _money(session.ledger.accounts[stream_id].balance)
        if session.ledger.total_events_processed == counted:
            steps.append(_step("skip", f"Number {number} again, with the same id. Already counted, so skip it. Still {balance}."))
        else:
            steps.append(_step("ok", f"Number {number}: {_describe(event).lower()}. That makes {balance}."))
    return steps, False


def simulate_duplicate(account_id: str) -> FailureResult:
    events, own, stream_id = _load(account_id)
    session = rebuild(events)
    before = session.ledger.accounts[stream_id].balance

    session = ProjectorSession()
    steps, _ = _read(session, [*events, own[-1]], stream_id)
    after = session.ledger.accounts[stream_id].balance
    ok = before == after
    return FailureResult(
        "duplicate_event",
        "The account's last move was delivered a second time.",
        f"The bank had already seen that move, so it skipped it. The balance stayed {_money(after)}."
        if ok
        else f"The balance changed from {_money(before)} to {_money(after)}.",
        ok,
        [*map(_row, own), _row(own[-1], "extra")],
        steps,
        f"The last move would count twice: {_money(before + _change(own[-1]))} instead of {_money(before)}.",
    )


def simulate_out_of_order(account_id: str) -> FailureResult:
    _, own, stream_id = _load(account_id)
    if len(own) < 2:
        return _too_short("out_of_order", 2)
    steps, refused = _read(ProjectorSession(), [own[1], own[0], *own[2:]], stream_id)
    return FailureResult(
        "out_of_order",
        "The account's first two moves were swapped.",
        "The bank saw that the numbers were out of order and refused to go on."
        if refused
        else "The swap was not noticed.",
        refused,
        [_row(own[1], "moved"), _row(own[0], "moved"), *map(_row, own[2:])],
        steps,
        "The history would show money moving in an account that was not open yet, and nobody would be told.",
    )


def simulate_missing_event(account_id: str) -> FailureResult:
    events, own, stream_id = _load(account_id)
    if len(own) < 3:
        return _too_short("missing_event", 3)
    correct = rebuild(events).ledger.accounts[stream_id].balance
    steps, refused = _read(ProjectorSession(), [own[0], *own[2:]], stream_id)
    return FailureResult(
        "missing_event",
        "The account's second move was taken out of the list.",
        "The bank saw the gap in the numbers and refused to go on."
        if refused
        else "The gap was not noticed.",
        refused,
        [_row(own[0]), _row(own[1], "gone"), *map(_row, own[2:])],
        steps,
        f"The balance would be {_money(correct - _change(own[1]))} instead of {_money(correct)}, with no warning.",
    )


def simulate_state_corruption(account_id: str) -> FailureResult:
    events, own, stream_id = _load(account_id)
    session = rebuild(events)
    account = session.ledger.accounts[stream_id]
    correct = account.balance
    account.balance += Decimal("9999.99")
    report = validate_ledger(session.ledger)
    noticed = not report.is_valid
    steps = [
        _step("note", f"Add up every account: {_money(report.total_balance)}."),
        _step("note", f"Money put in, minus money taken out: {_money(report.net_deposits)}."),
    ]
    if noticed:
        steps.append(_step("stop", "These two must be the same. They are not, so a balance is wrong."))
    steps.append(_step("note", "Forget the balances and read the list again from number 1."))
    fresh = ProjectorSession()
    steps += _read(fresh, events, stream_id)[0]
    rebuilt = fresh.ledger.accounts[stream_id].balance
    ok = noticed and rebuilt == correct
    return FailureResult(
        "state_corruption",
        f"The balance in memory was changed from {_money(correct)} to {_money(account.balance)}.",
        "The bank noticed that its accounts held more than was ever paid in. "
        f"Rebuilding from the moves gave {_money(rebuilt)} again."
        if ok
        else "The wrong balance was not noticed.",
        ok,
        [*map(_row, own), {"number": None, "text": f"Balance: {_money(account.balance)}", "mark": "fake"}],
        steps,
        f"The account would really have {_money(account.balance)} to spend.",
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

    number = session.next_version(stream_id) + 1
    paper = [*map(_row, own)]
    steps = [
        _step("note", f"Both look at the same moment. Both see {_money(balance)}, and both want to write number {number}."),
    ]
    with tempfile.TemporaryDirectory() as folder:
        store = SqliteEventStore(Path(folder) / "copy.db")
        store.append(events, expected=0)
        winners = 0
        for person in ("The first person", "The second person"):
            withdrawal = MoneyWithdrawn(
                event_id=str(uuid4()),
                stream_id=stream_id,
                version=number - 1,
                occurred_at=events[-1].occurred_at,
                amount=balance,
            )
            try:
                store.append([withdrawal], expected=len(events))
                winners += 1
                paper.append(_row(withdrawal, "first"))
                steps.append(_step("ok", f"{person} writes number {number}: took out {_money(balance)}."))
            except Conflict:
                paper.append(_row(withdrawal, "refused"))
                steps.append(_step("stop", f"{person} tries to write number {number} too. The list has changed since they looked, so this is refused."))
        left = rebuild(store.read()).ledger.accounts[stream_id].balance
    steps.append(_step("note", f"Add up the list again: {_money(left)} left."))

    ok = winners == 1 and left == 0
    return FailureResult(
        "double_spend",
        f"Two people saw {_money(balance)} and both tried to take all of it at the same moment.",
        "Only the first one was written. The second was refused because the list had changed."
        if ok
        else f"{winners} withdrawals were written.",
        ok,
        paper,
        steps,
        f"Both would get the money: {_money(balance * 2)} paid out, and the account would be at {_money(-balance)}.",
    )
