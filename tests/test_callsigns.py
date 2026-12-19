"""Telling callsigns from junk, and cleaning junk stations out of the DB."""

import sqlite3
import sys
from pathlib import Path

import pytest

from models import ParsedEvent, utc_now
from parsing import canonical_call, classify_line

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import clean_stations  # noqa: E402
import core


@pytest.mark.parametrize("token,expected", [
    ("KE8SWO", "KE8SWO"), ("K9DGY", "K9DGY"), ("VA3FOJ", "VA3FOJ"), ("2E0ABC", "2E0ABC"),
    ("9A1A", "9A1A"), ("W1AW", "W1AW"),
    ("K9DGY>", "K9DGY"), (">WR4ITH", "WR4ITH"), ("WR4ITH?", "WR4ITH"), ("KE8SWO:", "KE8SWO"),
    ("KE8SWO/P", "KE8SWO"), ("VE3/KE8SWO", "KE8SWO"),
    # junk seen in the stations table
    ("40M", None), ("11", None), ("0100Z", None), ("EM26HEARTBEAT", None), ("EN82", None),
    ("EN82PI", None), ("JS8", None), ("JS8CALL", None), ("JS8CALL.", None), ("H5N1", None),
    ("K9DGYMSG", None), ("9KUA9KUA", None), ("1-OCT-20DTG", None), ("N0XG,RRSR", None),
    ("@GHOSTNET", None), ("", None), (None, None),
])
def test_canonical_call(token, expected):
    assert canonical_call(token) == expected


def test_relay_target_loses_marker():
    e = classify_line("K9DGY: KD9KUA> KE8SWO MSG HELLO")
    assert e.source_station == "K9DGY" and e.target_station == "KD9KUA"


def test_band_and_time_words_are_not_stations():
    e = classify_line("KF5HCR: ON 40M AT 0100Z 100W")
    assert e.source_station == "KF5HCR"
    assert e.target_station is None


def test_hearing_extras_are_clean():
    e = classify_line("WR4ITH: K9DGY HEARING KD9KUA> VA3FOJ? 40M")
    assert e.parser_note == "also heard: KD9KUA VA3FOJ"


def test_db_never_creates_junk_station(backend_module, temp_db, db_rows, monkeypatch):
    monkeypatch.setattr(core, "enqueue_lookup", lambda call: None)
    ev = ParsedEvent(id="x1", timestamp=utc_now(), raw_text="?", event_type="snr_report",
                     source_station="K9DGY", target_station="40M", group_name=None, snr=-3,
                     hearing_layer="reported", confidence="high", grid_in_text=None, parser_note=None)
    core.store_event(ev)
    assert [r["callsign"] for r in db_rows("SELECT callsign FROM stations")] == ["K9DGY"]


def test_clean_stations_merges_and_removes(backend_module, temp_db, db_rows):
    con = sqlite3.connect(temp_db)
    now = utc_now()
    for call, n in [("K9DGY", 5), ("K9DGY>", 3), ("WR4ITH?", 2), ("40M", 7)]:
        con.execute("INSERT INTO stations (callsign, best_grid_source, last_heard_at, event_count, "
                    "hearing_layer, confidence, is_local, grid_status) "
                    "VALUES (?, 'unknown', ?, ?, 'direct', 'low', 0, 'pending')", (call, now, n))
    con.execute("INSERT INTO events (id, timestamp, raw_text, event_type, source_station, target_station, "
                "hearing_layer, confidence) VALUES ('e1', ?, 't', 'snr_report', 'K9DGY>', '40M', 'reported', 'high')",
                (now,))
    for src, dst in [("K9DGY>", "40M"), ("K9DGY>", "WR4ITH?"), ("K9DGY", "WR4ITH")]:
        con.execute("INSERT INTO connections (source, target, connection_type, first_seen_at, last_seen_at) "
                    "VALUES (?, ?, 'heard', ?, ?)", (src, dst, now, now))
    con.commit()

    merges, removes = clean_stations.plan(con)
    assert merges == {"K9DGY>": "K9DGY", "WR4ITH?": "WR4ITH"}
    assert removes == ["40M"]
    clean_stations.apply(con, merges, removes)
    con.close()

    stations = {r["callsign"]: r["event_count"] for r in db_rows("SELECT callsign, event_count FROM stations")}
    assert stations == {"K9DGY": 8, "WR4ITH": 2}
    ev = db_rows("SELECT source_station, target_station FROM events")[0]
    assert ev == {"source_station": "K9DGY", "target_station": None}
    conns = db_rows("SELECT source, target FROM connections")
    assert conns == [{"source": "K9DGY", "target": "WR4ITH"}]


# ---- own-callsign rules: /P and /M are their own stations (TODO item 34) -------

from parsing import is_me, same_station, sender_call  # noqa: E402


def test_sender_call_keeps_suffix():
    assert sender_call("KE8SWO/P: @HB HEARTBEAT EN82") == "KE8SWO/P"
    assert sender_call("ve3/ke8swo: hi") == "VE3/KE8SWO"
    assert sender_call("KE8SWO: QSL") == "KE8SWO"
    assert sender_call("@GHOSTNET CK IN") is None
    assert sender_call("") is None and sender_call(None) is None


def test_same_station_and_is_me():
    assert same_station("ke8swo", "KE8SWO") and not same_station("KE8SWO/P", "KE8SWO")
    assert not same_station(None, "KE8SWO") and not same_station("KE8SWO", "")
    # home station: answers only to its own call
    assert is_me("KE8SWO", "KE8SWO") and not is_me("KE8SWO/P", "KE8SWO")
    # portable station: still answers to the base call
    assert is_me("KE8SWO/P", "KE8SWO/P") and is_me("KE8SWO", "KE8SWO/P")
    assert not is_me("KE8SWO/M", "KE8SWO/P") and not is_me(None, "KE8SWO")
