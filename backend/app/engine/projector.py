"""
Projector: turns events into balances.

    apply(balances so far, next event) -> new balances

  1. Deterministic: no clock, no randomness, so the same events always give
     the same balances.
  2. Idempotent: an event_id seen before is skipped.
  3. Ordered: each account's events must arrive as version 0, 1, 2, ...
  4. Strict: an event that breaks a rule raises and changes nothing.

New requests go through the same `apply` before they are stored, so an event
that would fail on replay can never get into the list.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.domain.events import (
    AccountCreated,
    AccountFrozen,
    BaseEvent,
    MoneyDeposited,
    MoneyWithdrawn,
    TransferInitiated,
    TransferReceived,
)
from app.domain.models import AccountState, AccountStatus, LedgerState
from app.engine.errors import (
    AccountAlreadyFrozen,
    AccountExists,
    AccountNotFound,
    InsufficientFunds,
    OrderingViolation,
    TransferMismatch,
)


@dataclass
class ProjectorSession:
    """One replay run. Pass a ledger loaded from a snapshot to continue from it."""

    ledger: LedgerState = field(default_factory=LedgerState)
    _seen: set[str] = field(default_factory=set)

    def next_version(self, stream_id: str) -> int:
        account = self.ledger.accounts.get(stream_id)
        return account.version + 1 if account else 0

    def apply(self, event: BaseEvent) -> None:
        if event.event_id in self._seen:
            return

        expected = self.next_version(event.stream_id)
        if event.version != expected:
            raise OrderingViolation(
                f"{event.stream_id}: expected event number {expected}, got {event.version}."
            )

        _HANDLERS[type(event)](self.ledger, event)

        account = self.ledger.accounts[event.stream_id]
        account.version = event.version
        account.event_count = event.version + 1
        account.last_updated = event.occurred_at
        self._seen.add(event.event_id)
        self.ledger.total_events_processed += 1
        self.ledger.last_event_id = event.event_id
        self.ledger.last_event_at = event.occurred_at


def _apply_account_created(ledger: LedgerState, ev: AccountCreated) -> None:
    if ev.stream_id in ledger.accounts:
        raise AccountExists(f"{ev.stream_id} already exists.")
    ledger.accounts[ev.stream_id] = AccountState(
        account_id=ev.stream_id,
        owner=ev.owner,
        balance=ev.initial_balance,
        created_at=ev.occurred_at,
        last_updated=ev.occurred_at,
    )
    ledger.net_deposits += ev.initial_balance


def _apply_money_deposited(ledger: LedgerState, ev: MoneyDeposited) -> None:
    _active_account(ledger, ev.stream_id).balance += ev.amount
    ledger.net_deposits += ev.amount


def _apply_money_withdrawn(ledger: LedgerState, ev: MoneyWithdrawn) -> None:
    _account_with_funds(ledger, ev).balance -= ev.amount
    ledger.net_deposits -= ev.amount


def _apply_transfer_initiated(ledger: LedgerState, ev: TransferInitiated) -> None:
    _account_with_funds(ledger, ev).balance -= ev.amount
    ledger.open_transfers[ev.correlation_id] = ev.amount


def _apply_transfer_received(ledger: LedgerState, ev: TransferReceived) -> None:
    account = _active_account(ledger, ev.stream_id)
    if ledger.open_transfers.get(ev.correlation_id) != ev.amount:
        raise TransferMismatch(f"{ev.stream_id} received ${ev.amount} that was never sent.")
    del ledger.open_transfers[ev.correlation_id]
    account.balance += ev.amount


def _apply_account_frozen(ledger: LedgerState, ev: AccountFrozen) -> None:
    _active_account(ledger, ev.stream_id).status = AccountStatus.FROZEN


_HANDLERS = {
    AccountCreated: _apply_account_created,
    MoneyDeposited: _apply_money_deposited,
    MoneyWithdrawn: _apply_money_withdrawn,
    TransferInitiated: _apply_transfer_initiated,
    TransferReceived: _apply_transfer_received,
    AccountFrozen: _apply_account_frozen,
}


def _active_account(ledger: LedgerState, account_id: str) -> AccountState:
    account = ledger.accounts.get(account_id)
    if account is None:
        raise AccountNotFound(f"There is no account called {account_id}.")
    if account.status != AccountStatus.ACTIVE:
        raise AccountAlreadyFrozen(f"{account.owner}'s account is frozen, so its money cannot move.")
    return account


def _account_with_funds(
    ledger: LedgerState, ev: MoneyWithdrawn | TransferInitiated
) -> AccountState:
    account = _active_account(ledger, ev.stream_id)
    if account.balance < ev.amount:
        raise InsufficientFunds(
            f"{account.owner} has ${account.balance:,.2f}, which is less than ${ev.amount:,.2f}."
        )
    return account
