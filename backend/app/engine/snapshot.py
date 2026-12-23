"""
Snapshots: a saved copy of the balances, so a replay can start part-way.

A snapshot is only a shortcut. The events stay the source of truth, so a
missing, damaged or outdated snapshot is ignored and every event is read.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from dataclasses import asdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from app.domain.models import AccountState, AccountStatus, LedgerState

logger = logging.getLogger(__name__)

SNAPSHOT_DIR = Path(os.getenv("SNAPSHOT_DIR", "data/snapshots"))


def _snapshot_path() -> Path:
    return SNAPSHOT_DIR / "ledger_snapshot.json"


def _encode(value: object) -> str:
    return value.isoformat() if isinstance(value, datetime) else str(value)


def save_snapshot(ledger: LedgerState) -> None:
    body = json.dumps(asdict(ledger), default=_encode)
    checksum = hashlib.sha256(body.encode()).hexdigest()
    temp = None
    try:
        SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
        # Write next to the old one and swap, so a crash never leaves half a file.
        fd, temp = tempfile.mkstemp(dir=SNAPSHOT_DIR, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(f"{checksum}\n{body}")
        os.replace(temp, _snapshot_path())
    except OSError as exc:
        logger.warning("Snapshot not saved: %s", exc)
        if temp:
            Path(temp).unlink(missing_ok=True)


def load_snapshot() -> LedgerState | None:
    try:
        checksum, body = _snapshot_path().read_text(encoding="utf-8").split("\n", 1)
        if hashlib.sha256(body.encode()).hexdigest() != checksum:
            raise ValueError("checksum does not match")
        raw = json.loads(body)
        return LedgerState(
            accounts={
                account_id: AccountState(
                    **{
                        **data,
                        "balance": Decimal(data["balance"]),
                        "status": AccountStatus(data["status"]),
                        "created_at": datetime.fromisoformat(data["created_at"]),
                        "last_updated": datetime.fromisoformat(data["last_updated"]),
                    }
                )
                for account_id, data in raw["accounts"].items()
            },
            total_events_processed=raw["total_events_processed"],
            last_event_id=raw["last_event_id"],
            last_event_at=datetime.fromisoformat(raw["last_event_at"]),
            net_deposits=Decimal(raw["net_deposits"]),
            open_transfers={k: Decimal(v) for k, v in raw["open_transfers"].items()},
        )
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("Snapshot ignored: %s", exc)
        return None


def delete_snapshot() -> None:
    _snapshot_path().unlink(missing_ok=True)
