"""Transmit: report encoding, confirm tokens, schedules, and the send path.

A local UDP socket stands in for JS8Call, so nothing here can reach a real
radio: the backend only sends to the address JS8Call's packets came from,
and in tests that is always the fake.
"""

import json
import socket
import time
from datetime import datetime, timedelta, timezone

import pytest

import tx
from tactical_parser import parse_js8t_report

pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402
import core
import ingest

NOW = datetime(2026, 12, 10, 15, 30, tzinfo=timezone.utc)


# ---- encoding -----------------------------------------------------------------

def test_encode_spot_with_now_time():
    text = tx.encode_report("spot", {"S": "2", "A": "digging: near #4 road", "L": "en82lk", "T": "now"}, "@team", NOW)
    assert text == "@TEAM #SPOT S:2 A:DIGGING NEAR 4 ROAD L:EN82LK T:101530Z"
    rtype, fields = parse_js8t_report(text)
    assert rtype == "SPOT" and fields["ACTIVITY"] == "DIGGING NEAR 4 ROAD" and fields["TIME"] == "101530Z"


@pytest.mark.parametrize("form", tx.FORMS, ids=lambda f: f["tag"])
def test_every_form_round_trips_through_our_parser(form):
    values = {f["key"]: (f["options"][0] if f.get("kind") == "choice" else "EN82" if f.get("kind") == "location"
                         else "NOW" if f.get("kind") == "time" else f"V{i}") for i, f in enumerate(form["fields"])}
    text = tx.encode_report(form["tag"], values, "KE8SWO", NOW)
    rtype, fields = parse_js8t_report(text)
    names = {k: n for k, n in __import__("tactical_parser").JS8T_TYPES[form["tag"]][1].items()}
    expected = {names[k]: (tx.dtg(NOW) if v == "NOW" else v) for k, v in values.items()}
    assert fields == expected


def test_encode_errors():
    with pytest.raises(tx.TxError):
        tx.encode_report("NOPE", {"S": "1"}, "@TEAM", NOW)
    with pytest.raises(tx.TxError):
        tx.encode_report("SPOT", {}, "@TEAM", NOW)                       # empty
    with pytest.raises(tx.TxError):
        tx.encode_report("SPOT", {"S": "1"}, "TEAM", NOW)                # not a call or @group
    assert tx.check_destination(" k9dgy ") == "K9DGY"
    with pytest.raises(tx.TxError):
        tx.check_text("x" * (tx.MAX_TEXT + 1))
    with pytest.raises(tx.TxError):
        tx.check_text("café")
    assert tx.clean_value("  aé #b:c ") == "A B C"


def test_estimate():
    e = tx.estimate("@TEAM #CHECKIN S:GOOD L:EN82", "KE8SWO", 1)
    assert e["frames"] == 3 and e["seconds"] == 30 and e["speed"] == "Fast" and e["speed_known"]
    assert tx.estimate("HI", None, None)["speed"] == "Normal"


def test_pending_tokens_are_single_use_and_expire():
    store = tx.PendingStore()
    tok, exp = store.add("@TEAM #CHECKIN S:GOOD", NOW)
    assert store.take(tok, NOW).text == "@TEAM #CHECKIN S:GOOD"
    with pytest.raises(tx.TxError):
        store.take(tok, NOW)
    tok2, _ = store.add("X", NOW)
    with pytest.raises(tx.TxError, match="expired"):
        store.take(tok2, NOW + timedelta(minutes=3))


# ---- API with a fake JS8Call ------------------------------------------------------

@pytest.fixture
def fake_js8(backend_module, monkeypatch):
    """Our side of the API socket, plus a 'JS8Call' that receives commands."""
    ours = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ours.bind(("127.0.0.1", 0))
    js8 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    js8.bind(("127.0.0.1", 0))
    js8.settimeout(2)
    monkeypatch.setattr(core, "_js8_api_sock", ours)
    monkeypatch.setattr(core, "_js8_api_peer", {"addr": js8.getsockname(), "at": time.time()})
    yield js8
    ours.close()
    js8.close()


@pytest.fixture
def client(backend_module, temp_db, monkeypatch):
    monkeypatch.setattr(core, "enqueue_lookup", lambda call: None)
    monkeypatch.setattr(core, "tx_pending", tx.PendingStore())
    with core.STATUS_LOCK:
        core.STATUS["my_call"] = "KE8SWO"
        core.STATUS["my_grid"] = "EN82lk"
        core.STATUS["current_band"] = "40m"
    return TestClient(backend_module.app)


