"""Net switcher: plan validation, schedule maths, due items, sessions, and the
confirm-then-change path (against a fake JS8Call, never the real one)."""

import json
import socket
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import pytest

import nets
import tx

pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

# Thursday 10 Dec 2026, 18:10 UTC
NOW = datetime(2026, 12, 10, 18, 10, tzinfo=timezone.utc)
GHOST = {"name": "GhostNet 40m", "group_name": "@ghostnet", "dial_hz": 7078000, "offset_hz": 1500,
         "speed": "normal", "days": ["THU"], "start_utc": "18:00", "duration_min": 60, "heartbeat_min": 30}


def test_validate_plan():
    p = nets.validate_plan(GHOST)
    assert p["group_name"] == "@GHOSTNET" and p["speed"] == 0 and p["days"] == "THU" and p["start_utc"] == "18:00"
    assert nets.validate_plan({**GHOST, "start_utc": "6:05", "speed": None, "days": "mon,fri"})["start_utc"] == "06:05"
    for bad in ({"name": ""}, {"dial_hz": 12_000_000}, {"offset_hz": 4000}, {"speed": "WARP"},
                {"days": []}, {"start_utc": "25:00"}, {"group_name": "GHOST"}, {"heartbeat_min": 2}):
        with pytest.raises((nets.NetError, ValueError)):
            nets.validate_plan({**GHOST, **bad})


def plan(**kw):
    p = {**nets.validate_plan(GHOST), "id": 1, "last_handled_at": None}
    p.update(kw)
    return p


def test_occurrences_and_due():
    p = plan()
    assert nets.occurrence(p, NOW, "last") == datetime(2026, 12, 10, 18, 0, tzinfo=timezone.utc)
    assert nets.occurrence(p, NOW, "next") == datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc)
    assert nets.due_switch(p, NOW) == datetime(2026, 12, 10, 18, 0, tzinfo=timezone.utc)
    assert nets.due_switch(p, NOW + timedelta(hours=2)) is None                 # long over
    assert nets.due_switch(plan(last_handled_at="2026-12-10T18:00:00+00:00"), NOW) is None
    assert nets.due_switch(plan(start_utc=None), NOW) is None                   # by hand only
    assert nets.due_switch(plan(enabled=0), NOW) is None
    assert nets.due_switch(plan(days="FRI"), NOW) is None


def test_changes():
    p = plan()
    rig = {"dial_hz": 14078000, "offset_hz": 1000, "speed": 1}
    ch = nets.changes(p, rig)
    assert [c["what"] for c in ch] == ["Dial", "Offset", "Speed"]
    assert ch[0]["from"] == "14.078 MHz (20m)" and ch[0]["to"] == "7.078 MHz (40m)" and ch[2]["to"] == "Normal"
    assert nets.changes(p, {"dial_hz": 7078000, "offset_hz": 1500, "speed": 0}) == []


@pytest.fixture
def cur():
    con = sqlite3.connect(":memory:")
    c = con.cursor()
    nets.init_schema(c)
    yield c
    con.close()


def test_session_return_and_heartbeat_due(cur):
    p = plan()
    nets.start_session(cur, p, {"dial_hz": 14078000, "offset_hz": 1000, "speed": 1}, NOW)
    s = nets.get_session(cur)
    assert s["prev_dial_hz"] == 14078000 and s["ends_at"] == (NOW + timedelta(minutes=60)).isoformat()
    assert nets.due_items(cur, [p], NOW) == []                                   # on it: no switch prompt
    later = NOW + timedelta(minutes=31)
    assert [d["action"] for d in nets.due_items(cur, [p], later)] == ["heartbeat"]
    nets.note_heartbeat(cur, later)
    assert nets.due_items(cur, [p], later + timedelta(minutes=5)) == []
    assert [d["action"] for d in nets.due_items(cur, [p], NOW + timedelta(minutes=61))] == ["return", "heartbeat"]


def test_switching_net_to_net_keeps_home(cur):
    nets.start_session(cur, plan(), {"dial_hz": 14078000, "offset_hz": 1000, "speed": 1}, NOW)
    nets.start_session(cur, plan(id=2, dial_hz=3578000), {"dial_hz": 7078000, "offset_hz": 1500, "speed": 0}, NOW)
    assert nets.get_session(cur)["prev_dial_hz"] == 14078000


# ---- API ------------------------------------------------------------------------

@pytest.fixture
def fake_js8(backend_module, monkeypatch):
    ours = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ours.bind(("127.0.0.1", 0))
    js8 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    js8.bind(("127.0.0.1", 0))
    js8.settimeout(0.5)
    monkeypatch.setattr(backend_module, "_js8_api_sock", ours)
    monkeypatch.setattr(backend_module, "_js8_api_peer", {"addr": js8.getsockname(), "at": time.time()})

    class Fake:
        def received(self):
            out = []
            try:
                while True:
                    out.append(json.loads(js8.recvfrom(65535)[0]))
            except socket.timeout:
                return out
    yield Fake()
    ours.close()
    js8.close()


