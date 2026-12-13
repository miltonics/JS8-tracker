"""Located reports: location parsing (grid / MGRS / lat-lon), JS8-Tactical
'#TAG K:value' reports, storage with a map position, and /api/map/reports."""

import math
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import db as db_module
import geo
from models import ParsedEvent
from tactical_parser import extract_tactical, parse_js8t_report

pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402
import core


# ---- geo --------------------------------------------------------------------

def test_grid_centres():
    assert geo.grid_to_latlon("EN82") == (42.5, -83.0)
    lat, lon = geo.grid_to_latlon("EN82lk")
    assert lat == pytest.approx(42 + 10 / 24 + 1 / 48) and lon == pytest.approx(-84 + 11 / 12 + 1 / 24)
    assert geo.grid_to_latlon("EN82lk55") is not None
    assert geo.grid_to_latlon("ZZ99") is None and geo.grid_to_latlon("EN8") is None
    assert geo.latlon_to_grid(42.44, -83.04) == "EN82LK"


def test_utm_reference_point():
    zone, e, n = geo.latlon_to_utm(0, 0)
    assert zone == 31 and e == pytest.approx(166021.443, abs=0.01) and n == pytest.approx(0, abs=0.01)


def test_mgrs_washington_monument():
    lat, lon = geo.mgrs_to_latlon("18S UJ 23487 06483")
    assert lat == pytest.approx(38.8895, abs=0.0005) and lon == pytest.approx(-77.0353, abs=0.0005)
    # same cell, digits run together; lower precision lands within the 100 m cell
    lat2, lon2 = geo.mgrs_to_latlon("18SUJ2306")
    assert abs(lat2 - lat) < 0.01 and abs(lon2 - lon) < 0.01


