"""Offline callsign to grid lookups (Canada and FCC)."""

import sqlite3

import pytest


@pytest.fixture
def ca_db(tmp_path, monkeypatch, backend_module):
    path = tmp_path / "ca_offline.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE callsigns (callsign TEXT PRIMARY KEY, fsa TEXT, grid TEXT)")
    con.executemany("INSERT INTO callsigns VALUES (?,?,?)", [
        ("VE3ABC", "M5V", "FN03"),
        ("VE9ZZZ", None, None),
    ])
    con.commit()
    con.close()
    monkeypatch.setattr(backend_module, "CA_DB_PATH", path)
    return path


def test_canada_lookup_hit(backend_module, ca_db):
    assert backend_module.ca_lookup_grid("VE3ABC") == "FN03"


def test_canada_lookup_ignores_case_and_portable_suffix(backend_module, ca_db):
    assert backend_module.ca_lookup_grid("ve3abc/P") == "FN03"


def test_canada_lookup_miss_and_ungridded(backend_module, ca_db):
    assert backend_module.ca_lookup_grid("K1ABC") is None
    assert backend_module.ca_lookup_grid("VE9ZZZ") is None


def test_canada_lookup_without_database(backend_module, tmp_path, monkeypatch):
    monkeypatch.setattr(backend_module, "CA_DB_PATH", tmp_path / "missing.db")
    assert backend_module.ca_lookup_grid("VE3ABC") is None


def test_fcc_lookup_only_active_licenses(backend_module, tmp_path, monkeypatch):
    path = tmp_path / "fcc_offline.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE callsigns (callsign TEXT, status TEXT, grid TEXT)")
    con.executemany("INSERT INTO callsigns VALUES (?,?,?)", [
        ("KE8SWO", "A", "EN82"),
        ("W1OLD", "E", "FN42"),
    ])
    con.commit()
    con.close()
    monkeypatch.setattr(backend_module, "FCC_DB_PATH", path)
    assert backend_module.fcc_lookup_grid("KE8SWO") == "EN82"
    assert backend_module.fcc_lookup_grid("W1OLD") is None
