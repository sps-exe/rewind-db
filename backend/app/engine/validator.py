"""
Checks that rebuilt balances make sense. Reads only, and reports problems
instead of raising so the API can show them.

  1. The replay itself finished without an error
  2. No balance is below zero
  3. All balances together equal opening balances + deposits - withdrawals
  4. Every transfer that was sent has been received
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal

from app.domain.models import LedgerState


@dataclass
class ValidationFinding:
    rule: str
    message: str
    account_id: str | None = None


@dataclass
class ValidationReport:
    findings: list[ValidationFinding]
    total_balance: Decimal
    net_deposits: Decimal

    @property
    def is_valid(self) -> bool:
        return not self.findings

    def to_dict(self) -> dict:
        return {
            "is_valid": self.is_valid,
            "total_balance": f"{self.total_balance:.2f}",
            "net_deposits": f"{self.net_deposits:.2f}",
            "findings": [asdict(f) for f in self.findings],
        }


def validate_ledger(ledger: LedgerState, replay_errors: list[str] = ()) -> ValidationReport:
    findings = [ValidationFinding("replay_completed", error) for error in replay_errors]

    for account in ledger.accounts.values():
        if account.balance < 0:
            findings.append(ValidationFinding(
                "no_negative_balance",
                f"{account.owner}'s balance is negative: ${account.balance:.2f}.",
                account.account_id,
            ))

    for amount in ledger.open_transfers.values():
        findings.append(ValidationFinding(
            "transfers_complete", f"A transfer of ${amount:.2f} was sent but never received."
        ))

    total = sum((a.balance for a in ledger.accounts.values()), Decimal(0))
    in_transit = sum(ledger.open_transfers.values(), Decimal(0))
    if total + in_transit != ledger.net_deposits:
        findings.append(ValidationFinding(
            "money_conserved",
            f"Accounts hold ${total:.2f}, but ${ledger.net_deposits:.2f} was paid in.",
        ))

    return ValidationReport(findings, total, ledger.net_deposits)