@pytest.fixture
def client(backend_module, temp_db, monkeypatch):
    monkeypatch.setattr(backend_module, "enqueue_lookup", lambda call: None)
    monkeypatch.setattr(backend_module, "tx_pending", tx.PendingStore())
    monkeypatch.setattr(backend_module, "_read_rig", lambda wait=2.0: backend_module.rig_state())
    with backend_module.STATUS_LOCK:
        backend_module.STATUS.update(current_dial_freq_hz=14078000, current_offset=1000, current_speed=1,
                                     my_grid="EN82lk", my_call="KE8SWO")
    return TestClient(backend_module.app)


def _add(client, **kw):
    r = client.post("/api/nets/plans", json={**GHOST, "start_utc": None, **kw})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_plan_crud(client):
    pid = _add(client)
    assert client.post("/api/nets/plans", json={**GHOST, "dial_hz": 5}).status_code == 422
    d = client.get("/api/nets/plans").json()
    assert d["plans"][0]["band"] == "40m" and d["plans"][0]["dial_mhz"] == "7.078 MHz" and d["due"] == []
    client.post("/api/nets/plans", json={**GHOST, "id": pid, "name": "Renamed"})
    assert client.get("/api/nets/plans").json()["plans"][0]["name"] == "Renamed"
    assert client.delete(f"/api/nets/plans/{pid}").status_code == 200
    assert client.delete(f"/api/nets/plans/{pid}").status_code == 404


def test_switch_then_return(client, fake_js8, backend_module):
    pid = _add(client)
    p = client.post("/api/nets/prepare", json={"plan_id": pid, "action": "switch"}).json()
    assert p["kind"] == "net" and [c["what"] for c in p["changes"]] == ["Dial", "Offset", "Speed"]
    assert fake_js8.received() == []                                  # preparing changes nothing
    assert client.post("/api/nets/apply", json={"token": p["token"]}).status_code == 200
    cmds = fake_js8.received()
    assert [(c["type"], {k: v for k, v in c["params"].items() if k != "_ID"}) for c in cmds] == [
        ("RIG.SET_FREQ", {"DIAL": 7078000, "OFFSET": 1500}), ("MODE.SET_SPEED", {"SPEED": 0})]
    assert client.post("/api/nets/apply", json={"token": p["token"]}).status_code == 409   # single use
    s = client.get("/api/nets/plans").json()["session"]
    assert s["plan_id"] == pid and s["prev_dial_hz"] == 14078000
    assert client.get("/api/tx/log").json()[0]["mode"] == "qsy"

    with backend_module.STATUS_LOCK:
        backend_module.STATUS.update(current_dial_freq_hz=7078000, current_offset=1500, current_speed=0)
    r = client.post("/api/nets/prepare", json={"plan_id": pid, "action": "return"}).json()
    assert r["changes"][0]["to"] == "14.078 MHz (20m)"
    client.post("/api/nets/apply", json={"token": r["token"]})
    assert fake_js8.received()[0]["params"]["DIAL"] == 14078000
    assert client.get("/api/nets/plans").json()["session"] is None


def test_tx_token_cannot_change_frequency(client, fake_js8):
    p = client.post("/api/tx/prepare", json={"to": "@TEAM", "report_type": "CHECKIN", "values": {"S": "GOOD"}}).json()
    assert client.post("/api/nets/apply", json={"token": p["token"]}).status_code == 409
    assert fake_js8.received() == []


def test_scheduled_due_skip_and_heartbeat(client, fake_js8):
    start = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%H:%M")
    pid = _add(client, start_utc=start, days=nets.DAYS)
    due = client.get("/api/nets/plans").json()["due"]
    assert [(d["action"], d["plan_id"]) for d in due] == [("switch", pid)]
    client.post("/api/nets/skip", json={"plan_id": pid, "action": "switch", "occurrence": due[0]["occurrence"]})
    assert client.get("/api/nets/plans").json()["due"] == []

    hb = client.post("/api/nets/prepare", json={"plan_id": pid, "action": "heartbeat"}).json()
    assert hb["kind"] == "tx" and hb["text"] == "@HB HEARTBEAT EN82" and hb["source"] == f"net-hb:{pid}"
    client.post("/api/tx/send", json={"token": hb["token"]})
    assert fake_js8.received()[0]["value"] == "@HB HEARTBEAT EN82"


def test_apply_without_js8call(client, backend_module, monkeypatch):
    monkeypatch.setattr(backend_module, "_js8_api_peer", {"addr": None, "at": None})
    pid = _add(client)
    p = client.post("/api/nets/prepare", json={"plan_id": pid, "action": "switch"}).json()
    assert any("link" in w for w in p["warnings"])
    assert client.post("/api/nets/apply", json={"token": p["token"]}).status_code == 502
    assert client.get("/api/nets/plans").json()["session"] is None
