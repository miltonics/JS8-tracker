"""CommStat StatReps, alerts and RRSR acks (receive only). Messages are shaped like ones heard on the air."""

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import commstat
import db as db_module

pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

import core  # noqa: E402


def test_statrep_full():
    r = commstat.parse("AG4KN: @GHOSTNET  ,EM37RF,1,V33,211111111112,SW MO - QRT FOR SEVERE WX,{&%} ♢ ")
    assert r["kind"] == "statrep" and r["sender"] == "AG4KN" and r["to"] == "@GHOSTNET"
    assert (r["grid"], r["scope"], r["report_id"], r["status"]) == ("EM37RF", "1", "V33", "211111111112")
    assert r["remarks"] == "SW MO - QRT FOR SEVERE WX" and r["via"] == "radio" and not r["partial"]
    assert commstat.worst(r["status"]) == "yellow"
    its = commstat.items(r["status"])
    assert its[0] == {"item": "Overall", "code": "2", "status": "yellow"} and its[11]["item"] == "Weather"


def test_plus_means_all_green_and_markers():
    r = commstat.parse("W8UFO: @MAGNET  ,EM75XW,1,537,+,TN NTR,{&%} ♢")
    assert r["status"] == "1" * 12 and commstat.worst(r["status"]) == "green"
    assert commstat.parse("KM4FZP: @MR04  ,EL87PQ,1,K11,+,NO STORM EFFECTS.,{&%3} ♢")["via"] == "internet"
    f = commstat.parse("N0NOE: @HHHMO  ,EM48FI,1,W29,111121111111,FAN DIPOLE NEEDS REPAIR -  FORWARDED BY: N0NOE,{F%} ♢")
    assert f["via"] == "forwarded" and f["forwarded_by"] == "N0NOE" and f["remarks"] == "FAN DIPOLE NEEDS REPAIR"
    assert commstat.worst(f["status"]) == "yellow"


def test_text_after_marker_and_msg_form():
    r = commstat.parse("NB8M: @GHOSTNET  ,EN80UU,1,916,111111111111,EARLY GN CK IN,{&%}    HOWDY TO ALL ! ♢")
    assert r["report_id"] == "916" and r["remarks"] == "EARLY GN CK IN / HOWDY TO ALL !"
    m = commstat.parse("AL1Q: KD9UEG MSG * ,DN48AE,1,526,111111111111,NSTR,{&%} FROM AL1Q ♢")
    assert m["to"] == "KD9UEG" and m["grid"] == "DN48AE" and m["report_id"] == "526"


def test_lost_frames_keep_what_arrived():
    tail = commstat.parse("N0DDK: @MAGNET  ,EM83CV,1,B05,+,…… ♢")             # tail and marker lost
    assert tail["partial"] and tail["status"] == "1" * 12 and tail["remarks"] == ""
    head = commstat.parse("KG4AQH: @MAGNET  ……,Q28,+,SC,{&%} ♢")              # grid lost
    assert head["partial"] and head["grid"] is None and head["report_id"] == "Q28" and head["remarks"] == "SC"
    garbled = commstat.parse("N0DDK: @MAGNET  ,EM83CV,1……1111111111,GA - COLD,{&%} ♢")
    assert garbled["partial"] and garbled["status"] is None and garbled["grid"] == "EM83CV"
    assert commstat.worst(garbled["status"]) is None
    cut = commstat.parse("W3DOF: @MAGNET  ,FM28FH,1,T53,+,%} ♢")
    assert cut["report_id"] == "T53" and cut["partial"]
    rem = commstat.parse("KM4MGC: @GHOSTNET  ,EM76ED,1,B45,+,TN HOT DAY,{&…… ♢")
    assert "{" not in rem["remarks"]


def test_alerts_and_acks():
    a = commstat.parse("N9ELM: @UCNARC  ,Y52,1,TEST ALERT,THIS IS A TEST GROUP ALERT.,{%%} ♢ ")
    assert a == {"kind": "alert", "sender": "N9ELM", "to": "@UCNARC", "report_id": "Y52", "colour": "yellow",
                 "title": "TEST ALERT", "message": "THIS IS A TEST GROUP ALERT.", "partial": False}
    k = commstat.parse("W8UFO: @MAGNET  RRSR W3BFO/P,M40 ♢ ")
    assert k == {"kind": "ack", "sender": "W8UFO", "to": "@MAGNET", "target": "W3BFO/P", "report_id": "M40"}
    assert commstat.parse("W0IFM: @MAGNET  @MR06 RRSR W5TTA,D18 ♢")["target"] == "W5TTA"
    assert commstat.parse("N1MAG: @MAGNET  RRSR K7ETC…… ♢") is None        # ID lost: nothing to link


