"""Mail: JS8Call's inbox read-only (For me / Holding / Posted), offers from
overheard holders, QUERY MSG(S) and posting, against a fake JS8Call."""

import json
import os
import socket
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import pytest

import inbox
import tx

pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402
import core


def make_inbox(path):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE inbox_v1 (id INTEGER PRIMARY KEY AUTOINCREMENT, blob TEXT)")
    con.execute("CREATE TABLE inbox_group_recip_v1 (id INTEGER PRIMARY KEY AUTOINCREMENT, msg_id INTEGER, callsign VARCHAR(255))")

    def add(type_, frm, to, text, utc, cmd=" MSG "):
        blob = {"params": {"CMD": cmd, "FROM": frm, "TO": to, "TEXT": text, "UTC": utc, "PATH": frm,
                           "SNR": -5, "GRID": " EM58", "DIAL": 7107000}, "type": type_, "value": ""}
        return con.execute("INSERT INTO inbox_v1 (blob) VALUES (?)", (json.dumps(blob),)).lastrowid
    add("READ", "WR4ITH", "KE8SWO", "OLD NOTE FOR YOU", "2026-12-01 10:00:00")
    add("UNREAD", "K9DGY", "KE8SWO", "NEW NOTE FOR YOU", "2026-12-10 12:00:00")
    add("UNREAD", "KB8JEP", "@GHOSTNET", "NET TONIGHT", "2026-12-10 11:00:00")
    add("STORE", "K9DGY", "KF5HCR", "GLAD TO HELP", "2026-12-10 13:15:56", " MSG TO:")
    add("DELIVERED", "N7RBP", "WR4ITH", "DONE ONE", "2026-12-09 09:00:00", " MSG TO:")
    gid = add("STORE", "KE8SWO", "@TEAM", "#SITREP S:GREEN", "2026-12-10 14:00:00", " MSG TO:")
    add("STORE", "KE8SWO", "K9DGY", "SEE YOU AT 18Z", "2026-12-10 14:05:00", " MSG TO:")
    con.execute("INSERT INTO inbox_group_recip_v1 (msg_id, callsign) VALUES (?, 'KG5RKW')", (gid,))
    con.commit()
    con.close()


def test_read_and_classify(tmp_path):
    p = tmp_path / "inbox.db3"
    make_inbox(p)
    before = p.read_bytes()
    v = inbox.classify(inbox.read_inbox(p), "KE8SWO")
    assert p.read_bytes() == before                                   # read-only: file untouched
    assert [m["text"] for m in v["for_me"] if m["scope"] == "me"] == ["NEW NOTE FOR YOU", "OLD NOTE FOR YOU"]
    assert [m["to"] for m in v["for_me"] if m["scope"] == "group"] == ["@GHOSTNET"]
    assert [(m["to"], m["delivered"]) for m in v["holding"]] == [("KF5HCR", False), ("WR4ITH", True)]
    posted = {m["to"]: m for m in v["posted"]}
    assert posted["@TEAM"]["picked_up_by"] == ["KG5RKW"] and posted["@TEAM"]["delivered"]
    assert not posted["K9DGY"]["delivered"]
    assert posted["K9DGY"]["utc"] == "2026-12-10T14:05:00+00:00"


def test_find_inbox_prefers_most_recent(tmp_path, monkeypatch):
    a, b = tmp_path / "JS8Call", tmp_path / "JS8Call - QMX"
    a.mkdir(); b.mkdir()
    (a / "inbox.db3").write_bytes(b"")
    (b / "inbox.db3").write_bytes(b"")
    os.utime(a / "inbox.db3", (1, 1))
    monkeypatch.setattr(inbox, "DATA_ROOT", tmp_path)
    monkeypatch.delenv("JS8T_INBOX_PATH", raising=False)
    assert inbox.find_inbox() == b / "inbox.db3"
    monkeypatch.setenv("JS8T_INBOX_PATH", str(a / "inbox.db3"))
    assert inbox.find_inbox() == a / "inbox.db3"


# ---- API ------------------------------------------------------------------------

@pytest.fixture
def fake_js8(backend_module, monkeypatch):
    ours = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ours.bind(("127.0.0.1", 0))
    js8 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    js8.bind(("127.0.0.1", 0))
    js8.settimeout(1)
    monkeypatch.setattr(core, "_js8_api_sock", ours)
    monkeypatch.setattr(core, "_js8_api_peer", {"addr": js8.getsockname(), "at": time.time()})
    yield js8
    ours.close()
    js8.close()


@pytest.fixture
def client(backend_module, temp_db, monkeypatch, tmp_path):
    p = tmp_path / "inbox.db3"
    make_inbox(p)
    monkeypatch.setenv("JS8T_INBOX_PATH", str(p))
    monkeypatch.setattr(core, "enqueue_lookup", lambda call: None)
    monkeypatch.setattr(core, "tx_pending", tx.PendingStore())
    with core.STATUS_LOCK:
        core.STATUS["my_call"] = "KE8SWO"
    return TestClient(backend_module.app)


