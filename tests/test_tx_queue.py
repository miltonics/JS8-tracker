"""JS8Call's queue: sends wait there until its box is empty, so the tracker
checks the box before every confirm, refuses to stack, and only counts a send
as gone out when JS8Call is seen transmitting that text."""

import json
import socket
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

import core
import db
import tx

pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

NOW = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)


@pytest.fixture
def cur(temp_db):
    con = db.connect()
    yield con.cursor()
    con.close()


def _log(cur, text, at, mode="send"):
    return tx.log_tx(cur, at, text, mode, "hb", "sent")


def test_waiting_fifo_and_halt(cur):
    a = _log(cur, "@HB HEARTBEAT EN82", NOW - timedelta(hours=11))
    b = _log(cur, "@HB HEARTBEAT EN82", NOW - timedelta(hours=1))
    _log(cur, "@TEAM #CHECKIN", NOW - timedelta(minutes=5), mode="box")       # box mode never waits
    _log(cur, "@HB HEARTBEAT EN82", NOW - timedelta(hours=30))                # too old to count
    assert [w["id"] for w in tx.waiting(cur, NOW)] == [a, b]
    assert tx.mark_keyed(cur, NOW, "KQ4BR HEARTBEAT SNR -08") is None         # an HB ack, not ours
    assert tx.mark_keyed(cur, NOW, "@HB HEARTBEAT EN82") == a                 # oldest first
    # the next frame a moment later is the same text: the continuation guard holds b back
    assert tx.mark_keyed(cur, NOW + timedelta(seconds=15), "@HB HEARTBEAT EN82") is None
    assert [w["id"] for w in tx.waiting(cur, NOW)] == [b]
    assert tx.clear_waiting(cur, NOW) == 1 and tx.waiting(cur, NOW) == []



def test_same_text_sent_again_after_it_went_out(cur):
    a = _log(cur, "@HB HEARTBEAT EN82", NOW)
    assert tx.mark_keyed(cur, NOW + timedelta(seconds=10), "@HB HEARTBEAT EN82") == a
    b = _log(cur, "@HB HEARTBEAT EN82", NOW + timedelta(seconds=60))         # a new one, a minute later
    assert tx.mark_keyed(cur, NOW + timedelta(seconds=75), "@HB HEARTBEAT EN82") == b


def test_later_send_going_out_settles_older_ones(cur):
    a = _log(cur, "@GHOSTNET SNR?", NOW - timedelta(minutes=30))
    b = _log(cur, "@HB HEARTBEAT EN82", NOW - timedelta(minutes=10))
    assert tx.mark_keyed(cur, NOW, "@HB HEARTBEAT EN82") == b
    row = cur.execute("SELECT keyed_at, cleared_at FROM tx_log WHERE id = ?", (a,)).fetchone()
    assert row[0] is None and row[1] is not None                                # halted or unseen
    assert tx.waiting(cur, NOW) == []


def test_keys_by_itself():
    assert tx.keys_by_itself("@HB HEARTBEAT EN82")
    assert not tx.keys_by_itself("@GHOSTNET #SITREP S:GREEN")
    assert not tx.keys_by_itself("KQ4BR SNR -12")


@pytest.fixture
def js8(backend_module, monkeypatch):
    """A fake JS8Call that answers TX.GET_TEXT with `box` and GET_CONFIG with `config`."""
    ours = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ours.bind(("127.0.0.1", 0))
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    sock.settimeout(0.2)
    # queue / free None: an older JS8Call that doesn't answer those (3.0.3 does)
    state = {"box": "", "config": {"AUTO_REPLY": True}, "sent": [], "run": True,
             "queue": None, "queued": [], "free": None, "ptt": False}
    monkeypatch.setattr(core, "_js8_api_sock", ours)
    monkeypatch.setattr(core, "_js8_api_peer", {"addr": sock.getsockname(), "at": time.time()})
    import ingest

    def serve():
        while state["run"]:
            try:
                msg = json.loads(sock.recvfrom(65535)[0])
            except (socket.timeout, OSError):
                continue
            pid = msg["params"].get("_ID")
            if msg["type"] == "TX.GET_TEXT":
                ingest._handle_js8call_api_packet({"type": "TX.TEXT", "value": state["box"], "params": {"_ID": pid}})
            elif msg["type"] == "STATION.GET_CONFIG":
                ingest._handle_js8call_api_packet({"type": "STATION.CONFIG", "value": "",
                                                   "params": {**state["config"], "_ID": pid}})
            elif msg["type"] == "TX.GET_QUEUE_DEPTH":
                if state["queue"] is not None:
                    ingest._handle_js8call_api_packet({"type": "TX.QUEUE_DEPTH", "value": "",
                                                       "params": {"DEPTH": state["queue"], "_ID": pid}})
            elif msg["type"] == "RIG.GET_PTT":
                if state["queue"] is not None:
                    ingest._handle_js8call_api_packet({"type": "RIG.PTT_STATUS", "value": "",
                                                       "params": {"PTT": state["ptt"], "MESSAGE": "", "_ID": pid}})
            elif msg["type"] == "RX.GET_FREE_OFFSETS":
                if state["free"] is not None:
                    ingest._handle_js8call_api_packet({"type": "RX.FREE_OFFSETS", "value": "", "params": {
                        "FREE": [{"LOW": a, "HIGH": b, "WIDTH": b - a} for a, b in state["free"]],
                        "SPEED": 0, "BANDWIDTH": 50, "LOW": 500, "HIGH": 2500, "_ID": pid}})
            elif msg["type"] == "RIG.TX_HALT":
                state["sent"].append(msg)
                if state["queue"] is not None:      # 3.0.3: clears the box, keeps the queue, loads the next
                    state["box"] = state["queued"].pop(0) if state["queued"] else ""
                    state["queue"] = len(state["queued"])
                    ingest._handle_js8call_api_packet({"type": "RIG.TX_HALT", "value": "",
                                                       "params": {"value": False, "_ID": pid}})
            else:
                state["sent"].append(msg)
    t = threading.Thread(target=serve, daemon=True)
    t.start()
    yield state
    state["run"] = False
    t.join(1)
    ours.close()
    sock.close()