REPORT = {"to": "@TEAM", "report_type": "CHECKIN", "values": {"S": "GOOD", "L": "EN82LK"}}


def test_encode_preview_sends_nothing(client, fake_js8):
    r = client.post("/api/tx/encode", json=REPORT).json()
    assert r["on_air"] == "KE8SWO: @TEAM #CHECKIN S:GOOD L:EN82LK" and r["parses_back"] and r["band"] == "40m"
    with pytest.raises(socket.timeout):
        fake_js8.settimeout(0.3)
        fake_js8.recvfrom(65535)


def test_prepare_then_send_exact_text(client, fake_js8, db_rows):
    p = client.post("/api/tx/prepare", json=REPORT).json()
    assert p["text"] == "@TEAM #CHECKIN S:GOOD L:EN82LK" and p["token"]
    r = client.post("/api/tx/send", json={"token": p["token"], "mode": "send"})
    assert r.status_code == 200
    msg = json.loads(fake_js8.recvfrom(65535)[0])
    assert msg["type"] == "TX.SEND_MESSAGE" and msg["value"] == "@TEAM #CHECKIN S:GOOD L:EN82LK"
    # the token is spent
    assert client.post("/api/tx/send", json={"token": p["token"]}).status_code == 409
    assert client.post("/api/tx/send", json={"token": "made-up"}).status_code == 409
    log = client.get("/api/tx/log").json()
    assert len(log) == 1 and log[0]["result"] == "sent" and log[0]["keyed_at"] is None


def _ptt_and_answer(fake_js8, box_text):
    """JS8Call keys up; the tracker asks for the box; 'JS8Call' answers with box_text."""
    ingest._handle_js8call_api_packet({"type": "RIG.PTT", "value": "on", "params": {"PTT": True}})
    probe = json.loads(fake_js8.recvfrom(65535)[0])
    assert probe["type"] == "TX.GET_TEXT"
    ingest._handle_js8call_api_packet({"type": "TX.TEXT", "value": box_text, "params": {"_ID": probe["params"]["_ID"]}})


def test_box_mode_and_ptt_marks_keyed_by_text(client, fake_js8, backend_module):
    p = client.post("/api/tx/prepare", json=REPORT).json()
    client.post("/api/tx/send", json={"token": p["token"], "mode": "box"})
    assert json.loads(fake_js8.recvfrom(65535)[0])["type"] == "TX.SET_TEXT"
    p = client.post("/api/tx/prepare", json=REPORT).json()
    client.post("/api/tx/send", json={"token": p["token"], "mode": "send"})
    fake_js8.recvfrom(65535)
    _ptt_and_answer(fake_js8, "KQ4BR HEARTBEAT SNR -08")          # JS8Call's own HB ack goes out first
    log = client.get("/api/tx/log").json()
    assert log[0]["keyed_at"] is None                                # not ours: still waiting
    _ptt_and_answer(fake_js8, p["text"])
    log = client.get("/api/tx/log").json()
    assert log[0]["mode"] == "send" and log[0]["keyed_at"] is not None
    assert log[1]["mode"] == "box" and log[1]["keyed_at"] is None


def test_ptt_without_box_answer_falls_back(client, fake_js8, backend_module, monkeypatch):
    monkeypatch.setattr(core, "PTT_PROBE_WAIT", 0.1)
    p = client.post("/api/tx/prepare", json=REPORT).json()
    client.post("/api/tx/send", json={"token": p["token"]})
    fake_js8.recvfrom(65535)
    ingest._handle_js8call_api_packet({"type": "RIG.PTT", "value": "on", "params": {"PTT": True}})
    time.sleep(0.4)                                                   # older JS8Call: no TX.TEXT
    assert client.get("/api/tx/log").json()[0]["keyed_at"] is not None


def test_send_without_js8call_fails_and_is_logged(client, backend_module, monkeypatch):
    monkeypatch.setattr(core, "_js8_api_peer", {"addr": None, "at": None})
    p = client.post("/api/tx/prepare", json=REPORT).json()
    assert p["link"]["state"] == "never"
    r = client.post("/api/tx/send", json={"token": p["token"]})
    assert r.status_code == 502 and "not been heard" in r.json()["detail"]
    assert client.get("/api/tx/log").json()[0]["result"].startswith("error:")


def test_stale_link_refuses(client, fake_js8, backend_module, monkeypatch):
    monkeypatch.setattr(core, "_js8_api_peer",
                        {"addr": fake_js8.getsockname(), "at": time.time() - 600})
    p = client.post("/api/tx/prepare", json=REPORT).json()
    assert client.post("/api/tx/send", json={"token": p["token"]}).status_code == 502


