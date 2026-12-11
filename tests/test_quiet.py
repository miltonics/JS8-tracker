"""Quiet mode: plan, save/restore, token kind, API with a stand-in JS8Call (nothing real is sent)."""

import sqlite3
from datetime import datetime, timezone

import pytest

import quiet
import tx

NOW = datetime(2026, 12, 11, 1, 0, tzinfo=timezone.utc)
ON = {"AUTO_REPLY": True, "JS8HB": True, "HBACK": True, "HB_TIMER_ACTIVE": False}


def test_plan_on_skips_what_is_already_off_and_timer_first():
    cfg = {**ON, "HB_TIMER_ACTIVE": True}
    steps = quiet.plan(cfg, "on")
    assert [s["command"] for s in steps] == ["STATION.SET_HB_TIMER", "STATION.SET_HBACK",
                                             "STATION.SET_JS8HB", "STATION.SET_AUTO_REPLY"]
    assert all(s["value"] == "false" for s in steps)
    assert [s["key"] for s in quiet.plan(ON, "on")] == ["HBACK", "JS8HB", "AUTO_REPLY"]


def test_restore_puts_back_only_what_was_on():
    c = sqlite3.connect(":memory:").cursor()
    quiet.init_schema(c)
    quiet.enter(c, ON, NOW)
    off = {k: False for k in ON}
    steps = quiet.plan(off, "off", quiet.state(c)["saved"])
    assert [s["key"] for s in steps] == ["AUTO_REPLY", "JS8HB", "HBACK"] and all(s["value"] == "true" for s in steps)
    quiet.enter(c, off, NOW)                                  # pressed again while quiet: keep the first save
    assert quiet.state(c)["saved"]["AUTO_REPLY"] is True
    assert quiet.check({**off, "AUTO_REPLY": True}, steps) == ["HB networking is still off", "HB acknowledgements is still off"]
    quiet.leave(c)
    assert quiet.state(c) is None


def test_token_kind():
    store = tx.PendingStore()
    tok, _ = store.add("quiet on", NOW, "quiet:on", {})
    with pytest.raises(tx.TxError, match="settings change, not a transmission"):
        store.take(tok, NOW, kind="tx")
    assert store.take(tok, NOW, kind="quiet").source == "quiet:on"


@pytest.fixture
def fake_js8(backend_module, monkeypatch):
    state = dict(ON)
    sent = []

    def send(msg_type, value, params=None):
        sent.append((msg_type, value))
        key = {c: k for k, c, _ in quiet.SWITCHES}.get(msg_type)
        if key:
            state[key] = value == "true"

    monkeypatch.setattr(backend_module, "send_js8call", send)
    monkeypatch.setattr(backend_module, "_read_js8_config", lambda wait=2.0: dict(state))
    return state, sent


def test_api_quiet_round_trip(backend_module, temp_db, fake_js8):
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    state, sent = fake_js8
    c = TestClient(backend_module.app)
    assert c.post("/api/quiet/prepare", json={"action": "off"}).status_code == 409    # not quiet yet
    p = c.post("/api/quiet/prepare", json={"action": "on"}).json()
    assert [x["what"] for x in p["changes"]] == ["HB acknowledgements", "HB networking", "Auto reply"]
    assert sent == []                                                              # prepare changes nothing
    assert c.post("/api/tx/send", json={"token": p["token"], "mode": "send"}).status_code == 409
    r = c.post("/api/quiet/apply", json={"token": p["token"]}).json()
    assert r["ok"] and not any(state.values())
    assert c.get("/api/hb").json()["due"] is False and c.get("/api/quiet").json()["quiet"]
    p = c.post("/api/quiet/prepare", json={"action": "off"}).json()
    assert [x["what"] for x in p["changes"]] == ["Auto reply", "HB networking", "HB acknowledgements"]
    assert c.post("/api/quiet/apply", json={"token": p["token"]}).json()["ok"]
    assert state == ON and c.get("/api/quiet").json()["quiet"] is None
    log = c.get("/api/tx/log").json()
    assert any(e["text"].startswith("Quiet mode on:") for e in log) and any(e["text"].startswith("Quiet mode off:") for e in log)


def test_api_old_js8call(backend_module, temp_db, monkeypatch):
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    monkeypatch.setattr(backend_module, "send_js8call", lambda *a, **k: None)
    monkeypatch.setattr(backend_module, "_read_js8_config", lambda wait=2.0: None)
    r = TestClient(backend_module.app).post("/api/quiet/prepare", json={"action": "on"})
    assert r.status_code == 503 and "GET_CONFIG" in r.json()["detail"]


# ---- net plan hook: quiet with the switch, restore with the Return ----

def test_net_plan_quiet_switch_and_return(backend_module, temp_db, fake_js8, monkeypatch):
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    state, sent = fake_js8
    monkeypatch.setattr(backend_module, "tx_pending", tx.PendingStore())
    monkeypatch.setattr(backend_module, "_read_rig", lambda wait=2.0: backend_module.rig_state())
    with backend_module.STATUS_LOCK:
        backend_module.STATUS.update(current_dial_freq_hz=14078000, current_offset=1000, current_speed=1)
    c = TestClient(backend_module.app)
    plan = {"name": "GhostNet", "group_name": "@GHOSTNET", "dial_hz": 7107000, "quiet": True}
    pid = c.post("/api/nets/plans", json=plan).json()["id"]
    assert c.get("/api/nets/plans").json()["plans"][0]["quiet"] == 1
    p = c.post("/api/nets/prepare", json={"plan_id": pid, "action": "switch"}).json()
    assert p["quiet"] and [x["what"] for x in p["changes"]] == ["Dial", "HB acknowledgements", "HB networking", "Auto reply"]
    assert [m for m, _ in sent] == []                                        # prepare sends nothing
    r = c.post("/api/nets/apply", json={"token": p["token"]}).json()
    assert r["ok"] and r["quiet_missed"] == []
    assert [m for m, _ in sent] == ["RIG.SET_FREQ", "STATION.SET_HBACK", "STATION.SET_JS8HB", "STATION.SET_AUTO_REPLY"]
    assert not any(state.values()) and c.get("/api/quiet").json()["quiet"]
    p = c.post("/api/nets/prepare", json={"plan_id": pid, "action": "return"}).json()
    # the stand-in does not move the dial, so only the settings are left to put back
    assert [x["what"] for x in p["changes"]] == ["Auto reply", "HB networking", "HB acknowledgements"]
    assert c.post("/api/nets/apply", json={"token": p["token"]}).json()["quiet_missed"] == []
    assert state == ON and c.get("/api/quiet").json()["quiet"] is None
    # a plan without the box leaves JS8Call settings alone
    pid2 = c.post("/api/nets/plans", json={**plan, "name": "Plain", "quiet": False}).json()["id"]
    p = c.post("/api/nets/prepare", json={"plan_id": pid2, "action": "switch"}).json()
    assert not p["quiet"] and [x["what"] for x in p["changes"]] == ["Dial"]