@pytest.fixture
def client(backend_module, temp_db, monkeypatch):
    monkeypatch.setattr(core, "enqueue_lookup", lambda call: None)
    monkeypatch.setattr(core, "tx_pending", tx.PendingStore())
    with core.STATUS_LOCK:
        core.STATUS.update(my_call="KE8SWO", my_grid="EN82lk", current_band="40m")
    return TestClient(backend_module.app)


@pytest.mark.real_tx_check
def test_box_busy_needs_send_anyway(client, js8):
    js8["box"] = "KE8SWO: KQ4BR SNR -12"                       # an auto reply sitting in the box
    p = client.post("/api/hb/prepare", json={}).json()
    c = client.post("/api/tx/check", json={"token": p["token"]}).json()
    assert c["box_busy"] and c["box"] == js8["box"] and "isn't empty" in c["warnings"][0]
    r = client.post("/api/tx/send", json={"token": p["token"]})
    assert r.status_code == 409 and "isn't empty" in r.json()["detail"] and js8["sent"] == []
    assert client.post("/api/tx/send", json={"token": p["token"], "box_ok": True}).status_code == 200   # token kept
    time.sleep(0.3)
    assert [m["type"] for m in js8["sent"]] == ["TX.SEND_MESSAGE"]


@pytest.mark.real_tx_check
def test_no_stacking_until_it_goes_out_or_halt(client, js8):
    p = client.post("/api/hb/prepare", json={}).json()
    assert client.post("/api/tx/send", json={"token": p["token"]}).status_code == 200
    p2 = client.post("/api/tx/prepare", json={"to": "@GHOSTNET", "report_type": "CHECKIN",
                                              "values": {"S": "GOOD", "L": "EN82LK"}}).json()
    c = client.post("/api/tx/check", json={"token": p2["token"]}).json()
    assert c["blocked"] and "still waiting" in c["blocked"] and len(c["waiting"]) == 1
    r = client.post("/api/tx/send", json={"token": p2["token"], "box_ok": True})
    assert r.status_code == 409 and "Halt" in r.json()["detail"]
    assert client.get("/api/tx/waiting").json()["waiting"][0]["text"] == "@HB HEARTBEAT EN82"
    assert client.post("/api/tx/waiting/clear").json()["cleared"] == 1
    assert client.post("/api/tx/send", json={"token": p2["token"]}).status_code == 200
    # Put in box never stacks in the queue, so it isn't refused for waiting sends
    p3 = client.post("/api/hb/prepare", json={}).json()
    assert client.post("/api/tx/check", json={"token": p3["token"], "mode": "box"}).json()["blocked"] is None


@pytest.mark.real_tx_check
def test_auto_reply_off_warns_unless_it_keys_by_itself(client, js8):
    js8["config"] = {"AUTO_REPLY": False}
    p = client.post("/api/tx/prepare", json={"to": "@GHOSTNET", "report_type": "CHECKIN",
                                             "values": {"S": "GOOD", "L": "EN82LK"}}).json()
    c = client.post("/api/tx/check", json={"token": p["token"]}).json()
    assert c["auto_reply"] is False and any("press Send there" in w for w in c["warnings"])
    hb = client.post("/api/hb/prepare", json={}).json()
    assert not any("press Send" in w for w in client.post("/api/tx/check", json={"token": hb["token"]}).json()["warnings"])