def test_prepare_rejects_bad_input(client):
    assert client.post("/api/tx/prepare", json={**REPORT, "to": "TEAM"}).status_code == 422
    assert client.post("/api/tx/prepare", json={**REPORT, "values": {}}).status_code == 422


def test_schedule_due_prepare_send_advances(client, fake_js8):
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    bad = client.post("/api/tx/schedule", json={**REPORT, "first_at": past, "repeat_minutes": 5})
    assert bad.status_code == 422                                   # too often
    sid = client.post("/api/tx/schedule", json={
        "to": "@TEAM", "report_type": "POSREP", "values": {"L": "EN82", "T": "NOW"},
        "first_at": past, "repeat_minutes": 60, "label": "hourly"}).json()["id"]
    sched = client.get("/api/tx/schedule").json()
    assert [s["id"] for s in sched["due"]] == [sid]

    p = client.post("/api/tx/prepare", json={"schedule_id": sid}).json()
    assert p["source"] == f"schedule:{sid}" and p["text"].startswith("@TEAM #POSREP L:EN82 T:")
    assert p["text"].endswith(tx.dtg(datetime.now(timezone.utc)))   # stamped when prepared
    assert client.get("/api/tx/schedule").json()["due"], "preparing alone must not advance it"
    client.post("/api/tx/send", json={"token": p["token"]})
    assert json.loads(fake_js8.recvfrom(65535)[0])["value"] == p["text"]
    s = client.get("/api/tx/schedule").json()
    assert s["due"] == [] and datetime.fromisoformat(s["items"][0]["next_due"]) > datetime.now(timezone.utc)
    assert client.get("/api/tx/log").json()[0]["source"] == f"schedule:{sid}"


def test_one_shot_schedule_skip_and_delete(client):
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    sid = client.post("/api/tx/schedule", json={**REPORT, "first_at": past}).json()["id"]
    assert client.post(f"/api/tx/schedule/{sid}/skip").status_code == 200
    assert client.get("/api/tx/schedule").json()["items"] == []     # once + skipped = done
    assert client.post("/api/tx/prepare", json={"schedule_id": sid}).status_code == 404
    sid2 = client.post("/api/tx/schedule", json={**REPORT, "first_at": past, "repeat_minutes": 30}).json()["id"]
    assert client.delete(f"/api/tx/schedule/{sid2}").status_code == 200
    assert client.delete(f"/api/tx/schedule/{sid2}").status_code == 404


def test_link_probe(client, fake_js8, backend_module):
    import threading

    def answer():
        data, addr = fake_js8.recvfrom(65535)
        assert json.loads(data)["type"] == "STATION.GET_CALLSIGN"
        time.sleep(0.1)
        ingest._handle_js8call_api_packet({"type": "STATION.CALLSIGN", "value": "KE8SWO", "params": {}})
    t = threading.Thread(target=answer)
    t.start()
    r = client.post("/api/tx/link-test").json()
    t.join()
    assert r["ok"] and r["callsign"] == "KE8SWO"


def test_link_probe_without_js8call(client, backend_module, monkeypatch):
    monkeypatch.setattr(core, "_js8_api_peer", {"addr": None, "at": None})
    assert client.post("/api/tx/link-test").json()["ok"] is False


# ---- AGN? resend requests -------------------------------------------------------

