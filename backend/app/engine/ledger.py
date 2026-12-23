"""
Write side: turns a request into events and adds them to the list.

Every write follows the same steps:
  1. rebuild the balances from the whole list
  2. apply the new events to them, which refuses anything the rules forbid
  3. append, only if nobody else has written since step 1; otherwise start again
"""

from __future__ import annotations

import random
import time
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4, uuid5

from app.domain.events import (
    AccountCreated,
    AccountFrozen,
    BaseEvent,
    MoneyDeposited,
    MoneyWithdrawn,
    TransferInitiated,
    TransferReceived,
)
from app.engine.errors import Conflict, LedgerError, LogDamaged, RequestReused, SameAccount
from app.engine.event_store import get_store
from app.engine.projector import ProjectorSession

STREAM_PREFIX = "account-"
MAX_TRIES = 50


def full_stream_id(account_id: str) -> str:
    return account_id if account_id.startswith(STREAM_PREFIX) else STREAM_PREFIX + account_id


def rebuild(events: list[BaseEvent]) -> ProjectorSession:
    session = ProjectorSession()
    for event in events:
        session.apply(event)
    return session


def _commit(request_id: UUID, *drafts: tuple[type[BaseEvent], str, dict]) -> list[BaseEvent]:
    """
    Each draft is (event class, account, fields). Event ids come from request_id,
    so sending the same request again finds the first result instead of repeating it.
    """
    ids = [str(uuid5(request_id, str(i))) for i in range(len(drafts))]

    # shortcut: every write reads the whole list, keep balances in memory past ~10,000 events
    for _ in range(MAX_TRIES):
        store = get_store()
        history = store.read()
        try:
            session = rebuild(history)
        except LedgerError as exc:
            raise LogDamaged(f"The event list does not add up, so no money can move. {exc}") from exc

        done = [e for e in history if e.event_id in ids]
        if done:
            stored = [
                (type(e), e.stream_id, {k: getattr(e, k) for k in fields})
                for e, (_, _, fields) in zip(done, drafts)
            ]
            if stored != list(drafts):
                raise RequestReused("This request_id was already used for something else.")
            return done

        # Times never repeat or go back, even if the computer's clock does,
        # so "the ledger at 10:32" always means one exact place in the list.
        now = datetime.now(timezone.utc)
        if history:
            now = max(now, history[-1].occurred_at + timedelta(microseconds=1))

        events = []
        for event_id, (cls, stream_id, fields) in zip(ids, drafts):
            event = cls(
                event_id=event_id,
                stream_id=stream_id,
                version=session.next_version(stream_id),
                occurred_at=now,
                **fields,
            )
            session.apply(event)
            events.append(event)

        try:
            store.append(events, expected=len(history))
            return events
        except Conflict:
            time.sleep(random.uniform(0, 0.02))

    raise Conflict("The bank is busy. Please try again.")


def create_account(owner, initial_balance, account_id=None, request_id=None) -> BaseEvent:
    request_id = request_id or uuid4()
    stream_id = full_stream_id(account_id or request_id.hex[:12])
    return _commit(
        request_id,
        (AccountCreated, stream_id, {"owner": owner, "initial_balance": initial_balance}),
    )[0]


def deposit(account_id, amount, request_id=None) -> BaseEvent:
    draft = (MoneyDeposited, full_stream_id(account_id), {"amount": amount})
    return _commit(request_id or uuid4(), draft)[0]


def withdraw(account_id, amount, request_id=None) -> BaseEvent:
    draft = (MoneyWithdrawn, full_stream_id(account_id), {"amount": amount})
    return _commit(request_id or uuid4(), draft)[0]


def transfer(source_id, target_id, amount, request_id=None) -> list[BaseEvent]:
    request_id = request_id or uuid4()
    source, target = full_stream_id(source_id), full_stream_id(target_id)
    if source == target:
        raise SameAccount("Pick two different accounts.")
    shared = {"amount": amount, "correlation_id": str(request_id)}
    return _commit(
        request_id,
        (TransferInitiated, source, {**shared, "target_account_id": target}),
        (TransferReceived, target, {**shared, "source_account_id": source}),
    )


def freeze(account_id, reason, request_id=None) -> BaseEvent:
    draft = (AccountFrozen, full_stream_id(account_id), {"reason": reason})
    return _commit(request_id or uuid4(), draft)[0]
