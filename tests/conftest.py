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
