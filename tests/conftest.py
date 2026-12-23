"""Shared pytest fixtures for JS8-tracker."""

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import db as db_module  # noqa: E402
import js8_tracker_backend as backend  # noqa: E402
import localguard  # noqa: E402

localguard.add_hosts(["testserver"])      # TestClient's Host header


@pytest.fixture
def backend_module():
    return backend


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    """Point the backend at a fresh, empty database for one test."""
    db_file = tmp_path / "test.db"
    monkeypatch.setattr(db_module, "DB_PATH", str(db_file))
    monkeypatch.setattr(db_module, "ALLTXT_PATH", tmp_path / "no-ALL.TXT")   # never read the real log
    backend.init_db()
    return str(db_file)


@pytest.fixture
def db_rows(temp_db):
    """Run a query against the temp database and return dict rows."""
    def run(sql, params=()):
        con = sqlite3.connect(temp_db)
        con.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in con.execute(sql, params).fetchall()]
        finally:
            con.close()
    return run


def pytest_configure(config):
    config.addinivalue_line("markers", "real_tx_check: use the real JS8Call box/queue check before sends")
    config.addinivalue_line("markers", "real_dial_check: use the real dial readback after a frequency change")


@pytest.fixture(autouse=True)
def _clean_tx_check(request, monkeypatch):
    """Most tests are about what gets sent, not about JS8Call's box: give them an
    empty box and nothing waiting, without extra packets to the fake JS8Call."""
    if request.node.get_closest_marker("real_tx_check"):
        return
    import core
    monkeypatch.setattr(core, "tx_check", lambda text, mode="send": {
        "mode": mode, "box": "", "box_read": True, "box_busy": False, "auto_reply": True,
        "waiting": [], "blocked": None, "warnings": []})


@pytest.fixture(autouse=True)
def _dial_arrives(request, monkeypatch):
    """Most tests have no radio to read back: say it moved, without extra packets
    to the fake JS8Call. tests/test_dialcheck.py uses the real thing."""
    if request.node.get_closest_marker("real_dial_check"):
        return
    import dialcheck
    monkeypatch.setattr(dialcheck, "start", lambda want, before, log_id: {
        "id": log_id, "state": "ok", "want": want, "got": want, "text": ""})
