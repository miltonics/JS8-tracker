"""Overheard store-and-forward: who holds what for whom, and how far it got.

Message texts are real exchanges from JS8Call's ALL.TXT (7.107 MHz).
"""

import sqlite3

import pytest

import holding
from parsing import classify_line


def act(text):
    e = classify_line(text)
    return holding.parse_sf(text, e.source_station, e.target_station, e.group_name)


@pytest.mark.parametrize("text,kind,holder,recipient,originator,msg_id", [
    ("K9DGY: @GHOSTNET MSG TO: KF5HCR GLAD TO HELP WITH RELAYS", "store", "@GHOSTNET", "KF5HCR", "K9DGY", None),
    ("KE8SWO: K9DGY MSG TO:WR4ITH TEST", "store", "K9DGY", "WR4ITH", "KE8SWO", None),
    ("W1NEM: W8UFO YES MSG ID 42", "announce", "W1NEM", "W8UFO", None, "42"),
    ("KM4IXO: WR4ITH HEARTBEAT SNR -12 MSG ID 96", "announce", "KM4IXO", "WR4ITH", None, "96"),
    ("WR4ITH: KM4IXO QUERY MSG 96 63X", "request", "KM4IXO", "WR4ITH", None, "96"),
    ("KM4IXO: WR4ITH MSG OK HERE, STORMS STILL 2HR FROM YOU FROM KD9KUA XW8", "deliver", "KM4IXO", "WR4ITH",
     "KD9KUA", None),
    ("KG5RKW: W5TTA NO MSG", "none", "KG5RKW", "W5TTA", None, None),
    ("AE5MI: WB5BNV QUERY MSGS", "query", "WB5BNV", "AE5MI", None, None),
    ("AD8IM: @GHOSTNET QUERY MSGS", "query", "@GHOSTNET", "AD8IM", None, None),
    ("WR4ITH: KM4IXO ACK", "ack", "KM4IXO", "WR4ITH", None, None),
])
def test_parse(text, kind, holder, recipient, originator, msg_id):
    a = act(text)
    assert (a.kind, a.holder, a.recipient, a.originator, a.msg_id) == (kind, holder, recipient, originator, msg_id)


def test_delivery_body_drops_from_and_checksum():
    a = act("KM4IXO: WR4ITH MSG OK HERE, STORMS STILL 2HR FROM YOU FROM KD9KUA XW8")
    assert a.body == "OK HERE, STORMS STILL 2HR FROM YOU"


@pytest.mark.parametrize("text", [
    "KJ7BUP: @APRSIS MSG TO: KE8SWO HELLO",        # APRS internet gateway, not storage
    "K9DGY: WR4ITH HEARTBEAT SNR -03",
    "WR4ITH: K9DGY MSG HELLO THERE",                 # plain directed message, no FROM/checksum
    "@GHOSTNET QUERY MSGS",                          # sender lost
])
def test_not_store_and_forward(text):
    e = classify_line(text)
    assert e is None or holding.parse_sf(text, e.source_station, e.target_station, e.group_name) is None


@pytest.fixture
def cur():
    con = sqlite3.connect(":memory:")
    c = con.cursor()
    holding.init_schema(c)
    yield c
    con.close()


def run(cur, *steps):
    for i, text in enumerate(steps):
        e = classify_line(text)
        holding.record_event(cur, text, e.source_station, e.target_station, e.group_name,
                             f"2026-12-05T01:{10 + i:02d}:00+00:00", "40m")


def rows(cur):
    cur.execute("SELECT holder, recipient, originator, msg_id, status, acked, body FROM held_messages "
                "ORDER BY first_at")
    return cur.fetchall()


def test_full_lifecycle(cur):
    run(cur,
        "KD9KUA: KM4IXO MSG TO:WR4ITH OK HERE, STORMS",
        "KM4IXO: WR4ITH HEARTBEAT SNR -12 MSG ID 96",
        "WR4ITH: KM4IXO QUERY MSG 96 63X",
        "KM4IXO: WR4ITH MSG OK HERE, STORMS FROM KD9KUA XW8",
        "WR4ITH: KM4IXO ACK")
    assert rows(cur) == [("KM4IXO", "WR4ITH", "KD9KUA", "96", "delivered", 1, "OK HERE, STORMS")]


def test_delivery_heard_without_the_rest(cur):
    # the real KB1IQS -> WR4ITH exchange: only the request and delivery were heard
    run(cur,
        "WR4ITH: KB1IQS QUERY MSG 276 A/8",
        "KB1IQS: WR4ITH MSG SUPPLEMENTAL VERICODE FOR AIB-260831-1700Z FROM K9DGY P68",
        "WR4ITH: KB1IQS ACK")
    assert rows(cur) == [("KB1IQS", "WR4ITH", "K9DGY", "276", "delivered", 1,
                          "SUPPLEMENTAL VERICODE FOR AIB-260831-1700Z")]


