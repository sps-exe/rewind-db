"""
Runs the API inside a web page (Pyodide), with no server and no network.

frontend/worker.js calls `call`, which hands the request straight to the app.
"""

import json

import anyio.to_thread
import httpx


async def _run_here(function, *args, **_):
    return function(*args)


def start() -> httpx.AsyncClient:
    anyio.to_thread.run_sync = _run_here  # a web page has no threads

    from app.main import app

    return httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://localhost")


async def call(client: httpx.AsyncClient, method: str, path: str, body: str | None) -> str:
    headers = {"content-type": "application/json"}
    reply = await client.request(method, path, content=body, headers=headers)
    return json.dumps({"ok": reply.is_success, "body": reply.json()})
