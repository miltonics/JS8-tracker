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
import core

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
    monkeypatch.setattr(core, "_js8_api_sock", ours)
    monkeypatch.setattr(core, "_js8_api_peer", {"addr": js8.getsockname(), "at": time.time()})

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
    monkeypatch.setattr(core, "enqueue_lookup", lambda call: None)
    monkeypatch.setattr(core, "tx_pending", tx.PendingStore())
    monkeypatch.setattr(core, "_read_rig", lambda wait=2.0: core.rig_state())
    with core.STATUS_LOCK:
        core.STATUS.update(current_dial_freq_hz=14078000, current_offset=1000, current_speed=1,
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

    with core.STATUS_LOCK:
        core.STATUS.update(current_dial_freq_hz=7078000, current_offset=1500, current_speed=0)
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
    monkeypatch.setattr(core, "_js8_api_peer", {"addr": None, "at": None})
    pid = _add(client)
    p = client.post("/api/nets/prepare", json={"plan_id": pid, "action": "switch"}).json()
    assert any("link" in w for w in p["warnings"])
    assert client.post("/api/nets/apply", json={"token": p["token"]}).status_code == 502
    assert client.get("/api/nets/plans").json()["session"] is None


# ---- By-hand frequency change from the station card ----

def test_parse_freq():
    assert nets.parse_freq("7.108") == 7_108_000
    assert nets.parse_freq("7108") == 7_108_000
    assert nets.parse_freq("7108000") == 7_108_000
    assert nets.parse_freq("14.078 MHz") == 14_078_000
    assert nets.parse_freq("3578 khz") == 3_578_000
    assert nets.parse_freq("7108000hz") == 7_108_000
    for bad in ("", "abc", "12", "7.5", "100"):          # 12, 7.5 and 100 MHz are in no amateur band
        with pytest.raises(nets.NetError):
            nets.parse_freq(bad)


def test_manual_qsy_confirm_apply_and_remember(client, fake_js8, backend_module):
    with core.STATUS_LOCK:
        core.STATUS.update(current_dial_freq_hz=7_107_000, current_offset=2203, current_speed=0)
    p = client.post("/api/rig/prepare-qsy", json={"freq": "7.108"}).json()
    assert p["kind"] == "net" and p["title"] == "Change frequency to 7.108 MHz (40m)?"
    assert [c["what"] for c in p["changes"]] == ["Dial"]            # offset and speed stay
    assert fake_js8.received() == []                               # preparing changes nothing
    assert client.get("/api/rig/recent").json()["items"] == []
    # a frequency token can't transmit or post, and is left usable after the refusal
    r = client.post("/api/tx/send", json={"token": p["token"]})
    assert r.status_code == 409 and "frequency change" in r.json()["detail"]
    assert client.post("/api/mail/apply-post", json={"token": p["token"]}).status_code == 409
    assert fake_js8.received() == []
    assert client.post("/api/nets/apply", json={"token": p["token"]}).status_code == 200
    got = [(m["type"], {k: v for k, v in m.get("params", {}).items() if k != "_ID"}) for m in fake_js8.received()]
    assert got == [("RIG.SET_FREQ", {"DIAL": 7_108_000})]          # dial only: no OFFSET, no SPEED
    assert client.post("/api/nets/apply", json={"token": p["token"]}).status_code == 409    # single use
    log = client.get("/api/tx/log").json()[0]
    assert log["mode"] == "qsy" and log["text"] == "QSY to 7.108 MHz (by hand)" and log["source"] == "net:manual"
    assert client.get("/api/nets/plans").json()["session"] is None                       # no net session started
    rec = client.get("/api/rig/recent").json()["items"]
    assert [r["dial_hz"] for r in rec] == [7_108_000] and rec[0]["band"] == "40m"
    assert client.delete("/api/rig/recent/7108000").status_code == 200
    assert client.get("/api/rig/recent").json()["items"] == []
    assert client.delete("/api/rig/recent/7108000").status_code == 404


def test_manual_qsy_refuses_out_of_band(client):
    r = client.post("/api/rig/prepare-qsy", json={"freq": "12.000"})
    assert r.status_code == 422 and "amateur band" in r.json()["detail"]


def test_recent_list_keeps_newest(cur):
    from datetime import timedelta
    t0 = datetime(2026, 12, 10, tzinfo=timezone.utc)
    for i in range(nets.RECENT_KEEP + 3):
        nets.remember_freq(cur, 7_000_000 + i * 1000, t0 + timedelta(minutes=i))
    nets.remember_freq(cur, 7_000_000, t0 + timedelta(hours=1))      # used again: back to the top
    got = [r["dial_hz"] for r in nets.recent_freqs(cur)]
    assert len(got) == nets.RECENT_KEEP and got[0] == 7_000_000


def test_one_off_date():
    p = nets.validate_plan({**GHOST, "days": [], "on_date": "2026-12-19", "start_utc": "14:00"})
    assert p["on_date"] == "2026-12-19" and p["days"] == ",".join(nets.DAYS)
    with pytest.raises(nets.NetError):
        nets.validate_plan({**GHOST, "on_date": "2026-12-19", "start_utc": None})     # needs a time
    with pytest.raises(nets.NetError):
        nets.validate_plan({**GHOST, "on_date": "19/12/2026"})
    assert nets.validate_plan({**GHOST, "on_date": ""})["on_date"] is None           # blank = weekly
    one = plan(on_date="2026-12-19", start_utc="14:00", days=p["days"])
    start = datetime(2026, 12, 19, 14, 0, tzinfo=timezone.utc)
    assert nets.occurrence(one, NOW, "next") == start and nets.occurrence(one, NOW, "last") is None
    assert nets.due_switch(one, NOW) is None
    assert nets.due_switch(one, start + timedelta(minutes=5)) == start
    assert nets.occurrence(one, start + timedelta(days=7), "next") is None          # never again
    assert not nets.one_off_over(one, start + timedelta(minutes=30))                 # 60 min net: still asking
    assert nets.one_off_over(one, start + timedelta(minutes=61))
    assert nets.plan_summary(one, start + timedelta(days=1))["next_start"] is None
    assert nets.plan_summary(one, start + timedelta(days=1))["over"] is True
    assert nets.plan_summary(plan(), NOW)["over"] is False                           # weekly nets never are


def test_one_off_api(client):
    soon = (datetime.now(timezone.utc) + timedelta(days=2)).date().isoformat()
    past = (datetime.now(timezone.utc) - timedelta(days=2)).date().isoformat()
    pid = _add(client, on_date=soon, start_utc="14:00", days=[])
    d = client.get("/api/nets/plans").json()["plans"][0]
    assert d["on_date"] == soon and d["next_start"].startswith(soon + "T14:00") and d["over"] is False
    r = client.post("/api/nets/plans", json={**GHOST, "on_date": past, "start_utc": "14:00"})
    assert r.status_code == 422 and "passed" in r.json()["detail"]
    import db
    con = db.connect()
    con.execute("UPDATE net_plans SET on_date = ? WHERE id = ?", (past, pid))       # it has happened
    con.commit(); con.close()
    assert client.get("/api/nets/plans").json()["plans"][0]["over"] is True
    # editing the notes of a past one-off is fine; moving it to another past date is not
    assert client.post("/api/nets/plans", json={**GHOST, "id": pid, "on_date": past, "start_utc": "14:00",
                                                "notes": "done"}).status_code == 200
    assert client.post("/api/nets/plans", json={**GHOST, "id": pid, "on_date": past, "start_utc": "15:00"}).status_code == 422
    assert client.post("/api/nets/plans", json={**GHOST, "id": pid, "on_date": None}).status_code == 200  # back to weekly


def test_speed_advice():
    assert nets.speed_advice([None, None]) is None
    assert nets.speed_advice([-5, -15]) == {"speed": "Turbo", "weakest": -15, "margin": 5, "ok": True}
    assert nets.speed_advice([-19, None])["speed"] == "Fast"            # Turbo needs -17 or better
    assert nets.speed_advice([-10, -21])["speed"] == "Normal"           # the weaker direction decides
    assert nets.speed_advice([-25])["speed"] == "Slow" and nets.speed_advice([-25])["ok"]
    barely = nets.speed_advice([-27])
    assert barely == {"speed": "Slow", "weakest": -27, "margin": 1, "ok": False}
    assert nets.speed_advice([-30])["speed"] is None


NET_LIST = """tab,frequency_khz,mode,bw,name,schedule,comment
Nets-D,7107,USB-D,3000,Test JS8 Net,Thu 8:00 PM,"01:00–01:30Z Fri · JS8Call @1500 Hz · @TESTNET check-ins"
Nets-D,3575,USB-D,3000,Daily Bridge,Daily,13:30-14:00Z windows · JS8Call
Nets-D,14078,USB-D,3000,Local time only,Wed 7:00 PM,JS8 net · weekly ET
Nets-D,3570,USB-D,3000,Olivia Net,Wed,Olivia 8/250 @900 Hz
Nets-D,abc,USB-D,3000,Bad freq,,JS8
"""


def test_parse_net_list():
    rows = nets.parse_net_list(NET_LIST)
    assert [r["name"] for r in rows] == ["Test JS8 Net", "Daily Bridge", "Local time only"]
    a, b, c = rows
    assert (a["dial_hz"], a["group_name"], a["offset_hz"], a["days"], a["start_utc"], a["duration_min"]) == \
        (7107000, "@TESTNET", 1500, ["FRI"], "01:00", 30)
    assert b["days"] == list(nets.DAYS) and b["start_utc"] == "13:30" and b["duration_min"] == 30
    assert c["start_utc"] is None and c["days"] is None and "Wed 7:00 PM" in c["notes"]   # local time: by hand
    olivia = [r for r in nets.parse_net_list(NET_LIST, js8_only=False) if r["name"] == "Olivia Net"][0]
    assert olivia["group_name"] is None and olivia["offset_hz"] is None                  # "@900 Hz" is no group
    assert nets.parse_net_list("") == []


def test_parse_list_api(backend_module, temp_db):
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    c = TestClient(backend_module.app)
    r = c.post("/api/nets/parse-list", json={"text": NET_LIST})
    assert r.status_code == 200 and len(r.json()["rows"]) == 3
    assert c.get("/api/nets/plans").json()["plans"] == []                    # nothing stored
    assert c.post("/api/nets/parse-list", json={"text": "x" * 2_000_001}).status_code == 413
