"""Propagation panel: NOAA parsing, offline fallbacks (#SWX relay, manual,
27-day outlook), sun times, band guide, heard-here, and the API."""

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import spaceweather as sw
from models import ParsedEvent

pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

NOW = datetime(2026, 12, 10, 18, 0, tzinfo=timezone.utc)

FLUX = json.dumps([
    {"time_tag": "2026-12-09T17:00:00", "frequency": 2800, "flux": 118.0},
    {"time_tag": "2026-12-09T22:00:00", "frequency": 2800, "flux": 119.0},
    {"time_tag": "2026-12-09T20:00:00", "frequency": 2800, "flux": 1.2e2},
])
KP_NOW = json.dumps([
    {"time_tag": "2026-12-10T17:52:00", "kp_index": 2, "estimated_kp": 1.67},
    {"time_tag": "2026-12-10T17:53:00", "kp_index": 1, "estimated_kp": 0.67},
])
KP_3H_OBJ = json.dumps([
    {"time_tag": "2026-12-10T12:00:00", "Kp": 2.33, "a_running": 9},
    {"time_tag": "2026-12-10T15:00:00", "Kp": 1.33, "a_running": 5},
])
KP_3H_ROWS = json.dumps([
    ["time_tag", "Kp", "a_running", "station_count"],
    ["2026-12-10 15:00:00.000", "1.33", "5", "8"],
])
OUTLOOK = """:Product: 27-day Space Weather Outlook Table 27DO.txt
:Issued: 2026 Dec 07 0344 UTC
#   UTC      Radio Flux   Planetary   Largest
#  Date       10.7 cm      A Index    Kp Index
2026 Dec 07     135           8          3
2026 Dec 10     130           8          3
2026 Dec 11     125           5          2
"""
URLS = {sw.FLUX_URL: FLUX, sw.KP_NOW_URL: KP_NOW, sw.KP_3H_URL: KP_3H_OBJ, sw.OUTLOOK_URL: OUTLOOK}


@pytest.fixture
def cur():
    con = sqlite3.connect(":memory:")
    c = con.cursor()
    sw.init_schema(c)
    c.execute("CREATE TABLE tactical_reports (timestamp TEXT, from_call TEXT, report_type TEXT, fields_json TEXT)")
    yield c
    con.close()


def test_parsers():
    assert sw.parse_flux(FLUX) == (119.0, datetime(2026, 12, 9, 22, tzinfo=timezone.utc))
    assert sw.parse_kp_now(KP_NOW)[0] == 0.67
    assert sw.parse_kp_3h(KP_3H_OBJ)[:2] == (1.33, 5.0)
    assert sw.parse_kp_3h(KP_3H_ROWS)[:2] == (1.33, 5.0)
    issued, rows = sw.parse_outlook(OUTLOOK)
    assert issued.startswith("2026 Dec 07") and rows[1] == ("2026-12-10", 130.0, 8.0, 3.0)


def test_fetch_stores_and_survives_a_failed_feed(cur):
    def get(url):
        if url == sw.KP_3H_URL:
            raise OSError("timeout")
        return URLS[url]
    got = sw.fetch_noaa(cur, get)
    assert got["ok"] and got["sfi"] == 119.0 and "a_error" in got and got["outlook_days"] == 3
    c = sw.current(cur, NOW)
    assert (c["source"], c["sfi"], c["k"], c["a"]) == ("noaa", 119.0, 0.67, None)
    assert c["age_minutes"] == 7 and not c["stale"]


def test_offline_fetch_records_nothing(cur):
    def get(url):
        raise OSError("no route to host")
    assert sw.fetch_noaa(cur, get)["ok"] is False
    assert sw.current(cur, NOW)["source"] == "none"


def test_newer_swx_relay_wins_and_borrows_missing_numbers(cur):
    sw.record(cur, 119.0, 1.0, 4.0, "noaa", NOW - timedelta(hours=10))
    cur.execute("INSERT INTO tactical_reports VALUES (?, 'K9DGY', 'SWX', ?)",
                ((NOW - timedelta(hours=1)).isoformat(), json.dumps({"K": "4", "TIME": "101630Z"})))
    c = sw.current(cur, NOW)
    assert c["source"] == "relay:K9DGY" and c["k"] == 4.0
    assert c["sfi"] == 119.0 and c["a"] == 4.0          # filled from the NOAA row
    assert c["observed_at"].startswith("2026-12-10T16:30")


def test_swx_with_silly_numbers_is_ignored(cur):
    cur.execute("INSERT INTO tactical_reports VALUES (?, 'X1X', 'SWX', ?)",
                (NOW.isoformat(), json.dumps({"SFI": "9999", "K": "12"})))
    assert sw.current(cur, NOW)["source"] == "none"


def test_stale_numbers_fall_back_to_outlook(cur):
    sw.record(cur, 150.0, 2.0, None, "manual", NOW - timedelta(days=3))
    issued, rows = sw.parse_outlook(OUTLOOK)
    for d, f, a, k in rows:
        cur.execute("INSERT INTO space_weather_outlook VALUES (?, ?, ?, ?, ?)", (d, f, a, k, issued))
    c = sw.current(cur, NOW)
    assert (c["source"], c["sfi"], c["k"]) == ("outlook", 130.0, 3.0)
    assert [o["date"] for o in sw.outlook(cur, NOW)] == ["2026-12-10", "2026-12-11"]


