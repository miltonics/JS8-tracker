"""Offline callsign to grid lookups (Canada and FCC)."""

import sqlite3

import pytest

import lookups


@pytest.fixture
def ca_db(tmp_path, monkeypatch):
    path = tmp_path / "ca_offline.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE callsigns (callsign TEXT PRIMARY KEY, fsa TEXT, grid TEXT)")
    con.executemany("INSERT INTO callsigns VALUES (?,?,?)", [
        ("VE3ABC", "M5V", "FN03"),
        ("VE9ZZZ", None, None),
    ])
    con.commit()
    con.close()
    monkeypatch.setattr(lookups, "CA_DB_PATH", path)
    return path


def test_canada_lookup_hit(ca_db):
    assert lookups.ca_lookup_grid("VE3ABC") == "FN03"


def test_canada_lookup_ignores_case_and_portable_suffix(ca_db):
    assert lookups.ca_lookup_grid("ve3abc/P") == "FN03"


def test_canada_lookup_miss_and_ungridded(ca_db):
    assert lookups.ca_lookup_grid("K1ABC") is None
    assert lookups.ca_lookup_grid("VE9ZZZ") is None


def test_canada_lookup_without_database(tmp_path, monkeypatch):
    monkeypatch.setattr(lookups, "CA_DB_PATH", tmp_path / "missing.db")
    assert lookups.ca_lookup_grid("VE3ABC") is None


def test_fcc_lookup_only_active_licenses(tmp_path, monkeypatch):
    path = tmp_path / "fcc_offline.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE callsigns (callsign TEXT, status TEXT, grid TEXT)")
    con.executemany("INSERT INTO callsigns VALUES (?,?,?)", [
        ("KE8SWO", "A", "EN82"),
        ("W1OLD", "E", "FN42"),
    ])
    con.commit()
    con.close()
    monkeypatch.setattr(lookups, "FCC_DB_PATH", path)
    assert lookups.fcc_lookup_grid("KE8SWO") == "EN82"
    assert lookups.fcc_lookup_grid("W1OLD") is None


class FakeHamQTH:
    def __init__(self, grid=None, fail=False):
        self.grid, self.fail = grid, fail

    def lookup_grid(self, callsign):
        if self.fail:
            raise RuntimeError("network down")
        return self.grid


@pytest.fixture
def offline_only(monkeypatch):
    """No network: callook answers nothing, offline databases are absent."""
    monkeypatch.setattr(lookups, "callook_lookup_grid", lambda c: None)
    monkeypatch.setattr(lookups, "fcc_lookup_grid", lambda c: None)
    monkeypatch.setattr(lookups, "ca_lookup_grid", lambda c: None)


def test_resolve_prefers_hamqth(offline_only):
    assert lookups.resolve_grid("K1ABC", FakeHamQTH("FN42")) == ("FN42", "HamQTH")


def test_resolve_falls_through_when_hamqth_fails(offline_only, monkeypatch):
    monkeypatch.setattr(lookups, "callook_lookup_grid", lambda c: "EN82")
    msgs = []
    grid = lookups.resolve_grid("K1ABC", FakeHamQTH(fail=True), log=lambda m, **k: msgs.append(m))
    assert grid == ("EN82", "callook")
    assert any("HamQTH error" in m for m in msgs)


def test_resolve_reaches_canada_last(offline_only, monkeypatch):
    monkeypatch.setattr(lookups, "ca_lookup_grid", lambda c: "FN03")
    assert lookups.resolve_grid("VE3ABC", None) == ("FN03", "Canada offline")


def test_resolve_nothing_found(offline_only):
    assert lookups.resolve_grid("ZZ9ZZZ", FakeHamQTH(None)) == (None, None)


def test_resolve_works_without_hamqth_client(offline_only, monkeypatch):
    monkeypatch.setattr(lookups, "fcc_lookup_grid", lambda c: "EN82")
    assert lookups.resolve_grid("KE8SWO", None) == ("EN82", "FCC offline")


def test_grid_cache_hit_and_miss_ttls(monkeypatch):
    cache = lookups.GridCache()
    cache.put("K1ABC", "FN42")
    cache.put("K2DEF", None)
    assert cache.get("k1abc") == (True, "FN42")
    assert cache.get("K2DEF") == (True, None)
    assert cache.get("K3GHI") == (False, None)
    monkeypatch.setattr(lookups, "HAMQTH_FAIL_TTL", -1)
    assert cache.get("K2DEF") == (False, None)


# ---- own grid ----------------------------------------------------------

def test_own_grid_uses_override_first(backend_module, monkeypatch):
    monkeypatch.setattr(backend_module, "MY_GRID_OVERRIDE", "en82PI")
    monkeypatch.setattr(backend_module, "resolve_grid", lambda *a, **k: ("ZZ99", "x"))
    assert backend_module.find_own_grid() == ("EN82pi", "config")


def test_own_grid_ignores_a_malformed_override(backend_module, monkeypatch):
    monkeypatch.setattr(backend_module, "MY_GRID_OVERRIDE", "not a grid")
    monkeypatch.setattr(backend_module, "resolve_grid", lambda *a, **k: ("EN82", "FCC offline"))
    assert backend_module.find_own_grid() == ("EN82", "FCC offline")


def test_own_grid_falls_back_to_offline_when_hamqth_is_unavailable(backend_module, monkeypatch):
    # No HamQTH client at all: the chain must still answer from an offline source
    monkeypatch.setattr(backend_module, "MY_GRID_OVERRIDE", "")
    monkeypatch.setattr(backend_module, "_hamqth_client", None)
    monkeypatch.setattr(lookups, "callook_lookup_grid", lambda c: None)
    monkeypatch.setattr(lookups, "fcc_lookup_grid", lambda c: "EN82")
    monkeypatch.setattr(lookups, "ca_lookup_grid", lambda c: None)
    assert backend_module.find_own_grid() == ("EN82", "FCC offline")


def test_set_own_grid_updates_status_and_station(backend_module, temp_db, db_rows):
    backend_module._register_local_station()
    backend_module._set_own_grid("EN82", "test")
    assert backend_module.STATUS["my_grid"] == "EN82"
    row = db_rows("SELECT best_grid FROM stations WHERE callsign = ?", (backend_module.MYCALL,))[0]
    assert row["best_grid"] == "EN82"
