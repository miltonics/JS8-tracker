"""CoT output: point building, XML, precision, the send/resend bridge, and the API."""

import socket
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import pytest

import cot
from models import ParsedEvent

pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

NOW = datetime(2026, 12, 10, 18, 0, tzinfo=timezone.utc)


def row(**kw):
    r = {"id": "1234abcd-0000", "timestamp": (NOW - timedelta(minutes=10)).isoformat(),
         "report_type": "CHECK-IN", "from_call": "WR4ITH", "fields": {"STATUS": "NEED", "LOC": "EM73", "NOTE": "NO POWER"},
         "lat": 33.5, "lon": -85.0, "loc_text": "EM73", "loc_source": "report", "band": "40m",
         "raw_text": "WR4ITH: @TEAM #CHECKIN S:NEED L:EM73 N:NO POWER"}
    r.update(kw)
    return r


def test_ce_for():
    assert round(cot.ce_for("EN82")) == 99167
    assert round(cot.ce_for("18S UJ 2348 0648")) == 7
    assert cot.ce_for("42.3456,-83.0123") == 10.0
    assert cot.ce_for("behind the barn") == cot.UNKNOWN_CE
    assert cot.precision_text(99167) == "±99 km" and cot.precision_text(7.07) == "±7 m"


def test_report_point_and_xml():
    p = cot.report_point(row(), stale_hours=6)
    assert p.uid == "JS8-Tracker.WR4ITH.CHECK-IN.1234abcd"
    assert p.callsign == "CHECK-IN WR4ITH (NEED) (JS8)" and p.argb == cot.YELLOW
    assert p.stale == NOW - timedelta(minutes=10) + timedelta(hours=6)
    assert "Unverified" in p.remarks and "Note: NO POWER" in p.remarks and "(±108 km)" in p.remarks

    ev = ET.fromstring(cot.to_xml(p, NOW))
    assert ev.get("type") == "b-m-p-s-m" and ev.get("uid") == p.uid
    assert ev.get("time") == "2026-12-10T18:00:00.000Z" and ev.get("stale") == "2026-12-10T23:50:00.000Z"
    pt = ev.find("point")
    assert (pt.get("lat"), pt.get("lon")) == ("33.5", "-85.0")
    assert float(pt.get("ce")) == pytest.approx(cot.ce_for("EM73"))
    assert ev.find("detail/contact").get("callsign") == p.callsign
    assert ev.find("detail/usericon").get("iconsetpath") == f"COT_MAPPING_SPOTMAP/b-m-p-s-m/{cot.YELLOW}"
    assert ev.find("detail/remarks").text == p.remarks


def test_xml_escapes_hostile_text():
    p = cot.report_point(row(raw_text='<x a="1">&</x>', from_call=None), 6)
    ev = ET.fromstring(cot.to_xml(p, NOW))          # still well-formed
    assert ev.find("detail/remarks").text.endswith('Raw: <x a="1">&</x>')
    assert ev.get("uid").startswith("JS8-Tracker.UNKNOWN.")


def test_colors_and_sender_placed_jam():
    assert cot.color_for("SITREP", {"STATUS": "RED"}) == cot.RED
    assert cot.color_for("SALUTE", {}) == cot.MAGENTA
    p = cot.report_point(row(report_type="JAM", fields={"FREQ": "7078"}, loc_source="sender"), 6)
    assert p.argb == cot.YELLOW and "placed at the sender's grid EM73" in p.remarks


def test_station_point():
    p = cot.station_point("K9DGY", "EN61", NOW.isoformat(), -7, "40m", 1)
    assert p.argb == cot.WHITE and p.callsign == "K9DGY (JS8)" and "at -7 dB" in p.remarks
    assert cot.station_point("K9DGY", "junk", NOW.isoformat(), None, None, 1) is None


def test_validate_config():
    assert cot.validate_config({})["enabled"] is False
    for bad in ({"target": "everywhere"}, {"port": 0}, {"stale_hours": 100}, {"target": "custom", "host": ""},
                {"target": "custom", "host": "a b"}):
        with pytest.raises(ValueError):
            cot.validate_config(bad)


