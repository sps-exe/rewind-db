"""
Replay engine: rebuilds every balance from the events.

  full      reads every event
  snapshot  starts from the saved snapshot and reads only what came after it
  until     stops at a past moment, to show the ledger as it was then
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from datetime import datetime

from app.domain.models import LedgerState
from app.engine.errors import LedgerError, StoreUnavailable
from app.engine.event_store import get_store
from app.engine.projector import ProjectorSession
from app.engine.snapshot import load_snapshot, save_snapshot


@dataclass
class ReplayMetrics:
    mode: str
    duration_ms: float
    events_processed: int
    errors: list[str] = field(default_factory=list)

    @property
    def success(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict:
        return {
            **asdict(self),
            "duration_ms": round(self.duration_ms, 3),
            "success": self.success,
        }


def replay_full(until: datetime | None = None) -> tuple[LedgerState, ReplayMetrics]:
    ledger, metrics = _replay(LedgerState(), "full", until)
    if until is None and metrics.success and ledger.last_event_id:
        save_snapshot(ledger)
    return ledger, metrics


def replay_from_snapshot(until: datetime | None = None) -> tuple[LedgerState, ReplayMetrics]:
    snapshot = load_snapshot()
    if snapshot and not (until and snapshot.last_event_at > until):
        ledger, metrics = _replay(snapshot, "snapshot", until)
        if metrics.success:
            return ledger, metrics
    ledger, metrics = replay_full(until)
    metrics.mode = "snapshot_fallback"
    return ledger, metrics


def _replay(
    ledger: LedgerState, mode: str, until: datetime | None
) -> tuple[LedgerState, ReplayMetrics]:
    started = time.perf_counter()
    session = ProjectorSession(ledger=ledger)
    already_applied = ledger.total_events_processed
    errors: list[str] = []

    try:
        if already_applied:
            # Re-read the snapshot's last event to be sure it belongs to this list.
            events = get_store().read(already_applied - 1)
            if not events or events.pop(0).event_id != ledger.last_event_id:
                raise LedgerError("The snapshot does not match the events.")
        else:
            events = get_store().read()
        for event in events:
            if until is not None and event.occurred_at > until:
                break
            session.apply(event)
    except StoreUnavailable:
        raise
    except LedgerError as exc:
        # Stop at the first bad event: balances after it could not be trusted.
        errors.append(str(exc))

    return session.ledger, ReplayMetrics(
        mode=mode,
        duration_ms=(time.perf_counter() - started) * 1000,
        events_processed=session.ledger.total_events_processed - already_applied,
        errors=errors,
    )
