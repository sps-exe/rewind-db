"""
The whole bank through its API, on a real event store.
"""

import sqlite3
import subprocess
import sys
import threading
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.engine import event_store, ledger, snapshot
from app.engine.errors import Conflict, InsufficientFunds


def replay(bank, **params):
    reply = bank.get("/queries/replay", params=params)
    assert reply.status_code == 200, reply.text
    return reply.json()


def balances(bank, **params):
    accounts = replay(bank, **params)["state"]["accounts"]
    return {name.removeprefix("account-"): a["balance"] for name, a in accounts.items()}


def open_account(bank, name, amount=100):
    body = {"owner": name, "account_id": name, "initial_balance": amount}
    assert bank.post("/commands/accounts", json=body).status_code == 201


def move(bank, account, action, amount, **more):
    return bank.post(f"/commands/accounts/{account}/{action}", json={"amount": amount, **more})


@pytest.fixture
def two(bank):
    open_account(bank, "a")
    open_account(bank, "b")
    return bank


# ── Amounts ──────────────────────────────────────────────────

@pytest.mark.parametrize(
    "amount", ["-5", "0", "0.001", "1e999", "NaN", "Infinity", "1000000000.01", '"ten"', "null", "true"]
)
def test_bad_amounts_are_refused(two, amount):
    for action in ("deposit", "withdraw", "transfer"):
        reply = two.post(
            f"/commands/accounts/a/{action}",
            content=f'{{"amount": {amount}, "target_account_id": "b"}}',
            headers={"content-type": "application/json"},
        )
        assert reply.status_code == 422, (action, amount, reply.text)
    assert balances(two) == {"a": "100.00", "b": "100.00"}


def test_cents_add_up_exactly(bank):
    open_account(bank, "a", 0)
    for _ in range(3):
        move(bank, "a", "deposit", 0.1)
    assert balances(bank) == {"a": "0.30"}
    assert move(bank, "a", "withdraw", 0.3).status_code == 201
    assert balances(bank) == {"a": "0.00"}


def test_large_balances_keep_their_cents(bank):
    open_account(bank, "a", 1_000_000_000)
    for _ in range(20):
        move(bank, "a", "deposit", 1_000_000_000)
    move(bank, "a", "deposit", "0.01")
    assert balances(bank) == {"a": "21000000000.01"}


# ── Rules ────────────────────────────────────────────────────

def test_overdraft_is_refused(two):
    assert move(two, "a", "withdraw", 100.01).status_code == 400
    assert move(two, "a", "transfer", 100.01, target_account_id="b").status_code == 400
    assert balances(two) == {"a": "100.00", "b": "100.00"}


def test_transfer_moves_money_once(two):
    assert move(two, "a", "transfer", 40, target_account_id="b").status_code == 201
    assert balances(two) == {"a": "60.00", "b": "140.00"}


def test_transfer_to_self_is_refused(two):
    for target in ("a", "account-a"):
        assert move(two, "a", "transfer", 40, target_account_id=target).status_code == 400
    assert balances(two) == {"a": "100.00", "b": "100.00"}


def test_frozen_account_cannot_move_money(two):
    assert two.post("/commands/accounts/b/freeze", json={}).status_code == 201
    assert two.post("/commands/accounts/b/freeze", json={}).status_code == 409
    assert move(two, "b", "deposit", 5).status_code == 409
    assert move(two, "b", "withdraw", 5).status_code == 409
    assert move(two, "a", "transfer", 5, target_account_id="b").status_code == 409
    assert balances(two) == {"a": "100.00", "b": "100.00"}
    assert replay(two)["validation"]["is_valid"]


def test_unknown_accounts_are_refused(two):
    assert move(two, "ghost", "deposit", 5).status_code == 404
    assert move(two, "a", "transfer", 5, target_account_id="ghost").status_code == 404
    assert balances(two) == {"a": "100.00", "b": "100.00"}


def test_account_names_are_checked(two):
    def create(**body):
        return two.post("/commands/accounts", json={"owner": "x", **body}).status_code

    assert create(account_id="a") == 409
    assert create(account_id="account-a") == 409
    assert create(account_id="');alert(1);('") == 422
    assert create(owner="   ") == 422
    assert create(owner="x" * 41) == 422
    assert create(initial_balance=-1) == 422


# ── Retries and races ────────────────────────────────────────