def test_bridge_sends_new_changed_and_resends(tmp_path):
    sent = []
    b = cot.CotBridge(tmp_path / "cot.json", send=lambda data, addr: sent.append((data, addr)))
    p = cot.report_point(row(), 6)
    assert b.tick([p], NOW) == 0                     # off by default: nothing leaves
    b.set_config({"enabled": True})
    assert (tmp_path / "cot.json").exists()
    assert b.tick([p], NOW) == 1 and sent[0][1] == ("239.2.3.1", 6969)
    assert b.tick([p], NOW + timedelta(seconds=30)) == 0
    changed = cot.report_point(row(fields={"STATUS": "GOOD", "LOC": "EM73"}), 6)
    assert b.tick([changed], NOW + timedelta(seconds=60)) == 1
    assert b.tick([changed], NOW + timedelta(seconds=60 + cot.RESEND_SECONDS)) == 1
    assert b.tick([changed], NOW + timedelta(hours=7)) == 0      # stale
    assert b.status()["points_live"] == 0 and b.sent_total == 3

    # config survives a restart
    b2 = cot.CotBridge(tmp_path / "cot.json")
    assert b2.config["enabled"] is True


def test_bridge_records_send_errors(tmp_path):
    def boom(data, addr):
        raise OSError("Network is unreachable")
    b = cot.CotBridge(tmp_path / "cot.json", send=boom)
    b.set_config({"enabled": True})
    assert b.tick([cot.report_point(row(), 6)], NOW) == 0
    assert "unreachable" in b.status()["last_error"]


def test_real_udp_to_localhost(tmp_path):
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    rx.settimeout(2)
    port = rx.getsockname()[1]
    b = cot.CotBridge(tmp_path / "cot.json")
    b.set_config({"enabled": True, "target": "custom", "host": "127.0.0.1", "port": port})
    now = datetime.now(timezone.utc)      # real clock here, so the report must be recent by it too
    fresh = row(timestamp=(now - timedelta(minutes=10)).isoformat())
    assert b.tick([cot.report_point(fresh, 6)], now) == 1
    data, _ = rx.recvfrom(65535)
    rx.close()
    assert ET.fromstring(data).get("uid") == "JS8-Tracker.WR4ITH.CHECK-IN.1234abcd"


# ---- API ----------------------------------------------------------------------

@pytest.fixture
def client(backend_module, temp_db, monkeypatch, tmp_path):
    sent = []
    bridge = cot.CotBridge(tmp_path / "cot.json", send=lambda d, a: sent.append((d, a)))
    monkeypatch.setattr(backend_module, "cot_bridge", bridge)     # never touch the real cot_config.json
    monkeypatch.setattr(backend_module, "enqueue_lookup", lambda call: None)
    with backend_module.STATUS_LOCK:
        backend_module.STATUS["my_grid"] = "EN82lk"
    c = TestClient(backend_module.app)
    c.sent = sent
    return c


def test_api_config_points_and_test(client, backend_module):
    assert client.get("/api/cot").json()["enabled"] is False
    assert client.post("/api/cot", json={"target": "custom", "host": ""}).status_code == 422
    st = client.post("/api/cot", json={"enabled": True, "stations": True}).json()
    assert st["enabled"] and st["address"] == "239.2.3.1:6969"

    ts = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    backend_module.store_event(ParsedEvent(
        id="e1", timestamp=ts, raw_text="WR4ITH: @TEAM #SPOT S:2 A:DIGGING L:EN82LK", event_type="broadcast_group",
        source_station="WR4ITH", target_station=None, group_name="@TEAM", snr=-10, hearing_layer="direct",
        confidence="high", grid_in_text=None, parser_note=None, band="40m"))
    import sqlite3
    import db as db_module
    con = sqlite3.connect(db_module.DB_PATH)
    con.execute("UPDATE stations SET best_grid = 'EM73', last_heard_at = ? WHERE callsign = 'WR4ITH'", (ts,))
    con.commit()
    con.close()
    now = datetime.now(timezone.utc)
    points = backend_module._cot_points(now)
    names = sorted(p.callsign for p in points)
    assert names == ["SPOT WR4ITH (JS8)", "WR4ITH (JS8)"]
    assert backend_module.cot_bridge.tick(points, now) == 2 and len(client.sent) == 2

    r = client.post("/api/cot/test").json()
    assert r["ok"] and ET.fromstring(client.sent[-1][0]).get("uid") == "JS8-Tracker.test"


def test_api_test_needs_grid(client, backend_module):
    with backend_module.STATUS_LOCK:
        backend_module.STATUS["my_grid"] = ""
    assert client.post("/api/cot/test").status_code == 409
