"""HF predictions: deck formats, output parsing, settings, and the endpoints."""
import shutil
from datetime import datetime, timezone

import pytest

import core
import voacap

P = {"year": 2026, "month": 12, "ssn": 68.9, "ssn_source": "test", "power_w": 5, "noise_name": "residential",
     "noise": 144, "mode": "normal", "snr": 14.0}

PATH_OUT = """\
   1.0 13.8  3.6  7.1 10.1 14.1 18.1 21.1 28.1  0.0  0.0  0.0  0.0 FREQ
        1F2  1F2  1F2  1F2  1F2  1F2  1F2  1F2   -    -    -    -  MODE
       0.50 0.90 0.97 0.98 0.81 0.48 0.12 0.00   -    -    -    -  REL
  24.0 14.9  3.6  7.1 10.1 14.1 18.1 21.1 28.1  0.0  0.0  0.0  0.0 FREQ
       0.50 0.88 0.96 0.98 0.96 0.27 0.00 0.00   -    -    -    -  REL
"""


def test_parse_path_columns_and_midnight():
    r = voacap.parse_path(PATH_OUT)
    assert r["rel"]["80m"][1] == 90 and r["rel"]["40m"][1] == 97 and r["rel"]["10m"][1] == 0
    assert r["rel"]["40m"][0] == 96            # VOACAP hour 24 is 00Z
    assert r["muf"][1] == 13.8 and r["rel"]["20m"][5] is None


def test_parse_area_fixed_width():
    head = "VOACAPL Version 16.1207W\nEN82 x\n  3  3  Latitude Longitude   MUF\n"
    line = lambda i, j, lat, lon, rel: f"{i:3d}{j:3d}{lat:10.4f}{lon:10.4f}" + " " * 72 + f"{rel:6.3f}" + " 0.000"
    rows = [line(i, j, -90 + 90 * (j - 1), -180 + 180 * (i - 1), (i + 3 * j) / 100) for j in (1, 2, 3) for i in (1, 2, 3)]
    rel = voacap.parse_area(head + "\n".join(rows) + "\n")
    assert len(rel) == 9 and rel[0] == 4 and rel[3 * 1 + 2] == 9   # row-major by latitude index


def test_decks_keep_voacap_columns():
    deck = voacap.path_deck((42.5, -83.0), (-33.9, 151.2), P).splitlines()
    assert deck[6] == "CIRCUIT   42.50N    83.00W    33.90S   151.20E  S     0"
    assert deck[11].startswith("FREQUENCY  3.58 7.0810.1314.0818.10") and len(deck[11]) == 10 + 5 * 11
    assert deck[9].endswith(" 0.0040")                       # 5 W less 20% feed line
    area = voacap.area_deck((42.5, -83.0), "EN82", P, 7.078, 0)
    assert "Transmit : 42.50N    83.00W   EN82" in area
    assert "Hours    :     24      0" in area                # 00Z is hour 24
    assert "Tx Ants  :[samples/sample.00    ]  0.000   0.0     0.0040" in area


def test_config_validation(tmp_path):
    path = tmp_path / "v.json"
    assert voacap.load_config(path) == voacap.DEFAULTS
    assert voacap.save_config({"power_w": 100, "noise": "rural", "mode": "auto"}, path)["power_w"] == 100
    assert voacap.load_config(path)["noise"] == "rural"
    for bad in ({"power_w": 0}, {"power_w": "x"}, {"noise": "city"}, {"mode": "ft8"}):
        with pytest.raises(ValueError):
            voacap.validate_config({**voacap.DEFAULTS, **bad})
    assert voacap.effective_mode({"mode": "auto"}, 2) == "turbo"
    assert voacap.effective_mode({"mode": "slow"}, 2) == "slow"


def test_ssn_file_then_fallback(tmp_path):
    f = tmp_path / "ssn.txt"
    f.write_text("2026 11  2026.874 :  72.0  23.1\n2026 12  2026.958 :  68.9  23.8\n")
    assert voacap.ssn_for(2026, 12, f) == (68.9, "SIDC forecast (et-voacap ssn.txt)")
    assert voacap.ssn_for(2027, 1, f, fallback=80)[0] == 80
    assert voacap.ssn_for(2027, 1, tmp_path / "none.txt") == (None, "none")


@pytest.mark.skipif(not voacap.availability()[0], reason="voacapl not installed")
def test_real_path_run(tmp_path, monkeypatch):
    monkeypatch.setattr(voacap, "PATH_TREE", tmp_path / "p")
    voacap._path_cache.clear()
    r = voacap.run_path((42.5, -83.0), (28.5, -81.0), P)       # EN82 to Florida
    assert max(r["rel"]["40m"]) > 50 and all(len(v) == 24 for v in r["rel"].values())