def _ev(backend_module, n, raw, src, minutes, missing="", offset=None, band="40m"):
    from models import ParsedEvent
    core.store_event(ParsedEvent(
        id=f"a{n}", timestamp=(datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(),
        raw_text=raw, event_type="directed_message", source_station=src, target_station=None, group_name=None,
        snr=None, hearing_layer="direct", confidence="high", grid_in_text=None, parser_note=None, band=band,
        missing_parts=missing, offset_hz=offset))


def test_agn_known_sender(client, fake_js8, backend_module):
    _ev(backend_module, 1, "WR4ITH: KE8SWO MSG THE BRIDGE ON RT 9 IS", "WR4ITH", 5, missing="end", offset=1500)
    p = client.post("/api/tx/prepare", json={"agn_event_id": "a1"}).json()
    assert p["text"] == "WR4ITH AGN?" and p["call"] == "WR4ITH" and not p["likely"] and p["warnings"] == []
    assert p["on_air"] == "KE8SWO: WR4ITH AGN?"
    client.post("/api/tx/send", json={"token": p["token"]})
    assert json.loads(fake_js8.recvfrom(65535)[0])["value"] == "WR4ITH AGN?"
    again = client.post("/api/tx/prepare", json={"agn_event_id": "a1"}).json()
    assert any("already asked" in w for w in again["warnings"])


def test_agn_likely_sender_from_offset_and_newer_traffic_warning(client, backend_module):
    _ev(backend_module, 1, "K9DGY: @HB HEARTBEAT EN61", "K9DGY", 8, offset=1205)
    _ev(backend_module, 2, "N7RBP: @HB HEARTBEAT DN31", "N7RBP", 6, offset=1800)      # other offset
    _ev(backend_module, 3, "ROAD CLOSED AT THE RIVER", None, 6, missing="start", offset=1198)
    _ev(backend_module, 4, "K9DGY: @HB HEARTBEAT EN61", "K9DGY", 2, offset=1204)       # later traffic
    p = client.post("/api/tx/prepare", json={"agn_event_id": "a3"}).json()
    assert p["text"] == "K9DGY AGN?" and p["likely"]
    assert any("same audio offset" in w for w in p["warnings"])
    assert any("sent 1 message since" in w for w in p["warnings"])


def test_agn_refusals(client, backend_module):
    _ev(backend_module, 1, "COMPLETE MESSAGE", "WR4ITH", 3, missing="")
    _ev(backend_module, 2, "LOST HEADER TEXT", None, 3, missing="start", offset=900)
    _ev(backend_module, 3, "KE8SWO: @TEAM MY OWN", "KE8SWO", 3, missing="end", offset=1000)
    for eid, why in (("a1", "complete"), ("a2", "sender unknown"), ("a3", "your own"), ("nope", "no longer")):
        r = client.post("/api/tx/prepare", json={"agn_event_id": eid})
        assert r.status_code == 422 and why in r.json()["detail"], eid


def test_format_snr():
    assert [tx.format_snr(n) for n in (5, -12, 0, 23)] == ["+05", "-12", "+00", "+23"]


def test_snr_ask_and_tell(client, fake_js8, backend_module):
    _ev(backend_module, 1, "WR4ITH: @HB HEARTBEAT EN82", "WR4ITH", 50)
    _ev(backend_module, 2, "WR4ITH: KE8SWO HELLO", "WR4ITH", 3)
    with core.db.connect() as con:          # latest decode decides the SNR
        con.execute("UPDATE events SET rx_snr = -7 WHERE id = 'a1'")
        con.execute("UPDATE events SET rx_snr = 4 WHERE id = 'a2'")
    p = client.post("/api/tx/prepare", json={"to": "wr4ith", "snr": "tell"}).json()
    assert p["text"] == "WR4ITH SNR +04" and p["warnings"] == [] and p["source"] == "snr-tell:WR4ITH"
    client.post("/api/tx/send", json={"token": p["token"]})
    assert json.loads(fake_js8.recvfrom(65535)[0])["value"] == "WR4ITH SNR +04"
    a = client.post("/api/tx/prepare", json={"to": "WR4ITH", "snr": "ask"}).json()
    assert a["text"] == "WR4ITH SNR?" and a["warnings"] == []
    recent = client.get("/api/tx/snr-recent").json()["items"]
    assert recent == [{"call": "WR4ITH", "snr": 4, "at": recent[0]["at"]}]


def test_snr_refusals_and_warnings(client):
    a = client.post("/api/tx/prepare", json={"to": "K9DGY", "snr": "ask"}).json()
    assert a["text"] == "K9DGY SNR?" and any("not decoded" in w for w in a["warnings"])
    for to, kind, why in (("K9DGY", "tell", "no decode"), ("@TEAM", "tell", "not a group"),
                          ("KE8SWO", "ask", "your own"), ("NOPE", "ask", "not a callsign")):
        r = client.post("/api/tx/prepare", json={"to": to, "snr": kind})
        assert r.status_code == 422 and why in r.json()["detail"], to


def test_snr_ask_a_group(client, fake_js8):
    p = client.post("/api/tx/prepare", json={"to": "@ghostnet", "snr": "ask"}).json()
    assert p["text"] == "@GHOSTNET SNR?" and p["source"] == "snr-ask:@GHOSTNET"
    assert any("expect several replies" in w for w in p["warnings"])
    client.post("/api/tx/send", json={"token": p["token"]})
    assert json.loads(fake_js8.recvfrom(65535)[0])["value"] == "@GHOSTNET SNR?"
