# RewindDB

A bank ledger that never trusts a saved balance. It saves every deposit, withdrawal and transfer, and adds them up. After a crash it reads the list again and gets every balance back.

**Try it: https://sps-exe.github.io/rewind-db/** (no account needed)

![An adding machine whose paper roll lists every move, next to the balances and a form for moving money](docs/app.webp)

*Pretend people and pretend money.*

## Why

Most apps keep only the latest value, such as a balance of $500. If that number is lost or wrong, it is hard to prove what it should have been. If every change is kept instead, the number can always be worked out again. This idea is called event sourcing.

## What it does

- Opens accounts, and puts in, takes out and sends money
- Crashes the bank and rebuilds every balance from the list
- Shows the balances after any earlier move
- Breaks a copy of the ledger on purpose: a repeated event, a missing one, two in the wrong order, a faked balance, and the same money spent twice
- Explains itself: every action shows what the bank did line by line, and every break shows the damaged list, what would have happened without the check, and the rule that caught it

## How it works

1. A request becomes one or more events. They are first applied to the current balances, which refuses overdrafts, frozen accounts and unknown accounts.
2. The events are added to one ordered list. Both halves of a transfer are written together or not at all.
3. If someone else wrote to the list in the meantime, the request starts again with fresh balances, so the same money cannot be spent twice.
4. Balances come from replaying the list. A snapshot can shorten the replay, but a missing, damaged or outdated snapshot is ignored.
5. After each replay the ledger is checked: no negative balance, no half transfer, and all balances together must equal the money put in minus the money taken out.

Amounts are exact decimals, never floating point. Sending the same `request_id` again does not move the money again.

| Path | Purpose |
| --- | --- |
| `backend/app/engine/ledger.py` | Turns requests into events |
| `backend/app/engine/projector.py` | Turns events into balances |
| `backend/app/engine/replay.py` | Full replay, snapshot replay and time travel |
| `backend/app/engine/event_store.py` | Keeps the list in a SQLite file or in EventStoreDB |
| `backend/app/engine/simulator.py` | The tests that break a copy |
| `frontend/` | The page |
| `build_page.py` | Builds the public page |

### The public page

There is no server behind it. The page downloads [Pyodide](https://pyodide.org) (Python for the browser) and runs the same Python code as `backend/app`. "Crash the bank" really stops that Python program. The page keeps only the event file, and a new Python program rebuilds the balances from it. The file stays in the browser tab, so the moves are still there after a reload. The whole page is one file, so an update can never mix old and new code.

When you run it locally, the crash button only deletes the saved snapshot, and the server keeps running.

## Run it locally

Needs Python 3.12.

```bash
git clone https://github.com/sps-exe/rewind-db.git
cd rewind-db/backend
pip install -r requirements.txt
uvicorn app.main:app --port 8001
```

Open http://localhost:8001. The API is described at http://localhost:8001/docs. Events are kept in `backend/data/ledger.db`. An empty ledger gets three sample accounts when the page opens.

To keep them in EventStoreDB instead (needs Docker), run `docker compose up -d` and set `ESDB_CONNECTION_STRING=esdb://localhost:2113?tls=false` before starting the server.

## Tests

```bash
cd backend
pytest
```

They cover wrong amounts, retries, simultaneous writes, a process killed in the middle of a transfer, damaged files, snapshots and time travel. They also run before every deploy. Set `TEST_ESDB` to the connection string above to run them on EventStoreDB too.

## Limits

- There is no login. The server only answers on your own computer, so do not put it on the internet.
- Every request reads the whole list, which is simple and safe but gets slower as the list grows.
- If events are cut cleanly off the end of the list, nothing in the list itself shows they were ever there.
- A frozen account cannot be unfrozen. Freezing is in the API, not on the page.

## Who made it

Owned and maintained by [Shaurya Pratap Singh](https://github.com/sps-exe), who reworked it in December 2026.

The first version was a team project for the Zero-to-One Hackathon in April 2026. Aryan Singh Damara designed its dashboard.
