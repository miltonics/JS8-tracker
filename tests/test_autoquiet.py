"""Automatic quiet mode at a net plan's scheduled time (stand-in JS8Call, nothing real is sent)."""

from datetime import datetime, timedelta, timezone

import pytest

import autoquiet
import core
import db
import nets
import quiet

ON = {"AUTO_REPLY": True, "JS8HB": True, "HBACK": True, "HB_TIMER_ACTIVE": True}
START = datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc)          # a Sunday


@pytest.fixture
def js8(monkeypatch):
    state = dict(ON)
    sent = []

    def send(msg_type, value, params=None):
        sent.append((msg_type, value))
        key = {c: k for k, c, _ in quiet.SWITCHES}.get(msg_type)
        if key:
            state[key] = value == "true"

    monkeypatch.setattr(core, "send_js8call", send)
    monkeypatch.setattr(core, "_read_js8_config", lambda wait=2.0: dict(state))
    monkeypatch.setattr(autoquiet.time, "sleep", lambda s: None)
    return state, sent


def _add_plan(**over):
    p = nets.validate_plan({"name": "Sunday net", "dial_hz": 7_078_000, "days": ["SUN"], "start_utc": "18:00",
                            "duration_min": 60, "quiet": True, "auto_quiet": True, **over})
    con = db.connect()
    try:
        cur = con.cursor()
        cur.execute(f"INSERT INTO net_plans ({', '.join(p)}) VALUES ({', '.join('?' for _ in p)})", list(p.values()))
        con.commit()
        return cur.lastrowid
    finally:
        con.close()


def _quiet_state():
    con = db.connect()
    try:
        return quiet.state(con.cursor())
    finally:
        con.close()


def test_auto_quiet_needs_start_and_length():
    with pytest.raises(nets.NetError, match="start time and a length"):
        nets.validate_plan({"name": "x", "dial_hz": 7_078_000, "auto_quiet": True, "start_utc": "18:00"})
    with pytest.raises(nets.NetError, match="start time and a length"):
        nets.validate_plan({"name": "x", "dial_hz": 7_078_000, "auto_quiet": True, "duration_min": 60})
    p = nets.validate_plan({"name": "x", "dial_hz": 7_078_000, "auto_quiet": True,
                            "start_utc": "18:00", "duration_min": 60})
    assert p["auto_quiet"] == 1 and p["quiet"] == 1                     # automatic implies quiet


def test_off_at_start_back_at_end_once(temp_db, js8):
    state, sent = js8
    _add_plan()
    assert autoquiet.tick(START - timedelta(minutes=1)) is None and sent == []     # only the clock starts it
    assert autoquiet.tick(START + timedelta(seconds=20)) == "on"
    assert not any(state.values()) and _quiet_state()
    assert autoquiet.tick(START + timedelta(minutes=30)) is None                     # still on the net
    n = len(sent)
    assert autoquiet.tick(START + timedelta(minutes=60)) == "off"
    assert state == ON and _quiet_state() is None
    assert autoquiet.tick(START + timedelta(minutes=61)) is None and len(sent) == n + 4   # not again this week
    assert autoquiet.tick(START + timedelta(days=7, seconds=5)) == "on"            # next Sunday


def test_plain_quiet_plan_is_left_to_the_confirm(temp_db, js8):
    _add_plan(auto_quiet=False)
    assert autoquiet.tick(START + timedelta(seconds=20)) is None and js8[1] == []


def test_already_quiet_by_hand_is_left_alone(temp_db, js8):
    con = db.connect()
    try:
        quiet.enter(con.cursor(), ON, START)
        con.commit()
    finally:
        con.close()
    _add_plan()
    assert autoquiet.tick(START + timedelta(seconds=20)) == "skip"
    assert autoquiet.tick(START + timedelta(minutes=60)) is None
    assert js8[1] == [] and _quiet_state()                              # the operator restores it


def test_restored_by_hand_before_the_end(temp_db, js8):
    _add_plan()
    autoquiet.tick(START + timedelta(seconds=20))
    con = db.connect()
    try:
        quiet.leave(con.cursor())
        con.commit()
    finally:
        con.close()
    assert autoquiet.tick(START + timedelta(minutes=60)) == "skip"


def test_js8call_silent_retries_later(temp_db, js8, monkeypatch):
    _add_plan()
    assert autoquiet.tick(START + timedelta(seconds=20), read_config=lambda: None) is None
    assert autoquiet.tick(START + timedelta(seconds=40)) == "on"


def test_switch_confirm_leaves_quiet_to_the_clock(backend_module, temp_db, js8, monkeypatch):
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    monkeypatch.setattr(core, "_read_rig", lambda wait=1.5: {"dial_hz": 14_078_000, "offset_hz": 1500, "speed": 0})
    pid = _add_plan()
    p = TestClient(backend_module.app).post("/api/nets/prepare", json={"plan_id": pid, "action": "switch"}).json()
    assert p["quiet"] is False and any("by itself" in w for w in p["warnings"])