def test_stale_without_outlook_is_shown_as_stale(cur):
    sw.record(cur, 150.0, 2.0, None, "manual", NOW - timedelta(days=3))
    c = sw.current(cur, NOW)
    assert c["source"] == "manual" and c["stale"]


def test_record_rejects_out_of_range(cur):
    with pytest.raises(ValueError):
        sw.record(cur, 20.0, None, None, "manual", NOW)
    with pytest.raises(ValueError):
        sw.record(cur, None, 10, None, "manual", NOW)


def test_dtg():
    assert sw.dtg_to_time("101630Z", NOW) == datetime(2026, 12, 10, 16, 30, tzinfo=timezone.utc)
    assert sw.dtg_to_time("111630Z", NOW) == datetime(2026, 11, 11, 16, 30, tzinfo=timezone.utc)  # future -> last month
    assert sw.dtg_to_time("312599Z", NOW) is None and sw.dtg_to_time("junk", NOW) is None


def test_sun():
    # Equinox noon at Greenwich: sun nearly overhead at the equator
    assert sw.sun_elevation(0, 0, datetime(2026, 3, 20, 12, 7, tzinfo=timezone.utc)) > 89
    # EN82 in December: solar noon near 17:25 UTC, about 9 hours of daylight
    t = sw.sun_times(42.44, -83.04, datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc))
    rise = datetime.fromisoformat(t["next_sunrise"])
    sset = datetime.fromisoformat(t["next_sunset"])
    noon = rise + (sset - rise) / 2
    assert not t["is_day"]
    assert abs((noon - datetime(2026, 12, 10, 17, 25, tzinfo=timezone.utc)).total_seconds()) < 180
    assert timedelta(hours=8, minutes=55) < sset - rise < timedelta(hours=9, minutes=15)


def test_band_guide():
    quiet = {b["band"]: b for b in sw.band_guide(160, 1)}
    assert quiet["10m"]["day"] == "good" and quiet["10m"]["night"] == "poor"
    assert quiet["160m"]["day"] == "poor" and quiet["160m"]["night"] == "good"
    storm = {b["band"]: b for b in sw.band_guide(160, 6)}
    assert storm["10m"]["day"] == "poor" and storm["40m"]["day"] == "fair"
    assert sw.band_guide(None, 2) == []


# ---- heard-here and API ----------------------------------------------------

def ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


def ev(n, src, band, minutes, rx_snr):
    return ParsedEvent(id=f"e{n}", timestamp=ago(minutes), raw_text=f"{src}: @HB HEARTBEAT", event_type="broadcast_group",
                       source_station=src, target_station=None, group_name="@HB", snr=None,
                       hearing_layer="direct", confidence="high", grid_in_text=None, parser_note=None,
                       band=band, rx_snr=rx_snr)


@pytest.fixture
def client(backend_module, temp_db, monkeypatch):
    monkeypatch.setattr(backend_module, "enqueue_lookup", lambda call: None)
    monkeypatch.setattr(backend_module, "MYCALL", "KE8SWO")
    with backend_module.STATUS_LOCK:
        backend_module.STATUS["my_call"] = "KE8SWO"
        backend_module.STATUS["my_grid"] = "EN82lk"
    return TestClient(backend_module.app)


def test_api_heard_and_manual(client, backend_module, temp_db):
    store = backend_module.store_event
    store(ev(1, "WR4ITH", "40m", 5, -12))
    store(ev(2, "K9DGY", "40m", 10, -3))
    store(ev(3, "AK4AG", "20m", 20, -18))
    store(ev(4, "N7RBP", "40m", 200, 5))           # outside the hour
    store(ev(5, "KE8SWO", "40m", 1, 10))           # myself
    con = sqlite3.connect(temp_db)
    con.execute("UPDATE stations SET best_grid = 'EM73' WHERE callsign = 'WR4ITH'")
    con.execute("UPDATE stations SET best_grid = 'EN61' WHERE callsign = 'K9DGY'")
    con.commit()
    con.close()

    d = client.get("/api/propagation").json()
    heard = {h["band"]: h for h in d["heard"]}
    assert list(heard) == ["40m", "20m"]
    assert heard["40m"]["stations"] == 2 and heard["40m"]["best_snr"] == -3
    assert heard["40m"]["farthest_call"] == "WR4ITH" and 800 < heard["40m"]["farthest_km"] < 1100
    assert heard["20m"]["farthest_km"] is None
    assert d["space_weather"]["source"] == "none" and d["band_guide"] == []
    assert d["sun"] is not None and d["my_grid"] == "EN82lk"

    assert client.post("/api/propagation/manual", json={}).status_code == 422
    assert client.post("/api/propagation/manual", json={"sfi": 20}).status_code == 422
    assert client.post("/api/propagation/manual", json={"sfi": 142, "k": 3}).status_code == 200
    d = client.get("/api/propagation").json()
    assert d["space_weather"]["source"] == "manual" and d["space_weather"]["sfi"] == 142
    assert len(d["band_guide"]) == 10


def test_api_refresh_offline(client, backend_module, monkeypatch):
    def offline(url):
        raise OSError("no network")
    monkeypatch.setattr(backend_module, "_http_get_text", offline)
    assert client.post("/api/propagation/refresh").json()["ok"] is False
    assert client.get("/api/propagation").json()["last_fetch"]["ok"] is False
