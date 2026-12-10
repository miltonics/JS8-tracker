"""The heart: heartbeat text, repeat timing (asks, never sends alone), acks."""

import json
import socket
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import pytest

import coverage
import hb
import tx

pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

NOW = datetime(2026, 12, 10, 23, 0, tzinfo=timezone.utc)


@pytest.fixture
def cur():
    c = sqlite3.connect(":memory:").cursor()
    coverage.init_schema(c)
    hb.init_schema(c)
    return c


def test_text_for():
    assert hb.text_for("EN82lk", 4) == "@HB HEARTBEAT EN82"
    assert hb.text_for("en82LK", 6) == "@HB HEARTBEAT EN82lk"
    assert hb.text_for("EN82", 6) == "@HB HEARTBEAT EN82"
    with pytest.raises(hb.HbError):
        hb.text_for(None, 4)


def test_settings_validated(cur):
    assert hb.save_settings(cur, repeat_min=15, grid_chars=6)["repeat_min"] == 15
    for kw in ({"repeat_min": 7}, {"grid_chars": 5}):
        with pytest.raises(hb.HbError):
            hb.save_settings(cur, **kw)


def test_due_counts_js8call_heartbeats_and_skip(cur):
    assert hb.due(cur, NOW) is None                                      # repeat off
    hb.save_settings(cur, repeat_min=15)
    assert hb.due(cur, NOW)                                              # never sent: due now
    cur.execute("INSERT INTO tx_sent VALUES (?, '40m', 'KE8SWO: @HB HEARTBEAT EN82', 'hb', '@HB')",
                ((NOW - timedelta(minutes=5)).isoformat(),))           # sent from JS8Call's own timer
    assert hb.due(cur, NOW) is None
    assert hb.next_at(cur, NOW) == (NOW + timedelta(minutes=10)).isoformat()
    later = NOW + timedelta(minutes=11)
    assert hb.due(cur, later)
    hb.skip(cur, later)                                                  # Skip: wait a whole interval
    assert hb.due(cur, later + timedelta(minutes=14)) is None
    assert hb.due(cur, later + timedelta(minutes=15))


def test_overview_acks(cur):
    t = (NOW - timedelta(minutes=3)).isoformat()
    cur.execute("INSERT INTO tx_sent VALUES (?, '40m', 'KE8SWO: @HB HEARTBEAT EN82', 'hb', '@HB')", (t,))
    for call, snr, rx in (("K5AHS", -21, -9), ("KD9KUA", 4, 1)):
        ts = (NOW - timedelta(minutes=2)).isoformat()
        cur.execute("INSERT INTO rf_obs VALUES (?, ?, 'out', '40m', ?, 'hb')", (ts, call, snr))
        cur.execute("INSERT INTO rf_obs VALUES (?, ?, 'in', '40m', ?, 'msg')", (ts, call, rx))
    o = hb.overview(cur, "KE8SWO", "EN82lk", NOW)
    assert o["text"] == "@HB HEARTBEAT EN82" and o["last_sent_at"] == t and o["last_acks"] == 2
    assert {(r["call"], r["they_hear_you"], r["you_hear_them"]) for r in o["recent"][0]["replies"]} == \
        {("K5AHS", -21, -9), ("KD9KUA", 4, 1)}


# ---- API ------------------------------------------------------------------------

@pytest.fixture
def fake_js8(backend_module, monkeypatch):
    ours = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ours.bind(("127.0.0.1", 0))
    js8 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    js8.bind(("127.0.0.1", 0))
    js8.settimeout(1)
    monkeypatch.setattr(backend_module, "_js8_api_sock", ours)
    monkeypatch.setattr(backend_module, "_js8_api_peer", {"addr": js8.getsockname(), "at": time.time()})
    yield js8
    ours.close()
    js8.close()


@pytest.fixture
def client(backend_module, temp_db, monkeypatch):
    monkeypatch.setattr(backend_module, "enqueue_lookup", lambda call: None)
    monkeypatch.setattr(backend_module, "tx_pending", tx.PendingStore())
    with backend_module.STATUS_LOCK:
        backend_module.STATUS.update(my_call="KE8SWO", my_grid="EN82lk")
    return TestClient(backend_module.app)


def test_send_heartbeat_through_confirm(client, fake_js8):
    assert client.get("/api/hb").json()["last_sent_at"] is None
    p = client.post("/api/hb/prepare", json={}).json()
    assert p["text"] == "@HB HEARTBEAT EN82" and p["source"] == "hb" and p["kind"] == "tx"
    assert client.post("/api/nets/apply", json={"token": p["token"]}).status_code == 409   # not a QSY
    assert client.post("/api/tx/send", json={"token": p["token"]}).status_code == 200
    assert json.loads(fake_js8.recvfrom(65535)[0])["value"] == "@HB HEARTBEAT EN82"
    d = client.get("/api/hb").json()
    assert d["last_sent_at"] is not None and d["settings"]["last_sent_at"] == d["last_sent_at"]
    again = client.post("/api/hb/prepare", json={}).json()
    assert any("min ago" in w for w in again["warnings"])


def test_repeat_settings_due_and_skip(client):
    assert client.post("/api/hb/settings", json={"repeat_min": 7}).status_code == 422
    client.post("/api/hb/settings", json={"repeat_min": 15, "grid_chars": 6})
    d = client.get("/api/hb").json()
    assert d["due"] and d["text"] == "@HB HEARTBEAT EN82lk"
    p = client.post("/api/hb/prepare", json={"repeat": True}).json()
    assert p["source"] == "hb:repeat" and any("Repeat every 15" in w for w in p["warnings"])
    client.post("/api/hb/skip")
    assert client.get("/api/hb").json()["due"] is None
