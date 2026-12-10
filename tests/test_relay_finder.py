"""Relay finder: who could pass traffic between us and a station we can't reach."""

from datetime import datetime, timedelta, timezone

import pytest

from models import ParsedEvent
from relay_finder import Hear, HearingGraph, find_relays

ME = "KE8SWO"


def h(hearer, heard, band="40m", t="2026-12-10T13:00", snr=None):
    return Hear(hearer, heard, band, t, snr)


def test_relay_with_all_four_directions_confirmed():
    g = HearingGraph([
        h(ME, "K9DGY", snr=-8), h("K9DGY", ME, snr=-12),          # us <-> relay
        h("K9DGY", "AK4AG", snr=-15), h("AK4AG", "K9DGY", snr=-10),  # relay <-> target
    ])
    r = find_relays(g, ME, "AK4AG")
    assert r["direct"] == []
    top = r["relays"][0]
    assert top["relay"] == "K9DGY" and top["address"] == "K9DGY>AK4AG" and top["band"] == "40m"
    assert top["confirmed"] == 4
    assert top["send"]["relay_hears_me"]["snr"] == -12
    assert top["send"]["target_hears_relay"]["snr"] == -10
    assert top["send"]["worst_snr"] == -12
    assert top["receive"]["worst_snr"] == -15


def test_assumed_direction_and_ranking():
    g = HearingGraph([
        # WR4ITH: we only decode it; it reports the target -> 2 confirmed
        h(ME, "WR4ITH", snr=-5), h("WR4ITH", "AK4AG", snr=-3),
        # K9DGY: three directions confirmed, weaker
        h(ME, "K9DGY", snr=-18), h("K9DGY", ME, snr=-19), h("K9DGY", "AK4AG", snr=-17),
    ])
    relays = find_relays(g, ME, "AK4AG")["relays"]
    assert [x["relay"] for x in relays] == ["K9DGY", "WR4ITH"]
    w = relays[1]
    assert w["confirmed"] == 2
    assert w["send"]["relay_hears_me"] == {"status": "assumed", "snr": None, "last_at": "2026-12-10T13:00"}


def test_legs_must_share_a_band():
    g = HearingGraph([h(ME, "K9DGY", band="40m"), h("K9DGY", "AK4AG", band="80m")])
    assert find_relays(g, ME, "AK4AG")["relays"] == []


def test_direct_path_reported_and_target_not_its_own_relay():
    g = HearingGraph([h(ME, "AK4AG", snr=-20), h("AK4AG", ME, snr=-21), h("AK4AG", "K9DGY")])
    r = find_relays(g, ME, "AK4AG")
    assert r["direct"][0]["band"] == "40m"
    assert r["direct"][0]["i_hear"]["snr"] == -20 and r["direct"][0]["hears_me"]["snr"] == -21
    assert r["relays"] == []


def test_latest_edge_keeps_last_known_snr():
    g = HearingGraph([h(ME, "K9DGY", t="2026-12-10T13:00", snr=-9), h(ME, "K9DGY", t="2026-12-10T14:00")])
    e = g.get(ME, "K9DGY", "40m")
    assert e.last_at == "2026-12-10T14:00" and e.snr == -9


def test_unknown_band_duplicate_dropped():
    g = HearingGraph([
        h(ME, "K9DGY"), h("K9DGY", "AK4AG"),
        h(ME, "K9DGY", band="?"), h("K9DGY", "AK4AG", band="?"),
        h(ME, "WR4ITH", band="?"), h("WR4ITH", "AK4AG", band="?"),   # only known without band
    ])
    relays = find_relays(g, ME, "AK4AG")["relays"]
    assert sorted((x["relay"], x["band"]) for x in relays) == [("K9DGY", "40m"), ("WR4ITH", "?")]


def test_band_filter():
    g = HearingGraph([h(ME, "K9DGY"), h("K9DGY", "AK4AG"),
                      h(ME, "N4WDE", band="80m"), h("N4WDE", "AK4AG", band="80m")])
    assert [x["relay"] for x in find_relays(g, ME, "AK4AG", band="80m")["relays"]] == ["N4WDE"]


# ---- through the database and API ----

pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

NOW = datetime.now(timezone.utc)


def ev(n, raw, src, dst, etype, snr=None, minutes=5, note=None):
    return ParsedEvent(id=f"r{n}", timestamp=(NOW - timedelta(minutes=minutes)).isoformat(), raw_text=raw,
                       event_type=etype, source_station=src, target_station=dst, group_name=None, snr=snr,
                       hearing_layer="reported", confidence="high", grid_in_text=None, parser_note=note,
                       band="40m", rx_snr=-11)


@pytest.fixture
def client(backend_module, temp_db, monkeypatch):
    monkeypatch.setattr(backend_module, "enqueue_lookup", lambda call: None)
    monkeypatch.setattr(backend_module, "MYCALL", ME)
    with backend_module.STATUS_LOCK:
        backend_module.STATUS["my_call"] = ME
    return TestClient(backend_module.app)


def test_api_relays_from_traffic(client, backend_module):
    store = backend_module.store_event
    store(ev(1, "K9DGY: AK4AG HEARTBEAT SNR -15", "K9DGY", "AK4AG", "heartbeat_report", snr=-15))
    store(ev(2, "K9DGY: KE8SWO SNR -09", "K9DGY", ME, "snr_report", snr=-9))
    store(ev(3, "AK4AG: K9DGY ACK", "AK4AG", "K9DGY", "directed_ack", minutes=600))   # outside window
    store(ev(4, "K9DGY: AK4AG SNR?", "K9DGY", "AK4AG", "snr_report"))                # a query, not hearing
    r = client.get("/api/relays/ak4ag?minutes=360").json()
    assert r["target"] == "AK4AG" and r["direct"] == []
    top = r["relays"][0]
    assert top["address"] == "K9DGY>AK4AG"
    assert top["send"]["relay_hears_me"]["snr"] == -9
    assert top["receive"]["i_hear_relay"]["snr"] == -11          # our decode SNR
    assert top["receive"]["relay_hears_target"]["snr"] == -15
    assert top["send"]["target_hears_relay"]["status"] == "assumed"
    assert client.get("/api/relays/40M").status_code == 422


def test_hearing_list_counts_as_heard(client, backend_module):
    backend_module.store_event(ev(1, "WR4ITH: K9DGY HEARING AK4AG", "WR4ITH", "K9DGY", "directed_hearing",
                                  note="also heard: AK4AG"))
    relays = client.get("/api/relays/AK4AG").json()["relays"]
    assert relays and relays[0]["relay"] == "WR4ITH"


def test_team_card_suggests_relays(client, backend_module):
    store = backend_module.store_event
    store(ev(1, "K9DGY: AK4AG HEARTBEAT SNR -15", "K9DGY", "AK4AG", "heartbeat_report", snr=-15))
    client.post("/api/team", json={"callsign": "AK4AG"})
    client.post("/api/team", json={"callsign": "K9DGY"})
    team = {m["callsign"]: m for m in client.get("/api/team").json()}
    assert [r["address"] for r in team["AK4AG"]["relays"]] == ["K9DGY>AK4AG"]
