"""
State models: the balances worked out from the events.

These are plain mutable dataclasses because the projector updates them in a
tight loop during a replay. Nothing else may change them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum


class AccountStatus(str, Enum):
    ACTIVE = "active"
    FROZEN = "frozen"


@dataclass
class AccountState:
    account_id: str
    owner: str
    balance: Decimal
    created_at: datetime
    last_updated: datetime
    status: AccountStatus = AccountStatus.ACTIVE
    version: int = 0           # version of the last applied event
    event_count: int = 1

    def to_dict(self) -> dict:
        return {
            "account_id": self.account_id,
            "owner": self.owner,
            "balance": f"{self.balance:.2f}",
            "status": self.status.value,
            "version": self.version,
            "event_count": self.event_count,
            "created_at": self.created_at.isoformat(),
            "last_updated": self.last_updated.isoformat(),
        }


@dataclass
class LedgerState:
    accounts: dict[str, AccountState] = field(default_factory=dict)
    total_events_processed: int = 0
    last_event_id: str | None = None
    last_event_at: datetime | None = None
    # opening balances + deposits - withdrawals; must always equal the sum of all balances
    net_deposits: Decimal = Decimal(0)
    # transfers sent but not yet received: correlation_id -> amount
    open_transfers: dict[str, Decimal] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "accounts": {k: v.to_dict() for k, v in self.accounts.items()},
            "total_events_processed": self.total_events_processed,
            "account_count": len(self.accounts),
        }