def test_repeating_a_request_moves_money_once(two):
    request_id = str(uuid.uuid4())
    body = {"target_account_id": "b", "request_id": request_id}
    first = move(two, "a", "transfer", 80, **body)
    second = move(two, "a", "transfer", 80, **body)
    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    assert balances(two) == {"a": "20.00", "b": "180.00"}

    assert move(two, "a", "transfer", 10, **body).status_code == 409
    assert move(two, "a", "deposit", 80, request_id=request_id).status_code == 409


def test_repeating_open_account_creates_one(bank):
    body = {"owner": "Dana", "initial_balance": 10, "request_id": str(uuid.uuid4())}
    first, second = (bank.post("/commands/accounts", json=body) for _ in range(2))
    assert first.json() == second.json()
    assert len(balances(bank)) == 1


def test_racing_withdrawals_cannot_overspend(two):
    results = []

    def spend():
        try:
            ledger.withdraw("a", Decimal(30))
            results.append("ok")
        except InsufficientFunds:
            results.append("refused")

    threads = [threading.Thread(target=spend) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ["ok"] * 3 + ["refused"] * 5
    assert balances(two)["a"] == "10.00"


def test_racing_transfers_keep_the_total(two):
    def send(source, target):
        for _ in range(5):
            ledger.transfer(source, target, Decimal("7.77"))

    threads = [threading.Thread(target=send, args=p) for p in (("a", "b"), ("b", "a"))]
    [t.start() for t in threads]
    [t.join() for t in threads]
    result = replay(two)
    assert result["validation"] == {
        "is_valid": True, "total_balance": "200.00", "net_deposits": "200.00", "findings": [],
    }
    assert result["state"]["total_events_processed"] == 22


def test_same_request_racing_itself_counts_once(two):
    request_id = uuid.uuid4()
    threads = [
        threading.Thread(target=ledger.deposit, args=("a", Decimal(5), request_id))
        for _ in range(6)
    ]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert balances(two)["a"] == "105.00"


def test_stale_writer_is_refused(two):
    store = event_store.get_store()
    events = store.read()
    ledger.deposit("a", Decimal(1))
    with pytest.raises(Conflict):
        store.append(events[:1], expected=len(events))
    assert len(store.read()) == len(events) + 1


# ── Replay, snapshots and time travel ────────────────────────

def test_replay_gives_the_same_answer_every_time(two):
    two.post("/simulate/seed")
    first = replay(two)["state"]
    assert all(replay(two, mode=mode)["state"] == first for mode in ("full", "snapshot", "full"))


def test_snapshot_reads_only_new_events(two):
    replay(two)
    move(two, "a", "deposit", 5)
    result = replay(two, mode="snapshot")
    assert result["metrics"]["mode"] == "snapshot"
    assert result["metrics"]["events_processed"] == 1
    assert balances(two, mode="snapshot") == {"a": "105.00", "b": "100.00"}


@pytest.mark.parametrize("damage", ["", '{"acc', "changed"])
def test_damaged_snapshot_is_ignored(two, damage):
    replay(two)
    path = snapshot._snapshot_path()
    text = path.read_text()
    path.write_text(text.replace("100.00", "999.00") if damage == "changed" else damage)
    result = replay(two, mode="snapshot")
    assert result["metrics"]["mode"] == "snapshot_fallback"
    assert balances(two, mode="snapshot") == {"a": "100.00", "b": "100.00"}


def test_snapshot_from_another_ledger_is_ignored(two, tmp_path, monkeypatch):
    replay(two)
    if isinstance(event_store.get_store(), event_store.SqliteEventStore):
        monkeypatch.setenv("LEDGER_FILE", str(tmp_path / "other.db"))
    else:
        monkeypatch.setattr(event_store, "LEDGER_STREAM", f"test-{uuid.uuid4().hex}")
    event_store.get_store.cache_clear()
    open_account(two, "z", 1)
    open_account(two, "y", 2)
    assert balances(two, mode="snapshot") == {"z": "1.00", "y": "2.00"}


def test_time_travel_shows_every_past_moment(two):
    moments = [balances(two)]
    for step in (("a", "deposit", 10, {}), ("a", "transfer", 60, {"target_account_id": "b"})):
        move(two, *step[:3], **step[3])
        moments.append(balances(two))

    events = two.get("/queries/events").json()["events"]
    times = list(dict.fromkeys(e["occurred_at"] for e in events))[1:]
    for mode in ("full", "snapshot"):
        assert [balances(two, until=t, mode=mode) for t in times] == moments
    assert balances(two, mode="snapshot") == moments[-1], "looking back must not change the present"


def test_time_travel_accepts_a_time_without_a_zone(two):
    assert balances(two, until="2020-01-01T00:00:00") == {}
    later = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1)
    assert len(balances(two, until=later.isoformat())) == 2
    assert two.get("/queries/replay?until=yesterday").status_code == 422