@pytest.mark.real_tx_check
def test_check_with_used_token(client, js8):
    assert client.post("/api/tx/check", json={"token": "nope"}).status_code == 409


def _two_waiting(client, js8):
    """Two of ours handed to JS8Call: the first sits in its box, the second in its queue."""
    p = client.post("/api/hb/prepare", json={}).json()
    assert client.post("/api/tx/send", json={"token": p["token"]}).status_code == 200
    con = db.connect()
    try:
        tx.log_tx(con.cursor(), datetime.now(timezone.utc), "@GHOSTNET SNR?", "send", "snr-ask:@GHOSTNET", "sent")
        con.commit()
    finally:
        con.close()
    js8["box"], js8["queued"], js8["queue"] = "KE8SWO: @HB HEARTBEAT EN82", ["KE8SWO: @GHOSTNET SNR?"], 1


@pytest.mark.real_tx_check
def test_queue_depth_settles_waiting(client, js8):
    _two_waiting(client, js8)
    w = client.get("/api/tx/waiting").json()
    assert len(w["waiting"]) == 2 and w["can_halt"] and w["held_text"] == "JS8Call holds one in its box and 1 queued behind it."
    js8["box"], js8["queued"], js8["queue"] = "KE8SWO: @GHOSTNET SNR?", [], 0      # the HB went out unseen
    w = client.get("/api/tx/waiting").json()
    assert [x["text"] for x in w["waiting"]] == ["@GHOSTNET SNR?"]                  # oldest settled, newest kept
    js8["box"] = ""                                                                   # all gone
    assert client.get("/api/tx/waiting").json()["waiting"] == []


@pytest.mark.real_tx_check
def test_halt_drops_the_box_and_js8call_loads_the_next(client, js8):
    _two_waiting(client, js8)
    p = client.post("/api/tx/prepare", json={"to": "@GHOSTNET", "report_type": "CHECKIN",
                                             "values": {"S": "GOOD", "L": "EN82LK"}}).json()
    c = client.post("/api/tx/check", json={"token": p["token"]}).json()
    assert c["blocked"] and c["can_halt"] and "Halt: that drops the message" in c["blocked"]
    h = client.post("/api/js8call/halt").json()
    assert h["halted"] and [m["type"] for m in js8["sent"]].count("RIG.TX_HALT") == 1
    assert js8["box"] == "KE8SWO: @GHOSTNET SNR?" and [x["text"] for x in h["waiting"]] == ["@GHOSTNET SNR?"]
    h = client.post("/api/js8call/halt").json()
    assert h["waiting"] == [] and h["held_text"] == "JS8Call holds nothing."
    assert client.post("/api/tx/check", json={"token": p["token"]}).json()["blocked"] is None


@pytest.mark.real_tx_check
def test_halt_on_older_js8call_is_refused(client, js8):
    r = client.post("/api/js8call/halt")
    assert r.status_code == 504 and "Press Halt in JS8Call" in r.json()["detail"]


@pytest.mark.real_tx_check
def test_queue_behind_an_empty_box_needs_send_anyway(client, js8):
    js8["queue"] = 2                                  # JS8Call's own messages (HB acks) queued
    p = client.post("/api/tx/prepare", json={"to": "@GHOSTNET", "report_type": "CHECKIN",
                                             "values": {"S": "GOOD", "L": "EN82LK"}}).json()
    c = client.post("/api/tx/check", json={"token": p["token"]}).json()
    assert c["box_busy"] and c["blocked"] is None and any("2 messages queued" in w for w in c["warnings"])
    assert client.post("/api/tx/send", json={"token": p["token"]}).status_code == 409


@pytest.mark.real_tx_check
def test_free_offset_warning(client, js8, monkeypatch):
    monkeypatch.setitem(core.STATUS, "current_offset", None)
    js8["queue"], js8["free"] = 0, [(500, 1200), (1900, 2500)]
    with core.STATUS_LOCK:
        core.STATUS["current_offset"] = 1500
    p = client.post("/api/hb/prepare", json={}).json()
    c = client.post("/api/tx/check", json={"token": p["token"]}).json()
    assert c["offset"] == 1500 and any("Clear now: 500–1200, 1900–2500 Hz" in w for w in c["warnings"])
    with core.STATUS_LOCK:
        core.STATUS["current_offset"] = 2000
    c = client.post("/api/tx/check", json={"token": p["token"]}).json()
    assert not any("offset" in w for w in c["warnings"])
    js8["free"] = []
    with core.STATUS_LOCK:
        core.STATUS["current_offset"] = 1500
    c = client.post("/api/tx/check", json={"token": p["token"]}).json()
    assert any("No clear offset" in w for w in c["warnings"])
