"""
Query API: the read side. Nothing is cached, so every answer is rebuilt from the events.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter

from app.domain.models import LedgerState
from app.engine.errors import AccountNotFound, LogDamaged
from app.engine.event_store import get_store
from app.engine.ledger import full_stream_id
from app.engine.replay import ReplayMetrics, replay_from_snapshot, replay_full
from app.engine.validator import validate_ledger

router = APIRouter(prefix="/queries", tags=["Queries"])


@router.get("/state")
def get_full_state():
    ledger, metrics = replay_full()
    return {"state": ledger.to_dict(), "metrics": metrics.to_dict()}


@router.get("/state/{account_id}")
def get_account_state(account_id: str):
    ledger, metrics = replay_full()
    if not metrics.success:
        raise LogDamaged(metrics.errors[0])
    account = ledger.accounts.get(full_stream_id(account_id))
    if account is None:
        raise AccountNotFound(f"There is no account called {account_id}.")
    return account.to_dict()


@router.get("/events")
def get_events():
    events = [e.model_dump(mode="json") for e in get_store().read()]
    return {"event_count": len(events), "events": events}


@router.get("/events/{account_id}")
def get_account_events(account_id: str):
    stream_id = full_stream_id(account_id)
    events = [e.model_dump(mode="json") for e in get_store().read() if e.stream_id == stream_id]
    if not events:
        raise AccountNotFound(f"There is no account called {account_id}.")
    return {"stream_id": stream_id, "event_count": len(events), "events": events}


@router.get("/replay")
def trigger_replay(mode: Literal["full", "snapshot"] = "full", until: datetime | None = None):
    """`until` rebuilds the ledger as it was at that moment. A time without a zone is read as UTC."""
    if until and until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    ledger, metrics = replay_from_snapshot(until) if mode == "snapshot" else replay_full(until)
    return {"state": ledger.to_dict(), **_report(ledger, metrics)}


@router.get("/validate")
def validate():
    return _report(*replay_full())


def _report(ledger: LedgerState, metrics: ReplayMetrics) -> dict:
    return {
        "metrics": metrics.to_dict(),
        "validation": validate_ledger(ledger, metrics.errors).to_dict(),
    }
