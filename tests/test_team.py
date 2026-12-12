"""Team roster: chosen stations with last heard, reports and per-band reachability."""

from datetime import datetime, timedelta, timezone

import pytest

from models import ParsedEvent

pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402
import core
import ingest

NOW = datetime.now(timezone.utc)


def ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


def ev(n, raw, src, dst=None, minutes=0, band="40m", snr=None, rx_snr=None, etype="snr_report"):
    return ParsedEvent(id=f"e{n}", timestamp=ago(minutes), raw_text=raw, event_type=etype,
                       source_station=src, target_station=dst, group_name=None, snr=snr,
                       hearing_layer="reported", confidence="high", grid_in_text=None, parser_note=None,
                       band=band, rx_snr=rx_snr)


@pytest.fixture
def client(backend_module, temp_db, monkeypatch):
    monkeypatch.setattr(core, "enqueue_lookup", lambda call: None)
    monkeypatch.setattr(core, "MYCALL", "KE8SWO")
    with core.STATUS_LOCK:
        core.STATUS["my_call"] = "KE8SWO"
    return TestClient(backend_module.app)


def test_add_list_remove(client):
    assert client.get("/api/team").json() == []
    r = client.post("/api/team", json={"callsign": "k9dgy>", "name": "Dave, relay"})
    assert r.status_code == 200 and r.json()["callsign"] == "K9DGY"
    assert client.post("/api/team", json={"callsign": "40M"}).status_code == 422
    team = client.get("/api/team").json()
    assert [m["callsign"] for m in team] == ["K9DGY"]
    assert team[0]["name"] == "Dave, relay"
    assert team[0]["reach"] == "none" and team[0]["bands"] == []
    # adding again updates the name instead of failing
    client.post("/api/team", json={"callsign": "K9DGY", "name": "Dave"})
    assert client.get("/api/team").json()[0]["name"] == "Dave"
    assert client.delete("/api/team/k9dgy").status_code == 200
    assert client.delete("/api/team/K9DGY").status_code == 404
    assert client.get("/api/team").json() == []


def test_reachability_per_band(client, backend_module):
    store = core.store_event
    # 40m: I decode K9DGY at -12, and K9DGY reports me at -08 -> two-way, fresh
    store(ev(1, "K9DGY: WR4ITH HEARTBEAT SNR -03", "K9DGY", "WR4ITH", minutes=5, snr=-3, rx_snr=-12,
             etype="heartbeat_report"))
    store(ev(2, "K9DGY: KE8SWO SNR -08", "K9DGY", "KE8SWO", minutes=20, snr=-8, rx_snr=-11))
    # 80m, 3 hours ago: their report about me. Decoding it means I heard them
    # too, so this is two-way, just without a decode SNR (older row).
    store(ev(3, "K9DGY: KE8SWO SNR -19", "K9DGY", "KE8SWO", minutes=180, band="80m", snr=-19))
    # outside the window: ignored
    store(ev(4, "K9DGY: KE8SWO SNR +05", "K9DGY", "KE8SWO", minutes=600, band="20m", snr=5))
    client.post("/api/team", json={"callsign": "K9DGY"})

    m = client.get("/api/team?minutes=360").json()[0]
    assert m["reach"] == "now"
    assert m["best_band"] == "40m"
    bands = {b["band"]: b for b in m["bands"]}
    assert set(bands) == {"40m", "80m"}
    assert bands["40m"]["path"] == "two-way"
    assert bands["40m"]["i_hear"]["snr"] == -12          # latest decode SNR
    assert bands["40m"]["hears_me"]["snr"] == -8
    assert bands["40m"]["minutes_ago"] == 5
    assert bands["40m"]["speed"]["speed"] == "Turbo"      # weaker way -12: Turbo with 8 dB to spare
    assert bands["80m"]["speed"]["speed"] == "Fast"       # only -19 known
    assert bands["80m"]["path"] == "two-way"
    assert bands["80m"]["i_hear"]["snr"] is None
    assert bands["80m"]["hears_me"]["snr"] == -19
    assert bands["80m"]["minutes_ago"] == 180
    assert m["last_text"] == "K9DGY: WR4ITH HEARTBEAT SNR -03"

    # wider window brings 20m back
    bands = {b["band"] for b in client.get("/api/team?minutes=720").json()[0]["bands"]}
    assert bands == {"40m", "80m", "20m"}


def test_recent_but_not_now(client, backend_module):
    core.store_event(ev(1, "WR4ITH: K9DGY SNR -10", "WR4ITH", "K9DGY", minutes=120, snr=-10))
    client.post("/api/team", json={"callsign": "WR4ITH"})
    m = client.get("/api/team").json()[0]
    assert m["reach"] == "recent"
    assert m["bands"][0]["path"] == "i-hear"
    assert m["bands"][0]["i_hear"]["snr"] is None        # older row, no decode SNR


def test_latest_checkin_and_sitrep(client, backend_module):
    store = core.store_event
    store(ev(1, "KD9KUA: @GHOSTNET CHECK-IN QRV EN61", "KD9KUA", minutes=30, etype="broadcast_group"))
    store(ev(2, "KD9KUA: @GHOSTNET SITREP STATUS: GREEN POWER: GRID", "KD9KUA", minutes=10,
             etype="broadcast_group"))
    client.post("/api/team", json={"callsign": "KD9KUA"})
    m = client.get("/api/team").json()[0]
    assert m["checkin"] and m["checkin"]["report_type"] == "CHECK-IN"
    assert m["sitrep"] and m["sitrep"]["report_type"] == "SITREP"


def test_unknown_band_hidden_when_real_bands_exist(client, backend_module):
    core.store_event(ev(1, "WR4ITH: K9DGY SNR -10", "WR4ITH", "K9DGY", minutes=2, snr=-10))
    core.store_event(ev(2, "WR4ITH: AD8IM SNR -11", "WR4ITH", "AD8IM", minutes=50, band=None))
    core.store_event(ev(3, "KD9KUA: AD8IM SNR -11", "KD9KUA", "AD8IM", minutes=50, band=None))
    client.post("/api/team", json={"callsign": "WR4ITH"})
    client.post("/api/team", json={"callsign": "KD9KUA"})
    team = {m["callsign"]: [b["band"] for b in m["bands"]] for m in client.get("/api/team").json()}
    assert team == {"WR4ITH": ["40m"], "KD9KUA": ["?"]}


def test_sorted_reachable_first(client, backend_module):
    core.store_event(ev(1, "WR4ITH: K9DGY SNR -10", "WR4ITH", "K9DGY", minutes=2, snr=-10))
    for call in ("AD8IM", "WR4ITH"):
        client.post("/api/team", json={"callsign": call})
    assert [m["callsign"] for m in client.get("/api/team").json()] == ["WR4ITH", "AD8IM"]


def test_assembler_records_decode_snr(backend_module, temp_db, db_rows, monkeypatch):
    monkeypatch.setattr(ingest, "_frame_assembler", ingest.FrameAssembler())
    monkeypatch.setattr(core, "enqueue_lookup", lambda call: None)
    for i, (bits, text, snr) in enumerate([(1, "K9DGY: ", -10), (2, "WR4ITH SNR -03 ", -14)]):
        ingest._handle_js8call_api_packet({"type": "RX.ACTIVITY", "value": text, "params": {
            "BITS": bits, "DIAL": 7107000, "OFFSET": 900, "SNR": snr, "SPEED": 0,
            "UTC": int((NOW.timestamp() + i * 15) * 1000)}})
    assert db_rows("SELECT rx_snr FROM events") == [{"rx_snr": -12}]
