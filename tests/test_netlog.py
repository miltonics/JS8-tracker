"""Net log: check-ins from stored events, hand marks, export text."""

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import netlog

NOW = datetime(2026, 12, 11, 1, 0, tzinfo=timezone.utc)


@pytest.fixture
def cur():
    c = sqlite3.connect(":memory:").cursor()
    c.execute("""CREATE TABLE events (timestamp TEXT, source_station TEXT, group_name TEXT, raw_text TEXT,
                 rx_snr INTEGER, band TEXT, grid_in_text TEXT)""")
    c.execute("CREATE TABLE stations (callsign TEXT, best_grid TEXT)")
    c.execute("INSERT INTO stations VALUES ('KC1WCM', 'FN43')")
    netlog.init_schema(c)
    return c


def ev(c, mins_ago, src, text, group="@GHOSTNET", snr=-15, grid=None):
    c.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?, '40m', ?)",
              ((NOW - timedelta(minutes=mins_ago)).isoformat(), src, group,
               f"{src}: {group} {text}" if src else f"{group} {text}", snr, grid))


def test_checkins_window_group_and_me(cur):
    ev(cur, 90, "W1OLD", "CHECK IN")                       # before the log
    ev(cur, 20, "KR4QMP", "SNR?")
    ev(cur, 18, "AG7FQ", "CHECK IN FROM NORTH DAKOTA. NO TRAFFIC", grid="EN16")
    ev(cur, 15, "KC1WCM", "CH IN N NH NO TRAFFIC", snr=-9)
    ev(cur, 12, "KC1WCM/P", "QSL", snr=-4)
    ev(cur, 10, "KE8SWO", "QSL ALL, 73")                     # net control
    ev(cur, 9, "N0OTHER", "HI", group="@HB")               # other group
    ev(cur, 8, None, "CK IN TAMPA FL NO TRAFFIC")           # no sender
    log_id = netlog.start(cur, "ghostnet", NOW, back_min=30, title="Thursday")
    with pytest.raises(netlog.NetLogError):
        netlog.start(cur, "@GHOSTNET", NOW)                  # only one at a time
    d = netlog.checkins(cur, netlog.active(cur), "KE8SWO", NOW)
    assert [c["call"] for c in d["checkins"]] == ["KR4QMP", "AG7FQ", "KC1WCM"]
    k = d["checkins"][2]
    assert k["n"] == 2 and k["snr_best"] == -4 and k["grid"] == "FN43" and k["report"] == "QSL"
    assert d["checkins"][1]["report"] == "CHECK IN FROM NORTH DAKOTA. NO TRAFFIC" and d["checkins"][1]["grid"] == "EN16"
    assert d["checkins"][0]["report"] == "SNR?"              # only a query: shown as is
    assert len(d["no_sender"]) == 1
    netlog.stop(cur, log_id, NOW)
    assert netlog.active(cur) is None
    ev(cur, -5, "LATE1", "CHECK IN")                         # after the stop
    assert netlog.checkins(cur, netlog.get(cur, log_id), "KE8SWO", NOW + timedelta(minutes=10))["count"] == 3


def test_marks_and_export(cur):
    ev(cur, 10, "AG7FQ", "CHECK IN NO TRAFFIC", grid="EN16AB", snr=-18)
    ev(cur, 8, "W9BAD", "HELLO")
    log_id = netlog.start(cur, "@GHOSTNET", NOW, back_min=15)
    netlog.mark(cur, log_id, "w9bad", "strike", NOW)
    netlog.mark(cur, log_id, "N8VOX/M", "add", NOW, "on 2m simplex, all well")
    with pytest.raises(netlog.NetLogError):
        netlog.mark(cur, log_id, "HELLO", "add", NOW)
    d = netlog.checkins(cur, netlog.get(cur, log_id), "KE8SWO", NOW)
    assert [c["call"] for c in d["checkins"]] == ["AG7FQ", "N8VOX"] and [c["call"] for c in d["struck"]] == ["W9BAD"]
    assert d["checkins"][1]["source"] == "by hand" and d["checkins"][1]["report"] == "on 2m simplex, all well"
    text = netlog.format_log(d, "KE8SWO")
    assert "NET LOG @GHOSTNET" in text and "Check-ins: 2" in text and "AG7FQ" in text and "EN16AB" in text
    assert "-18" in text and "(by hand)" in text and "W9BAD" not in text and "Net control: KE8SWO" in text
    anon = netlog.format_log(d, "KE8SWO", anonymize=True)
    assert "AG7FQ" not in anon and "KE8SWO" not in anon and "STN-" in anon and "EN16 " in anon
    netlog.mark(cur, log_id, "W9BAD", "clear", NOW)
    assert netlog.checkins(cur, netlog.get(cur, log_id), "KE8SWO", NOW)["count"] == 3
    assert netlog.delete(cur, log_id) and netlog.listing(cur) == []


def test_bad_input(cur):
    with pytest.raises(netlog.NetLogError):
        netlog.start(cur, "@", NOW)
    with pytest.raises(netlog.NetLogError):
        netlog.start(cur, "@GHOSTNET", NOW, back_min=500)


def test_api(backend_module, temp_db):
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    c = TestClient(backend_module.app)
    assert c.get("/api/netlog").json()["active"] is None
    r = c.post("/api/netlog/start", json={"group": "@GHOSTNET", "back_min": 30})
    assert r.status_code == 200
    log_id = r.json()["id"]
    assert c.post("/api/netlog/start", json={"group": "@GHOSTNET"}).status_code == 422
    assert c.post(f"/api/netlog/{log_id}/mark", json={"call": "N8VOX", "action": "add", "note": "voice"}).status_code == 200
    d = c.get("/api/netlog").json()
    assert d["active"]["log"]["id"] == log_id and d["active"]["count"] == 1
    assert "N8VOX" in c.get(f"/api/netlog/{log_id}/export").text
    assert c.post(f"/api/netlog/{log_id}/stop").status_code == 200
    assert c.get("/api/netlog").json()["active"] is None
    assert c.post("/api/netlog/999/mark", json={"call": "N8VOX", "action": "add"}).status_code == 404
    assert c.delete(f"/api/netlog/{log_id}").status_code == 200
    assert c.get(f"/api/netlog/{log_id}").status_code == 404