def test_group_held_message_claimed_by_announcing_member(cur):
    run(cur,
        "K9DGY: @GHOSTNET MSG TO: KF5HCR GLAD TO HELP",
        "WR4ITH: KF5HCR YES MSG ID 7")
    assert rows(cur) == [("WR4ITH", "KF5HCR", "K9DGY", "7", "announced", 0, "GLAD TO HELP")]


def test_no_msgs_clears_open_messages(cur):
    run(cur,
        "KE8SWO: K9DGY MSG TO:WR4ITH TEST",
        "K9DGY: WR4ITH NO MSGS")
    assert rows(cur)[0][4] == "cleared"


def test_announcements_repeat_without_duplicates(cur):
    run(cur, *["WR4ITH: KD9KUA HEARTBEAT SNR +03 MSG ID 725"] * 4)
    assert rows(cur) == [("WR4ITH", "KD9KUA", None, "725", "announced", 0, None)]


def test_two_messages_same_pair_kept_apart(cur):
    run(cur,
        "KM4IXO: WR4ITH YES MSG ID 96",
        "KM4IXO: WR4ITH YES MSG ID 97",
        "WR4ITH: KM4IXO QUERY MSG 97 ABC")
    assert sorted((r[3], r[4]) for r in rows(cur)) == [("96", "announced"), ("97", "requested")]


def test_queries_counted(cur):
    run(cur, "AD8IM: @GHOSTNET QUERY MSGS", "AD8IM: @GHOSTNET QUERY MSGS", "AE5MI: WB5BNV QUERY MSGS")
    cur.execute("SELECT requester, holder, count FROM sf_queries ORDER BY requester")
    assert cur.fetchall() == [("AD8IM", "@GHOSTNET", 2), ("AE5MI", "WB5BNV", 1)]


def test_backfill_from_alltxt(tmp_path, cur):
    log = tmp_path / "ALL.TXT"
    log.write_text("\n".join([
        "2026-12-05 01:10:00  7.107 MHz  JS8",
        "2026-12-05 01:11:30 -1  0.2 1798 A  AAAAAAAAAAAA         1    WR4ITH: KB1IQS QUERY ",
        "2026-12-05 01:11:50 -1  0.2 1797 B  BBBBBBBBBBBB         6    MSG 276 A/8",
        "2026-12-05 01:12:00  2  0.1 2343 A  CCCCCCCCCCCC         1    KB1IQS: WR4ITH MSG ",
        "2026-12-05 01:12:15  2  0.1 2343 A  DDDDDDDDDDDD         0    SUPPLEMENTAL VERICODE",
        "2026-12-05 01:13:45  2  0.1 2342 A  EEEEEEEEEEEE         2     FROM K9DGY P68",
        "2026-12-05 01:14:00 -1  0.2 1798 A  FFFFFFFFFFFF         3    WR4ITH: KB1IQS ACK ",
    ]) + "\n")
    holding.rebuild_from_log(cur, log, days=100000)
    assert rows(cur) == [("KB1IQS", "WR4ITH", "K9DGY", "276", "delivered", 1, "SUPPLEMENTAL VERICODE")]


# ---- API ----

httpx = pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402
from models import ParsedEvent, utc_now  # noqa: E402


def test_api_holding(backend_module, temp_db, monkeypatch):
    monkeypatch.setattr(backend_module, "enqueue_lookup", lambda call: None)
    monkeypatch.setattr(backend_module, "MYCALL", "KE8SWO")
    with backend_module.STATUS_LOCK:
        backend_module.STATUS["my_call"] = "KE8SWO"
    for i, text in enumerate(["WR4ITH: KD9KUA HEARTBEAT SNR +03 MSG ID 725",
                              "K9DGY: N4WDE YES MSG ID 3",
                              "N4WDE: K9DGY QUERY MSG 3 ABC",
                              "K9DGY: N4WDE MSG HELLO FROM KE8SWO XYZ",
                              "W9MPA: KE8SWO YES MSG ID 11"]):
        e = classify_line(text)
        e.id, e.timestamp = f"h{i}", utc_now()
        backend_module.store_event(e)
    client = TestClient(backend_module.app)
    client.post("/api/team", json={"callsign": "KD9KUA"})

    d = client.get("/api/holding").json()
    assert d["counts"]["announced"] == 2 and d["counts"]["delivered"] == 1
    assert [(m["holder"], m["recipient"]) for m in d["messages"]] == [("W9MPA", "KE8SWO"), ("WR4ITH", "KD9KUA")]
    assert d["messages"][0]["for_me"] and d["messages"][1]["for_team"]

    d = client.get("/api/holding?status=all&call=N4WDE").json()
    assert [(m["status"], m["by_me"]) for m in d["messages"]] == [("delivered", True)]
