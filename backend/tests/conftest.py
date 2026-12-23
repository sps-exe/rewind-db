import os

import pytest
from fastapi.testclient import TestClient

from app.engine import event_store, snapshot
from app.main import app


@pytest.fixture(params=["sqlite", "eventstoredb"])
def bank(request, tmp_path, monkeypatch):
    """A running API on an empty ledger. Set TEST_ESDB to also run on a real EventStoreDB."""
    monkeypatch.setattr(snapshot, "SNAPSHOT_DIR", tmp_path / "snapshots")
    monkeypatch.delenv("ESDB_CONNECTION_STRING", raising=False)
    if request.param == "sqlite":
        monkeypatch.setenv("LEDGER_FILE", str(tmp_path / "ledger.db"))
    else:
        uri = os.getenv("TEST_ESDB")
        if not uri:
            pytest.skip("TEST_ESDB is not set")
        monkeypatch.setenv("ESDB_CONNECTION_STRING", uri)
        monkeypatch.setattr(event_store, "LEDGER_STREAM", f"test-{os.urandom(8).hex()}")
    event_store.get_store.cache_clear()
    yield TestClient(app, base_url="http://localhost", raise_server_exceptions=False)
    event_store.get_store.cache_clear()