@pytest.fixture
def client(backend_module, temp_db, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(core, "enqueue_lookup", lambda call: None)
    monkeypatch.setattr(voacap, "CONFIG_PATH", tmp_path / "voacap_config.json")
    monkeypatch.setattr(voacap, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(voacap, "SSN_FILE", tmp_path / "ssn.txt")
    now = datetime.now(timezone.utc)
    (tmp_path / "ssn.txt").write_text(f"{now.year} {now.month:02d}  0 :  70.0  20.0\n")
    monkeypatch.setattr(voacap, "availability", lambda: (True, ""))
    monkeypatch.setattr(core, "MY_GRID_OVERRIDE", "EN82")
    return TestClient(backend_module.app)


def test_area_endpoint_queues_then_serves(client, monkeypatch):
    from routes import predict
    calls = []

    def fake_run(tx, label, p, band, hour):
        calls.append((band, hour))
        return [hour] * (voacap.GRID_N ** 2)
    monkeypatch.setattr(voacap, "run_area", fake_run)
    monkeypatch.setattr(predict, "_queue", voacap.AreaQueue())
    r = client.get("/api/voacap/area?band=40m&hour=5").json()
    assert r["ready"] is False and r["params"]["power_w"] == 5
    for _ in range(200):                                       # worker drains the queue
        if predict._queue.waiting() == 0:
            break
        __import__("time").sleep(0.02)
    assert calls[0] == ("40m", 5) and len(calls) == 24          # asked-for hour first, then the day
    d = client.get("/api/voacap/area?band=40m&hour=5").json()
    assert d["ready"] is True and d["rel"][0] == 5 and d["grid"]["n"] == voacap.GRID_N
    assert client.get("/api/voacap/area?band=60m&hour=5").status_code == 400


def test_config_and_path_endpoints(client, monkeypatch):
    assert client.post("/api/voacap/config", json={"power_w": 0}).status_code == 400
    assert client.post("/api/voacap/config", json={"power_w": 100}).json()["config"]["power_w"] == 100
    info = client.get("/api/voacap").json()
    assert info["available"] and info["config"]["power_w"] == 100 and info["params"]["ssn"] == 70.0
    assert client.get("/api/voacap/path/W4CAT").status_code == 404   # no grid known
    import db
    con = db.connect()
    con.execute("INSERT INTO stations (callsign, best_grid) VALUES ('W4CAT', 'EL98')")
    con.commit(); con.close()
    seen = {}
    monkeypatch.setattr(voacap, "run_path", lambda tx, rx, p: seen.update(p=p, rx=rx) or
                        {"rel": {b: [50] * 24 for b, _ in voacap.BANDS}, "muf": [10.0] * 24})
    d = client.get("/api/voacap/path/w4cat").json()
    assert d["grid"] == "EL98" and d["rel"]["40m"][0] == 50 and seen["p"]["power_w"] == 100


def _rel(**bands):
    base = {b: [0] * 24 for b, _ in voacap.BANDS}
    for b, spans in bands.items():
        for h0, h1, v in spans:
            for h in range(h0, h1):
                base[b][h % 24] = v
    return base


def test_summarize_now_next_and_peak():
    # 40m good 10-15Z, 20m good 14-18Z; at 11Z: 40m now until 15Z, next 20m 14-18Z
    s = voacap.summarize(_rel(**{"40m": [(10, 15, 85)], "20m": [(14, 18, 92)], "80m": [(11, 12, 20)]}), 11)
    assert s["now"] == {"band": "40m", "rel": 85, "good": True, "until": 15}
    assert s["next"] == {"band": "20m", "start": 14, "end": 18, "rel": 92}
    # nothing good: weak now, window wraps past midnight, peak reported
    s = voacap.summarize(_rel(**{"80m": [(22, 27, 70)], "40m": [(20, 21, 30)]}), 20)
    assert s["now"]["good"] is False and s["now"]["band"] == "40m"
    assert s["next"] == {"band": "80m", "start": 22, "end": 3, "rel": 70}
    assert s["peak"]["band"] == "80m"
    # good all day: no until, no next window on that band
    s = voacap.summarize(_rel(**{"40m": [(0, 24, 95)]}), 5)
    assert s["now"]["until"] is None and s["next"] is None
    # ties on start go to the stronger band
    s = voacap.summarize(_rel(**{"30m": [(8, 10, 60)], "20m": [(8, 12, 90)]}), 6)
    assert s["next"]["band"] == "20m"


def test_paths_endpoint_team_then_heard(client, monkeypatch):
    import db
    now = datetime.now(timezone.utc).isoformat()
    con = db.connect()
    con.executemany("INSERT INTO stations (callsign, best_grid, last_heard_at) VALUES (?, ?, ?)",
                    [("W4CAT", "EL98", now), ("K8ABC", "EN82", now), ("N0GRID", None, now)])
    con.commit(); con.close()
    monkeypatch.setattr(voacap, "run_path", lambda tx, rx, p:
                        {"rel": _rel(**{"40m": [(0, 24, 80)]}), "muf": [10.0] * 24})
    d = client.get("/api/voacap/paths").json()                 # empty team: auto falls back to heard
    assert d["source"] == "heard" and d["team_size"] == 0
    rows = {r["call"]: r for r in d["rows"]}
    assert set(rows) == {"W4CAT", "K8ABC"}                     # no grid: not listed when heard
    assert rows["W4CAT"]["now"]["band"] == "40m" and rows["W4CAT"]["km"] > 1000
    assert rows["K8ABC"]["error"] == "same grid as yours"
    con = db.connect()
    con.executemany("INSERT INTO team_members (callsign, name, notes, added_at) VALUES (?, '', '', ?)",
                    [("W4CAT", now), ("N0GRID", now)])
    con.commit(); con.close()
    d = client.get("/api/voacap/paths").json()
    assert d["source"] == "team" and [r["call"] for r in d["rows"]] == ["N0GRID", "W4CAT"]
    assert d["rows"][0]["error"] == "no grid known"
    assert client.get("/api/voacap/paths?source=heard").json()["source"] == "heard"
    assert client.get("/api/voacap/paths?source=bogus").status_code == 422
