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


def test_ack_checkins(backend_module, temp_db, monkeypatch):
    """Ack check-ins: '@GROUP QSL CALL …' for the ones not acked yet, through the confirm token."""
    pytest.importorskip("httpx")
    import socket
    import time
    import core
    import db
    import tx
    from fastapi.testclient import TestClient
    ours, js8 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM), socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ours.bind(("127.0.0.1", 0))
    js8.bind(("127.0.0.1", 0))
    monkeypatch.setattr(core, "_js8_api_sock", ours)
    monkeypatch.setattr(core, "_js8_api_peer", {"addr": js8.getsockname(), "at": time.time()})
    monkeypatch.setattr(core, "tx_pending", tx.PendingStore())
    monkeypatch.setattr(core, "enqueue_lookup", lambda call: None)
    c = TestClient(backend_module.app)
    log_id = c.post("/api/netlog/start", json={"group": "@GHOSTNET", "back_min": 30}).json()["id"]
    now = datetime.now(timezone.utc)
    con = db.connect()
    for i, (src, text) in enumerate([("AG7FQ", "CHECK IN ND"), ("KC1WCM/P", "CH IN NH"), ("KR4QMP", "CK IN")]):
        con.execute("""INSERT INTO events (id, timestamp, source_station, group_name, raw_text, event_type,
                       hearing_layer, confidence) VALUES (?, ?, ?, '@GHOSTNET', ?, 'group_message', 'direct', 'high')""",
                    (f"e{i}", (now - timedelta(minutes=10 - i)).isoformat(), src, f"{src}: @GHOSTNET {text}"))
    con.commit()
    con.close()
    c.post(f"/api/netlog/{log_id}/mark", json={"call": "KR4QMP", "action": "strike"})
    p = c.post(f"/api/netlog/{log_id}/ack/prepare").json()
    assert p["text"] == "@GHOSTNET QSL AG7FQ KC1WCM/P" and p["calls"] == ["AG7FQ", "KC1WCM"] and p["kind"] == "tx"
    assert c.get(f"/api/netlog/{log_id}").json()["to_ack"] == 2           # preparing acks nothing
    assert c.post("/api/tx/send", json={"token": p["token"]}).status_code == 200
    con = db.connect()
    assert tx.mark_keyed(con.cursor(), datetime.now(timezone.utc), "KE8SWO: @GHOSTNET QSL AG7FQ KC1WCM/P")   # went out
    con.commit()
    con.close()
    d = c.get(f"/api/netlog/{log_id}").json()
    assert d["to_ack"] == 0 and all(x["acked_at"] for x in d["checkins"])
    assert c.post(f"/api/netlog/{log_id}/ack/prepare").status_code == 422      # nothing left
    c.post(f"/api/netlog/{log_id}/mark", json={"call": "KR4QMP", "action": "clear"})   # put back
    p2 = c.post(f"/api/netlog/{log_id}/ack/prepare").json()
    assert p2["text"] == "@GHOSTNET QSL KR4QMP"
    assert c.post("/api/tx/send", json={"token": p2["token"]}).status_code == 200
    con = db.connect()
    tx.clear_waiting(con.cursor(), datetime.now(timezone.utc))              # halted: doesn't count
    con.commit()
    con.close()
    assert [x["call"] for x in c.get(f"/api/netlog/{log_id}").json()["checkins"] if not x["acked_at"]] == ["KR4QMP"]
    ours.close()
    js8.close()


def test_own_portable_station_checks_in(cur):
    ev(cur, 10, "KE8SWO", "QSL ALL")                         # net control: not a check-in
    ev(cur, 8, "KE8SWO/P", "CHECK IN FROM THE TRUCK")        # your portable station is one
    netlog.start(cur, "@GHOSTNET", NOW, back_min=30)
    d = netlog.checkins(cur, netlog.active(cur), "KE8SWO", NOW)
    assert [(c["call"], c["as_heard"]) for c in d["checkins"]] == [("KE8SWO", "KE8SWO/P")]
    assert d["checkins"][0]["report"] == "CHECK IN FROM THE TRUCK"
