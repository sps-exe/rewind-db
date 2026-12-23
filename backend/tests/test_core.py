"""
The projector, snapshots and checks, tested on events in memory.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.domain.events import (
    AccountCreated,
    AccountFrozen,
    MoneyDeposited,
    MoneyWithdrawn,
    TransferInitiated,
    TransferReceived,
)
from app.engine import snapshot
from app.engine.errors import (
    AccountAlreadyFrozen,
    AccountNotFound,
    InsufficientFunds,
    OrderingViolation,
    TransferMismatch,
)
from app.engine.projector import ProjectorSession
from app.engine.validator import validate_ledger


# ─────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────

AID = "account-test-abc"


def _event(cls, version, stream_id=AID, **fields):
    return cls(
        event_id=str(uuid.uuid4()),
        stream_id=stream_id,
        version=version,
        occurred_at=datetime.now(timezone.utc),
        **fields,
    )


def _created(version=0, balance=1000.0, owner="Alice", stream_id=AID) -> AccountCreated:
    return _event(AccountCreated, version, stream_id, owner=owner, initial_balance=balance)


def _deposit(version, amount) -> MoneyDeposited:
    return _event(MoneyDeposited, version, amount=amount)


def _withdraw(version, amount) -> MoneyWithdrawn:
    return _event(MoneyWithdrawn, version, amount=amount)


def _freeze(version) -> AccountFrozen:
    return _event(AccountFrozen, version, reason="test")


def fresh_session(*events) -> ProjectorSession:
    session = ProjectorSession()
    for ev in events:
        session.apply(ev)
    return session


# ─────────────────────────────────────────────────────────────
# 1. Determinism
# ─────────────────────────────────────────────────────────────

class TestDeterminism:
    def test_same_events_same_state(self):
        """Running the same event sequence twice must always produce identical state."""
        events = [
            _created(0, 500.0),
            _deposit(1, 200.0),
            _withdraw(2, 100.0),
        ]

        s1 = fresh_session(*events)
        s2 = fresh_session(*events)

        a1 = s1.ledger.accounts[AID]
        a2 = s2.ledger.accounts[AID]

        assert a1.balance == a2.balance == 600.0
        assert a1.version == a2.version == 2
        assert a1.event_count == a2.event_count == 3

    def test_order_matters(self):
        """The same movements in another order can be impossible."""
        s = fresh_session(_created(0, 0.0), _deposit(1, 300.0), _withdraw(2, 100.0))
        assert s.ledger.accounts[AID].balance == 200.0
        with pytest.raises(InsufficientFunds):
            fresh_session(_created(0, 0.0), _withdraw(1, 100.0), _deposit(2, 300.0))

    def test_repeated_replay_is_idempotent_across_sessions(self):
        """Replay N times — always same result."""
        events = [_created(0, 1000.0), _deposit(1, 500.0), _withdraw(2, 200.0)]
        balances = []
        for _ in range(10):
            s = fresh_session(*events)
            balances.append(s.ledger.accounts[AID].balance)
        assert len(set(balances)) == 1, f"Non-deterministic balances: {balances}"


# ─────────────────────────────────────────────────────────────
# 2. Idempotency
# ─────────────────────────────────────────────────────────────

class TestIdempotency:
    def test_duplicate_event_skipped(self):
        """Applying the same event_id twice must not change the state."""
        ev = _deposit(1, 100.0)
        session = ProjectorSession()
        session.apply(_created(0))
        session.apply(ev)
        balance_after_first = session.ledger.accounts[AID].balance

        # Apply duplicate — should be silently skipped
        session.apply(ev)
        balance_after_second = session.ledger.accounts[AID].balance

        assert balance_after_first == balance_after_second, (
            f"Idempotency violated: {balance_after_first} != {balance_after_second}"
        )
        assert session.ledger.accounts[AID].event_count == 2  # not 3

    def test_multiple_duplicates_all_skipped(self):
        ev = _deposit(1, 50.0)
        session = ProjectorSession()
        session.apply(_created(0, 0.0))
        for _ in range(5):
            session.apply(ev)  # all duplicates after first
        assert session.ledger.accounts[AID].balance == 50.0


# ─────────────────────────────────────────────────────────────
# 3. Ordering
# ─────────────────────────────────────────────────────────────

class TestOrdering:
    def test_out_of_order_raises(self):
        """Version 2 before version 1 must raise OrderingViolation."""
        session = ProjectorSession()
        session.apply(_created(0))
        session.apply(_deposit(1, 100.0))

        with pytest.raises(OrderingViolation):
            session.apply(_deposit(3, 50.0))  # gap: expected v2, got v3

    def test_correct_order_ok(self):
        session = ProjectorSession()
        session.apply(_created(0))
        session.apply(_deposit(1, 100.0))
        session.apply(_deposit(2, 50.0))
        assert session.ledger.accounts[AID].balance == 1150.0

    def test_replay_wrong_first_event_raises(self):
        """Starting on version 1 without version 0 must raise OrderingViolation."""
        session = ProjectorSession()
        with pytest.raises(OrderingViolation):
            session.apply(_deposit(1, 100.0))  # no AccountCreated at v0 first


# ─────────────────────────────────────────────────────────────
# 4. Invariants
# ─────────────────────────────────────────────────────────────

class TestInvariants:
    def test_insufficient_funds_raises(self):
        session = fresh_session(_created(0, 100.0))
        with pytest.raises(InsufficientFunds):
            session.apply(_withdraw(1, 200.0))

    def test_withdraw_exact_balance_ok(self):
        session = fresh_session(_created(0, 100.0))
        session.apply(_withdraw(1, 100.0))
        assert session.ledger.accounts[AID].balance == 0.0

    def test_frozen_account_rejects_deposit(self):
        session = fresh_session(_created(0, 100.0), _freeze(1))
        with pytest.raises(AccountAlreadyFrozen):
            session.apply(_deposit(2, 50.0))

    def test_account_not_found_raises(self):
        """Depositing into a non-existent account raises AccountNotFound."""
        session = ProjectorSession()
        with pytest.raises(AccountNotFound):
            session.apply(_deposit(0, 50.0))


# ─────────────────────────────────────────────────────────────
# 5. Snapshot round-trip
# ─────────────────────────────────────────────────────────────

class TestSnapshot:
    @pytest.fixture(autouse=True)
    def folder(self, tmp_path, monkeypatch):
        monkeypatch.setattr(snapshot, "SNAPSHOT_DIR", tmp_path)

    def test_snapshot_roundtrip(self):
        ledger = fresh_session(_created(0, 500.0), _deposit(1, 200.1), _withdraw(2, 50.0)).ledger
        snapshot.save_snapshot(ledger)
        assert snapshot.load_snapshot() == ledger

    def test_no_snapshot_returns_none(self):
        assert snapshot.load_snapshot() is None


# ─────────────────────────────────────────────────────────────
# 6. Validation layer
# ─────────────────────────────────────────────────────────────

class TestValidation:
    def test_clean_state_is_valid(self):
        session = fresh_session(_created(0, 1000.0), _deposit(1, 500.0))
        report = validate_ledger(session.ledger)
        assert report.is_valid

    def test_negative_balance_detected(self):
        """Manually corrupt state and check validator catches it."""
        session = fresh_session(_created(0, 100.0))
        session.ledger.accounts[AID].balance = Decimal(-500)

        report = validate_ledger(session.ledger)
        assert not report.is_valid
        assert "no_negative_balance" in [f.rule for f in report.findings]

    def test_total_balance_computed(self):
        session = fresh_session(
            _created(0, 300.0), _created(0, 200.0, "Bob", stream_id="account-b")
        )
        report = validate_ledger(session.ledger)
        assert report.total_balance == 500.0

    def test_wrong_but_positive_balance_detected(self):
        session = fresh_session(_created(0, 100.0))
        session.ledger.accounts[AID].balance += 50
        report = validate_ledger(session.ledger)
        assert [f.rule for f in report.findings] == ["money_conserved"]

    def test_half_a_transfer_detected(self):
        half = _event(
            TransferInitiated, 1, amount=40, target_account_id="account-b", correlation_id="t1"
        )
        report = validate_ledger(fresh_session(_created(0, 100.0), half).ledger)
        assert [f.rule for f in report.findings] == ["transfers_complete"]

    def test_received_money_must_have_been_sent(self):
        invented = _event(
            TransferReceived, 1, amount=40, source_account_id="account-b", correlation_id="t1"
        )
        with pytest.raises(TransferMismatch):
            fresh_session(_created(0, 100.0), invented)


# ─────────────────────────────────────────────────────────────
# 7. Concurrency
# ─────────────────────────────────────────────────────────────

class TestConcurrency:
    def test_concurrent_sessions_are_independent(self):
        """
        Two ProjectorSessions running simultaneously on the same events
        must produce identical, independent state — no shared mutation.
        """
        import threading

        events = [_created(0, 1000.0), _deposit(1, 500.0), _withdraw(2, 200.0)]
        results: list[float] = []
        lock = threading.Lock()

        def run_session():
            s = ProjectorSession()
            for ev in events:
                s.apply(ev)
            with lock:
                results.append(s.ledger.accounts[AID].balance)

        threads = [threading.Thread(target=run_session) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(results) == 10
        assert len(set(results)) == 1, f"Non-deterministic concurrent results: {results}"
        assert results[0] == 1300.0

    def test_version_conflict_prevents_double_apply(self):
        """
        If two concurrent writers try to put different events at the same
        version slot, the projector must reject the second one with
        an OrderingViolation.
        """
        # Writer A: deposit 100 at version 1
        ev_a = _deposit(1, 100.0)
        # Writer B: deposit 200 at version 1 (same slot — conflict)
        ev_b = _deposit(1, 200.0)

        session = ProjectorSession()
        session.apply(_created(0, 500.0))
        session.apply(ev_a)  # wins the slot

        with pytest.raises(OrderingViolation):
            session.apply(ev_b)  # loses — version 1 already taken

        # Balance reflects only the winner
        assert session.ledger.accounts[AID].balance == 600.0
