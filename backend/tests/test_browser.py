"""The public page runs the bank through app/browser.py, so check that path too."""

import asyncio
import json

import anyio.to_thread

from app import browser


def test_bank_runs_without_threads(bank, monkeypatch):
    monkeypatch.setattr(anyio.to_thread, "run_sync", anyio.to_thread.run_sync)

    async def visit():
        client = browser.start()

        async def call(*request):
            return json.loads(await browser.call(client, *request))

        body = json.dumps({"owner": "Dana", "account_id": "dana", "initial_balance": "12.5"})
        assert (await call("POST", "/commands/accounts", body))["ok"]
        refused = await call("POST", "/commands/accounts/dana/withdraw", '{"amount": "13"}')
        assert refused == {
            "ok": False,
            "body": {"detail": "Dana has $12.50, which is less than $13.00."},
        }
        replay = await call("GET", "/queries/replay", None)
        return replay["body"]["state"]["accounts"]["account-dana"]["balance"]

    assert asyncio.run(visit()) == "12.50"
