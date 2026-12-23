"""
Event stores: where the events are kept, in one ordered, append-only list.

Every account shares the same list, so both halves of a transfer are written
in one step, and a check made against the list cannot be undone by a write to
another account.

Both stores offer the same two calls:
    read(start)               events from position `start` onwards
    append(events, expected)  add all of them or none; raises Conflict unless
                              the list is exactly `expected` events long

ESDB_CONNECTION_STRING set    -> EventStoreDB
otherwise                     -> a single SQLite file (LEDGER_FILE)
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from uuid import UUID

from pydantic import ValidationError

from app.domain.events import BaseEvent, parse_event
from app.engine.errors import Conflict, LogDamaged, StoreUnavailable

LEDGER_STREAM = "ledger"


def _parse(raw: str | bytes, position: int) -> BaseEvent:
    try:
        return parse_event(raw)
    except ValidationError as exc:
        raise LogDamaged(f"Event {position + 1} in the list cannot be read.") from exc


class SqliteEventStore:
    """
    SQLite makes each append all-or-nothing, even if the power goes mid-write.

    Each row also carries a hash of itself and the row before it, so an edited,
    removed or reordered row is noticed when the list is read.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        try:
            con.execute("PRAGMA synchronous=FULL")
            con.execute(
                "CREATE TABLE IF NOT EXISTS events ("
                "position INTEGER PRIMARY KEY, event_id TEXT UNIQUE NOT NULL, "
                "data TEXT NOT NULL, hash TEXT NOT NULL)"
            )
        except sqlite3.Error:
            con.close()
            raise
        return con

    def read(self, start: int = 0) -> list[BaseEvent]:
        try:
            with closing(self._connect()) as con:
                rows = con.execute(
                    "SELECT position, data, hash FROM events WHERE position >= ? ORDER BY position",
                    (max(start - 1, 0),),
                ).fetchall()
        except sqlite3.OperationalError as exc:
            raise StoreUnavailable(f"The event file cannot be opened: {exc}") from exc
        except sqlite3.DatabaseError as exc:
            raise LogDamaged("The event file is damaged.") from exc

        events = []
        previous = ""
        if start > 0 and rows and rows[0][0] == start - 1:
            previous = rows.pop(0)[2]
        for expected, (position, data, stored) in enumerate(rows, start):
            if position != expected or _hash(previous, data) != stored:
                raise LogDamaged(f"Event {expected + 1} in the list was changed or removed.")
            events.append(_parse(data, position))
            previous = stored
        return events

    def append(self, events: list[BaseEvent], expected: int) -> None:
        try:
            with closing(self._connect()) as con, con:
                con.execute("BEGIN IMMEDIATE")
                count, last = con.execute("SELECT COUNT(*), MAX(position) FROM events").fetchone()
                if count != expected or last != (expected - 1 if expected else None):
                    raise Conflict("Someone else changed the ledger at the same moment.")
                row = con.execute(
                    "SELECT hash FROM events WHERE position = ?", (expected - 1,)
                ).fetchone()
                previous = row[0] if row else ""
                for position, event in enumerate(events, expected):
                    data = event.model_dump_json()
                    previous = _hash(previous, data)
                    con.execute(
                        "INSERT INTO events VALUES (?, ?, ?, ?)",
                        (position, event.event_id, data, previous),
                    )
        except sqlite3.OperationalError as exc:
            raise StoreUnavailable(f"The event file cannot be written: {exc}") from exc
        except sqlite3.DatabaseError as exc:
            raise LogDamaged("The event file is damaged.") from exc


def _hash(previous: str, data: str) -> str:
    return hashlib.sha256((previous + data).encode()).hexdigest()


class EventStoreDbStore:
    """Keeps the list in one EventStoreDB stream; a multi-event append is atomic there too."""

    def __init__(self, uri: str) -> None:
        from esdbclient import EventStoreDBClient

        try:
            self.client = EventStoreDBClient(uri=uri)
        except Exception as exc:
            raise StoreUnavailable("EventStoreDB cannot be reached.") from exc

    def read(self, start: int = 0) -> list[BaseEvent]:
        from esdbclient import exceptions

        try:
            recorded = self.client.get_stream(LEDGER_STREAM, stream_position=start)
        except exceptions.NotFound:
            return []
        except exceptions.EventStoreDBClientException as exc:
            raise StoreUnavailable("EventStoreDB cannot be reached.") from exc
        return [_parse(r.data, r.stream_position) for r in recorded]

    def append(self, events: list[BaseEvent], expected: int) -> None:
        from esdbclient import NewEvent, StreamState, exceptions

        try:
            self.client.append_to_stream(
                LEDGER_STREAM,
                current_version=expected - 1 if expected else StreamState.NO_STREAM,
                events=[
                    NewEvent(id=UUID(e.event_id), type=e.type, data=e.model_dump_json().encode())
                    for e in events
                ],
            )
        except exceptions.WrongCurrentVersion as exc:
            raise Conflict("Someone else changed the ledger at the same moment.") from exc
        except exceptions.EventStoreDBClientException as exc:
            raise StoreUnavailable("EventStoreDB cannot be reached.") from exc


@lru_cache(maxsize=1)
def get_store() -> SqliteEventStore | EventStoreDbStore:
    uri = os.getenv("ESDB_CONNECTION_STRING")
    if uri:
        return EventStoreDbStore(uri)
    return SqliteEventStore(os.getenv("LEDGER_FILE", "data/ledger.db"))