def test_not_commstat():
    for t in ("W1AW: @HB HEARTBEAT EN82 ♢", "K1ABC: KE8SWO SNR -12 ♢", "K1ABC: @GHOSTNET HELLO, ALL, THERE ♢",
              "KF5NRU: @SITREP  F!104 100 ST[TX] #KISE ♢", "K1ABC: @GHOSTNET GOOD MORNING…… ♢", ""):
        assert commstat.parse(t) is None, t


def _line(ts, text, snr="-10", freq="7.107000"):
    return f"{ts}\t{freq}\t1500\t{snr}\t{text}\n"


def test_sync_listing_acks_and_dedupe(tmp_path):
    p = tmp_path / "DIRECTED.TXT"
    sr = "K9DGY: @GHOSTNET  ,EN61,1,Q58,+,IL ALL GOOD,{&%} ♢ "
    p.write_text(_line("2026-12-10 01:05:00", sr) + _line("2026-12-10 01:06:00", "W1AW: @HB HEARTBEAT ♢"))
    con = sqlite3.connect(":memory:")
    commstat.init_schema(con.cursor())
    assert commstat.sync(con, p) == 1 and commstat.sync(con, p) == 0
    with open(p, "a") as f:
        f.write(_line("2026-12-10 01:05:30", sr))                          # same transmission: not a resend
        f.write(_line("2026-12-10 03:00:00", sr))                          # resent later
        f.write(_line("2026-12-10 01:08:00", "AG4KN: @GHOSTNET  RRSR K9DGY/M,Q58 ♢ "))
        f.write(_line("2026-12-10 01:09:00", "AG4KN: @GHOSTNET  RRSR K9DGY/M,Q58 ♢ "))   # same ack twice
        f.write(_line("2026-12-10 01:10:00", "N9ELM: @GHOSTNET  ,Y52,3,STORM,TORNADO WARNING,{%%} ♢"))
        f.write(_line("2026-12-10 02:00:00", "AB1CD: @MAGNET  ,FN42,1,A11,113111111111,NO WATER,{&%} ♢", freq="14.078000"))
        f.write("2026-12-10 04:00:00\t7.107000\t1\t-03\tK1ABC: @GHOSTNET  ,EN6")     # half written
    assert commstat.sync(con, p) == 3
    now = datetime(2026, 12, 10, 5, tzinfo=timezone.utc)
    d = commstat.listing(con.cursor(), days=7, now=now)
    assert [r["sender"] for r in d["reports"]] == ["K9DGY", "AB1CD"]
    k9 = d["reports"][0]
    assert k9["heard"] == 2 and k9["band"] == "40m" and k9["snr"] == -10 and k9["worst"] == "green"
    assert [a["call"] for a in k9["acks"]] == ["AG4KN"]
    ab = d["reports"][1]
    assert ab["worst"] == "red" and ab["band"] == "20m" and ab["items"][2]["status"] == "red"
    assert d["alerts"][0]["colour"] == "red" and d["alerts"][0]["title"] == "STORM"
    assert d["latest"] == {"green": 1, "unknown": 0, "yellow": 0, "red": 1}
    assert {g["group"] for g in d["groups"]} == {"@GHOSTNET", "@MAGNET"}
    assert [r["sender"] for r in commstat.listing(con.cursor(), days=7, group="@magnet", now=now)["reports"]] == ["AB1CD"]


@pytest.fixture
def client(backend_module, temp_db, monkeypatch):
    monkeypatch.setattr(core, "enqueue_lookup", lambda call: None)
    return TestClient(backend_module.app)


def test_api_and_map(client, tmp_path):
    now = datetime.now(timezone.utc)
    ts = (now - timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S")
    p = tmp_path / "DIRECTED.TXT"
    p.write_text(_line(ts, "AB1CD: @MAGNET  ,FN42,1,A11,113111111111,NO WATER,{&%} ♢")
                 + _line(ts, "KG4AQH: @MAGNET  ……,Q28,+,SC,{&%} ♢"))       # no grid: not on the map
    con = sqlite3.connect(db_module.DB_PATH)
    try:
        assert commstat.sync(con, p) == 2
    finally:
        con.close()
    d = client.get("/api/statreps?days=1").json()
    assert len(d["reports"]) == 2 and d["reports"][0]["items"]
    items = [i for i in client.get("/api/map/reports").json()["items"] if i["report_type"] == "STATREP"]
    assert len(items) == 1 and items[0]["from_call"] == "AB1CD" and items[0]["loc_text"] == "FN42"
    assert items[0]["fields"]["STATUS"] == "RED" and "Water red" in items[0]["fields"]["NOT GREEN"]
    assert items[0]["lat"] and items[0]["band"] == "40m"
    assert not [i for i in client.get("/api/map/reports?band=20m").json()["items"] if i["report_type"] == "STATREP"]