def _to_mgrs(lat, lon):
    zone, e, n = geo.latlon_to_utm(lat, lon)
    col = ("ABCDEFGH", "JKLMNPQR", "STUVWXYZ")[(zone - 1) % 3][int(e // 100_000) - 1]
    row_i = int(n // 100_000) % 20
    if zone % 2 == 0:
        row_i = (row_i + 5) % 20
    row = "ABCDEFGHJKLMNPQRSTUV"[row_i]
    band = "CDEFGHJKLMNPQRSTUVWX"[min(19, int((lat + 80) // 8))]
    return f"{zone}{band} {col}{row} {int(e % 100_000):05d} {int(n % 100_000):05d}"


@pytest.mark.parametrize("lat,lon", [
    (42.44, -83.04), (-33.86, 151.21), (51.5, -0.12), (-54.8, -68.3), (64.1, -21.9), (1.29, 103.85),
    (78.22, 15.65), (83.5, -40.0), (-77.85, 166.67), (-75.0, -179.9), (65.0, 179.9), (72.0005, 30.0),
])
def test_mgrs_round_trip(lat, lon):
    back = geo.mgrs_to_latlon(_to_mgrs(lat, lon))
    # a 1 m cell is more degrees of longitude near the poles
    lon_tol = 2e-5 / max(math.cos(math.radians(lat)), 0.05)
    assert back[0] == pytest.approx(lat, abs=2e-5) and back[1] == pytest.approx(lon, abs=lon_tol)


@pytest.mark.parametrize("text", ["3XSU", "3XSU5050", "1XAU00", "60XAU"])
def test_mgrs_square_not_in_its_zone_or_band(text):
    # letters that name no square there used to project off the Earth (lon -896)
    assert geo.mgrs_to_latlon(text) is None
    assert geo.parse_location(text) is None or geo.parse_location(text).kind != "mgrs"


def test_mgrs_coarse_cells_stay_in_range():
    for text in ("18SUJ", "33XVG", "58CEU", "1CAU", "60WVU"):
        ll = geo.mgrs_to_latlon(text)
        if ll is not None:
            assert -90 <= ll[0] <= 90 and -180 <= ll[1] <= 180


def test_parse_location_kinds():
    assert geo.parse_location("EM16").kind == "grid"
    assert geo.parse_location("18S UJ 2348 0648").kind == "mgrs"
    loc = geo.parse_location("38.5N 77.1W")
    assert loc.kind == "latlon" and (loc.lat, loc.lon) == (38.5, -77.1)
    assert geo.parse_location("42.3, -83.0").kind == "latlon"
    assert geo.parse_location("BEHIND THE BARN") is None and geo.parse_location("") is None


# ---- parser -----------------------------------------------------------------

def test_js8t_salute_fields():
    rtype, f = parse_js8t_report(
        "KE8SWO: @TEAM #SALUTE S:4 A:LINE AT FUEL STATION L:18S UJ 1234 5678 U:CIVILIANS T:181320Z E:CARS")
    assert rtype == "SALUTE"
    assert f == {"SIZE": "4", "ACTIVITY": "LINE AT FUEL STATION", "LOC": "18S UJ 1234 5678",
                 "UNIT": "CIVILIANS", "TIME": "181320Z", "EQUIP": "CARS"}


def test_js8t_wx_temp_key_and_unknown_tag():
    assert parse_js8t_report("#WX L:EN82 TEMP:41F W:NW 15") == ("WX", {"LOC": "EN82", "TEMP": "41F", "WIND": "NW 15"})
    assert parse_js8t_report("#HASHTAG S:1") is None
    assert parse_js8t_report("NO TAG HERE") is None


def test_extract_checkin_emergency_without_sender_prefix():
    # Without a "SRC:" prefix the old payload split would cut at "S:"
    tac = extract_tactical("#CHECKIN S:EMERG L:EN82LK N:FLOODED")
    assert tac.report_type == "CHECK-IN" and tac.priority == "emergency"
    assert tac.report_fields["LOC"] == "EN82LK" and tac.report_summary == "EMERG, FLOODED"


def test_free_text_checkin_grid_skips_rr73():
    assert extract_tactical("@GHOSTNET CHECKIN RR73 FROM EM16 NSTR",
                            group_name="@GHOSTNET").report_fields["GRID"] == "EM16"


# ---- storage and API --------------------------------------------------------

def ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


def ev(n, raw, src, minutes=0, band="40m", group="@TEAM", grid_in_text=None):
    return ParsedEvent(id=f"e{n}", timestamp=ago(minutes), raw_text=raw, event_type="broadcast_group",
                       source_station=src, target_station=None, group_name=group, snr=-10,
                       hearing_layer="direct", confidence="high", grid_in_text=grid_in_text,
                       parser_note=None, band=band)


@pytest.fixture
def client(backend_module, temp_db, monkeypatch):
    monkeypatch.setattr(core, "enqueue_lookup", lambda call: None)
    return TestClient(backend_module.app)


def test_reports_stored_with_location(client, backend_module, db_rows):
    store = core.store_event
    store(ev(1, "WR4ITH: @TEAM #SPOT S:2 A:DIGGING L:EN82LK T:101500Z", "WR4ITH", minutes=5))
    store(ev(2, "K9DGY: @TEAM #POSREP L:42.3,-83.0 S:MOVING", "K9DGY", minutes=4, band="20m"))
    store(ev(3, "N7RBP: @TEAM #SITREP S:GREEN N:ALL OK", "N7RBP", minutes=3))         # no location
    store(ev(4, "KB1IQS: @TEAM #SALUTE S:1 L:18S UJ 2348 0648", "KB1IQS", minutes=600))  # outside 6 h
    rows = {r["from_call"]: r for r in db_rows("SELECT * FROM tactical_reports")}
    assert rows["WR4ITH"]["grid"] == "EN82LK" and rows["WR4ITH"]["loc_source"] == "report"
    assert rows["K9DGY"]["lat"] == 42.3 and rows["K9DGY"]["grid"] == "EN82MH"
    assert rows["N7RBP"]["lat"] is None

    items = client.get("/api/map/reports").json()["items"]
    assert [i["from_call"] for i in items] == ["K9DGY", "WR4ITH"]
    assert items[1]["fields"]["ACTIVITY"] == "DIGGING"
    assert [i["from_call"] for i in client.get("/api/map/reports?band=20m").json()["items"]] == ["K9DGY"]
    assert len(client.get("/api/map/reports?minutes=720").json()["items"]) == 3
    # replay: a window ending 8 h ago holds only the SALUTE
    until = (datetime.now(timezone.utc) - timedelta(hours=8)).isoformat()
    r = client.get("/api/map/reports", params={"until": until, "minutes": 240}).json()["items"]
    assert [i["from_call"] for i in r] == ["KB1IQS"]
    assert client.get("/api/map/reports?until=yesterday").status_code == 400


def test_jam_without_location_uses_sender_grid(client, backend_module, db_rows):
    store = core.store_event
    store(ev(1, "WR4ITH: @TEAM HEARTBEAT EM73", "WR4ITH", grid_in_text="EM73"))
    con = sqlite3.connect(db_module.DB_PATH)
    con.execute("UPDATE stations SET best_grid = 'EM73' WHERE callsign = 'WR4ITH'")
    con.commit()
    con.close()
    store(ev(2, "WR4ITH: @TEAM #JAM F:7078 Y:CARRIER E:DENIED", "WR4ITH"))
    jam = db_rows("SELECT * FROM tactical_reports WHERE report_type = 'JAM'")[0]
    assert jam["loc_source"] == "sender" and jam["grid"] == "EM73"


def test_backfill_places_old_events(tmp_path, monkeypatch):
    """An older database: events stored before the report parser, and a report
    row without location columns. Opening it adds both."""
    db_file = tmp_path / "old.db"
    monkeypatch.setattr(db_module, "DB_PATH", str(db_file))
    monkeypatch.setattr(db_module, "ALLTXT_PATH", tmp_path / "no-ALL.TXT")
    import js8_tracker_backend as backend
    backend.init_db()
    con = sqlite3.connect(db_file)
    # simulate the old schema: drop the location columns
    con.execute("ALTER TABLE tactical_reports DROP COLUMN lat")
    con.execute("ALTER TABLE tactical_reports DROP COLUMN lon")
    con.execute("ALTER TABLE tactical_reports DROP COLUMN loc_source")
    con.execute("ALTER TABLE tactical_reports DROP COLUMN loc_text")
    con.execute("""INSERT INTO events (id, timestamp, raw_text, event_type, hearing_layer, confidence, group_name)
                   VALUES ('old1', ?, '@GHOSTNET  CHECKIN FROM EM16 NSTR', 'unknown', 'direct', 'low', '@GHOSTNET')""",
                (ago(60),))
    con.execute("""INSERT INTO tactical_reports (id, event_id, timestamp, report_type, fields_json, raw_text)
                   VALUES ('r1', 'old2', ?, 'POSREP', '{"LOC": "FN10LC"}', 'X: #POSREP L:FN10LC')""", (ago(30),))
    con.commit()
    con.close()
    backend.init_db()
    con = sqlite3.connect(db_file)
    rows = {r[0]: r[1:] for r in con.execute("SELECT event_id, report_type, grid, loc_source FROM tactical_reports")}
    con.close()
    assert rows["old1"] == ("CHECK-IN", "EM16", "report")
    assert rows["old2"] == ("POSREP", "FN10LC", "report")