def test_mail_views(client, backend_module, temp_db):
    con = sqlite3.connect(temp_db)
    now = datetime.now(timezone.utc).isoformat()
    con.execute("""INSERT INTO held_messages (id, holder, recipient, originator, msg_id, status, first_at, last_at)
                   VALUES ('h1', 'WR4ITH', 'KE8SWO', 'N7RBP', '725', 'announced', ?, ?)""", (now, now))
    con.commit()
    con.close()
    d = client.get("/api/mail").json()
    assert d["error"] is None and [m["text"] for m in d["items"]] == ["NEW NOTE FOR YOU", "OLD NOTE FOR YOU"]
    assert d["counts"] == {"for_me": 2, "for_me_unread": 1, "group": 1, "holding": 2, "holding_waiting": 1,
                           "posted": 2, "offers": 1}
    assert d["offers"][0]["holder"] == "WR4ITH" and d["groups"] == ["@GHOSTNET"]
    assert [m["to"] for m in client.get("/api/mail?scope=group").json()["items"]] == ["@GHOSTNET"]
    assert client.get("/api/mail?scope=group&group=@OTHER").json()["items"] == []
    assert len(client.get("/api/mail?view=holding").json()["items"]) == 2
    assert {m["to"] for m in client.get("/api/mail?view=posted").json()["items"]} == {"@TEAM", "K9DGY"}


def test_mail_without_inbox(client, monkeypatch, tmp_path):
    monkeypatch.setenv("JS8T_INBOX_PATH", str(tmp_path / "missing.db3"))
    d = client.get("/api/mail").json()
    assert d["items"] == [] and "not found" in d["error"]


def test_query_through_tx_confirm(client, fake_js8):
    p = client.post("/api/mail/prepare-query", json={"holder": "wr4ith", "msg_id": "725"}).json()
    assert p["text"] == "WR4ITH QUERY MSG 725" and p["kind"] == "tx"
    client.post("/api/tx/send", json={"token": p["token"]})
    assert json.loads(fake_js8.recvfrom(65535)[0])["value"] == "WR4ITH QUERY MSG 725"
    assert client.post("/api/mail/prepare-query", json={"holder": "@GHOSTNET"}).json()["text"] == "@GHOSTNET QUERY MSGS"
    assert client.post("/api/mail/prepare-query", json={"holder": "WR4ITH", "msg_id": "x1"}).status_code == 422


def test_post_for_pickup(client, fake_js8):
    p = client.post("/api/mail/prepare-post", json={"to": "k9dgy", "text": "meet at 18z"}).json()
    assert p["kind"] == "post" and p["to"] == "K9DGY" and p["text"] == "MEET AT 18Z"
    # a post token can't transmit, and a transmit token can't post
    assert client.post("/api/nets/apply", json={"token": p["token"]}).status_code == 409
    assert client.post("/api/tx/send", json={"token": p["token"]}).status_code == 409
    p = client.post("/api/mail/prepare-post", json={"to": "K9DGY", "text": "MEET AT 18Z"}).json()
    t = client.post("/api/tx/prepare", json={"to": "@TEAM", "report_type": "CHECKIN", "values": {"S": "GOOD"}}).json()
    assert client.post("/api/mail/apply-post", json={"token": t["token"]}).status_code == 409
    assert client.post("/api/mail/apply-post", json={"token": p["token"]}).status_code == 200
    msg = json.loads(fake_js8.recvfrom(65535)[0])
    assert msg["type"] == "INBOX.STORE_MESSAGE" and msg["params"]["CALLSIGN"] == "K9DGY" and msg["params"]["TEXT"] == "MEET AT 18Z"
    log = client.get("/api/tx/log").json()[0]
    assert log["mode"] == "post" and log["result"] == "sent"
    assert client.post("/api/mail/prepare-post", json={"to": "NOPE", "text": "X"}).status_code == 422


def test_classify_portable_rules():
    def msgs():
        return [{"type": "UNREAD", "to": "KE8SWO", "from": "W1AW", "utc": "1", "id": 1, "picked_up_by": []},
                {"type": "UNREAD", "to": "KE8SWO/P", "from": "W1AW", "utc": "2", "id": 2, "picked_up_by": []},
                {"type": "STORE", "to": "N0X", "from": "KE8SWO/P", "utc": "3", "id": 3, "picked_up_by": []}]
    home = inbox.classify(msgs(), "KE8SWO")
    assert {m["id"]: m["scope"] for m in home["for_me"]} == {1: "me", 2: "other"}   # /P mail isn't home's
    assert [m["id"] for m in home["holding"]] == [3]                                 # nor its posts
    port = inbox.classify(msgs(), "KE8SWO/P")
    assert {m["id"]: m["scope"] for m in port["for_me"]} == {1: "me", 2: "me"}       # /P answers to the base
    assert [m["id"] for m in port["posted"]] == [3]