# ── Damage and crashes ───────────────────────────────────────

@pytest.fixture
def file(two):
    store = event_store.get_store()
    if not isinstance(store, event_store.SqliteEventStore):
        pytest.skip("Only for the SQLite file")
    move(two, "a", "transfer", 40, target_account_id="b")
    return store.path


@pytest.mark.parametrize(
    "sql",
    [
        """UPDATE events SET data = replace(data, '"40.00"', '"90.00"')""",
        "DELETE FROM events WHERE position = 1",
        "DELETE FROM events WHERE position = 0",
        "UPDATE events SET data = substr(data, 1, 20) WHERE position = 2",
        "UPDATE events SET position = position + 1 WHERE position = 3",
    ],
)
def test_tampered_events_are_noticed(two, file, sql):
    with closing(sqlite3.connect(file)) as con, con:
        con.execute(sql)
    result = replay(two)
    assert not result["metrics"]["success"]
    assert not result["validation"]["is_valid"]
    assert move(two, "a", "deposit", 5).status_code == 503
    assert two.get("/queries/state/a").status_code == 503


@pytest.mark.parametrize("keep", [0.5, 0.9])
def test_cut_off_file_is_noticed(two, file, keep):
    for _ in range(30):
        move(two, "a", "deposit", 1)
    data = file.read_bytes()
    file.write_bytes(data[: int(len(data) * keep)])
    assert not replay(two)["validation"]["is_valid"]
    assert move(two, "a", "deposit", 5).status_code == 503


def test_crash_between_the_two_halves_of_a_transfer(two, file):
    """Kill a real process after the first half is written and before the second."""
    script = f"""
import os
from app.engine import event_store, ledger
real, calls = event_store._hash, []
def dying_hash(previous, data):
    if "TransferReceived" in data and calls:
        os._exit(9)
    if "TransferReceived" in data:
        calls.append(1)
    return real(previous, data)
event_store._hash = dying_hash
os.environ["LEDGER_FILE"] = {str(file)!r}
ledger.transfer("a", "b", 50)
"""
    result = subprocess.run([sys.executable, "-c", script], cwd=".")
    assert result.returncode == 9
    assert balances(two) == {"a": "60.00", "b": "140.00"}
    assert replay(two)["validation"]["is_valid"]
    assert move(two, "a", "transfer", 50, target_account_id="b").status_code == 201


# ── Failure lab and access ───────────────────────────────────

def test_failure_lab_passes_and_changes_nothing(bank):
    alice, bob, carol = bank.post("/simulate/seed").json()["seeded_accounts"]
    before = bank.get("/queries/events").json()
    for account in (alice, bob, carol):
        for name in ("duplicate", "out-of-order", "missing", "corruption", "double-spend"):
            result = bank.post(f"/simulate/{name}", json={"account_id": account}).json()
            assert result["recovered"], result
            assert result["paper"] and result["steps"] and result["without_check"], result
    assert bank.get("/queries/events").json() == before
    assert bank.post("/simulate/duplicate", json={"account_id": "ghost"}).status_code == 404


def test_failure_lab_tells_what_really_happened(bank):
    alice = bank.post("/simulate/seed").json()["seeded_accounts"][0]

    def story(name):
        result = bank.post(f"/simulate/{name}", json={"account_id": alice}).json()
        return [step["kind"] for step in result["steps"]], result

    kinds, twice = story("duplicate")
    assert kinds == ["ok", "ok", "ok", "skip"]
    assert "$900.00 instead of $1,050.00" in twice["without_check"]

    kinds, missing = story("missing")
    assert kinds == ["ok", "stop"]
    assert "Number 2 should come next, but this is number 3" in missing["steps"][1]["text"]
    assert "$850.00 instead of $1,050.00" in missing["without_check"]

    assert story("out-of-order")[0] == ["stop"]
    assert story("double-spend")[0] == ["note", "ok", "stop", "note"]
    assert story("corruption")[0] == ["note", "note", "stop", "note", "ok", "ok", "ok"]


def test_crash_then_replay_restores_everything(bank):
    bank.post("/simulate/seed")
    before = replay(bank)["state"]
    assert bank.post("/simulate/crash").json()["recovered"]
    assert snapshot.load_snapshot() is None
    assert replay(bank)["state"] == before


def test_only_answers_to_this_computer(bank):
    assert bank.get("/health").status_code == 200
    assert bank.get("/health", headers={"host": "evil.example"}).status_code == 400
