"""Online SDRs in: real JS8 audio, the real decoder and the real kiwirecorder,
against a pretend KiwiSDR (tests/fake_kiwi.py)."""
import json
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent))

import core
import db
import health
import js8_signal as js8
import js8frames
import sdr
from fake_kiwi import FakeKiwi, tx
from parsing import AssembledMessage, FrameAssembler

NOW = datetime(2026, 12, 24, 1, 0, tzinfo=timezone.utc)
needs_tools = pytest.mark.skipif(sdr.missing_tools() is not None, reason="needs ./install.sh --sdr")
needs_words = pytest.mark.skipif(not js8frames.WORDS_PATH.exists(), reason="needs ./install.sh --sdr")


def until(check, seconds=8):
    end = time.time() + seconds
    while time.time() < end:
        got = check()
        if got:
            return got
        time.sleep(0.05)
    raise AssertionError("timed out waiting")


@pytest.fixture
def client(temp_db, backend_module):
    return TestClient(backend_module.app)


# ---- frames to text ----------------------------------------------------------

@pytest.mark.parametrize("line,text", [      # frames heard on the air, from js8py's tests
    ("151615 -11  0.3 2457 A  ViZoThL+C+aL         3", "G0CQZ: DF4MJ SNR -10 "),
    ("165430 -14  2.5 1697 A  Tuj1fVGGPoy0         1", "RV4CQ: @APRSIS GRID "),
    ("183445 -24  0.3 1520 A  VkrOrOOSTgK0         1", "M0SUY: SV1GGY>"),
    ("172300 -12  0.4 1044 A  2jNlWSPIPQ-W         3", "LZ1CWK: @ALLCALL CQ CQ CQ KN32 "),
    ("192415 -15  0.4  953 A  1-ckNKyPOVwh         3", "G0CQZ: @HB HEARTBEAT IO91 "),
    ("063545 -10 -0.2 1164 A  BYh0otuHOS3G         1", "SP5GSM: "),
    ("183500 -22  0.5 1519 A  iXvZfxW3Sju+         2", "KALHSPERA VNE"),
    ("201115 -16  0.6 1075 A  YNlWl7V+Uw-j         0", "F DIGI TOO DM7"),
])
def test_frames_from_the_air(line, text):
    assert js8frames.parse_line(line).text == text


@needs_words
def test_compressed_text():
    assert js8frames.parse_line("140000 -11  0.4 1050 A  qBdgE+EP++++         2").text == "IN ITALY TODAY"


def test_decoder_chatter_is_not_a_frame():
    for line in ("<DecodeStarted>   0   0", " EOF on input file x.wav", "<DecodeFinished>   2", "",
                 "001500 -13  0.5 1500 A  1-ckNKyPO wh         3"):
        assert js8frames.parse_line(line) is None


def test_group_without_a_number_keeps_its_command():
    """@GHOSTNET MSG comes as two compound frames: who sends, then to whom with the command."""
    asm, out = FrameAssembler(), []
    for payload, flags in js8.message(js8.compound("KE8TST"), js8.compound("@GHOSTNET", "MSG"),
                                      *js8.text_frames("NET AT 0100Z")):
        f = js8frames.parse_line(f"001500 -13  0.5 1500 A  {payload}         {flags}")
        out += asm.push(f.text, f.flags, f.offset, f.speed, now=0)
    assert [m.text for m in out] == ["KE8TST: @GHOSTNET MSG NET AT 0100Z"]


# ---- audio -------------------------------------------------------------------

def test_nearby_frequencies_share_a_stream():
    assert sdr.group_dials([7115000, 7078000, 7107000]) == [[7078000], [7107000, 7115000]]
    centre = sdr.centre_of([7107000, 7115000])
    assert 7107000 + sdr.AUDIO_LOW - centre >= -sdr.IQ_HALF and 7115000 + sdr.AUDIO_HIGH - centre <= sdr.IQ_HALF


@needs_tools
@pytest.mark.parametrize("rate", [12000, 20250])
def test_two_frequencies_from_one_stream(rate, tmp_path):
    centre = sdr.centre_of([7107000, 7115000])
    rng = np.random.default_rng(3)
    x = rng.normal(0, 200, 15 * rate) + 1j * rng.normal(0, 200, 15 * rate)
    for call, rf in (("K4ABC", 7107700), ("W7XYZ", 7117500)):
        s = js8.signal(js8.heartbeat(call, "EN82"), 3, "A", rf - centre, rate) * js8.amplitude(-12, 200)
        x[rate // 2:rate // 2 + len(s)] += s
    heard = {}
    for dial in (7107000, 7115000):
        frames = sdr.run_decoder(sdr.tune(x, rate, dial - centre, 15), 1798074900, "A", str(tmp_path))
        heard[dial] = [(f.text.split(":")[0], round(f.offset, -1)) for f in frames]
    assert heard == {7107000: [("K4ABC", 700)], 7115000: [("W7XYZ", 2500)]}
    assert list(tmp_path.iterdir()) == []


def test_slicer_cuts_on_the_slot():
    s = sdr.Slicer(100, [6], lag=0.5)
    t0, out = 1000.0, []                      # on the air from t0, arriving 0.5 to 0.9 s late
    for i in range(200):
        x = np.arange(i * 10, i * 10 + 10)
        s.push(x, t0 + (i + 1) * 0.1 + 0.5 + (0.4 if i % 7 else 0))
        out += s.ready()
    assert [(p, slot) for p, slot, _ in out] == [(6, 1002), (6, 1008), (6, 1014)]
    assert [len(x) for _, _, x in out] == [600, 600, 600]
    assert all(abs(x[0] - (slot - t0) * 100) <= 1 for _, slot, x in out)


def test_clock_follows_what_the_decoder_sees():
    feed = sdr.Feed(None, {"name": "x"}, [7078000], {}, 0)
    for dt in (1.0, 1.1, 0.9, 1.0, -2.0, 1.0, 1.0, 1.2):
        feed.note_dt(dt)
    assert feed.lag == pytest.approx(0.7 - 1.0)


# ---- the whole chain ---------------------------------------------------------

@needs_tools
def test_heard_from_a_kiwi(temp_db, tmp_path, client, monkeypatch):
    m = js8.message
    kiwi = FakeKiwi([
        tx(7078000, 800, m(js8.heartbeat("K4ABC", "FM18")), "C"),
        tx(7078000, 1500, m(js8.heartbeat("KE8SWO", "EN82")), "C"),
        tx(7107000, 1200, m(js8.directed("N8DEF", "W1AW", "SNR", -9)), "C"),
        tx(7115000, 2000, m(js8.heartbeat("W7XYZ", "CN85", cq=True)), "C"),
    ])
    asked = []
    link = sdr.SdrLink(tmp_path / "sdr_config.json", asked.append)
    monkeypatch.setattr(core, "sdr_link", link)
    monkeypatch.setattr(core, "MYCALL", "KE8SWO")
    threading.Thread(target=link.run, daemon=True).start()
    r = client.post("/api/sdr", json={"enabled": True, "speeds": ["turbo"], "sdrs": [
        {"name": "Pretend", "address": f"http://{kiwi.address}/?f=7078usb"}]})
    assert r.status_code == 200, r.text
    try:
        def heard():
            d = client.get("/api/sdr").json()
            return d if len(d["stations"]) == 3 and d["me"] else None
        d = until(heard, 40)
        got = {s["callsign"]: (s["heard"][0]["dial_hz"], s["grid"]) for s in d["stations"]}
        assert got["K4ABC"] == (7078000, "FM18") and got["W7XYZ"] == (7115000, "CN85")
        assert got["N8DEF"][0] == 7107000
        assert d["me"][0]["sdr"] == "Pretend"
        assert kiwi.connections == 2             # three frequencies, two listener slots
        assert {f["state"] for f in d["status"]["feeds"]} == {"listening"}
        assert all(f["checked_ago_s"] < 30 for f in d["status"]["feeds"])   # what the page calls Live
        assert {"K4ABC", "N8DEF", "W7XYZ"} <= set(asked)
        assert any(c == "SET ident_user=js8-tracker" for c in kiwi.commands)
        con = sqlite3.connect(temp_db)           # none of it in the station's own tables
        assert con.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
        con.close()
    finally:
        client.post("/api/sdr", json={"enabled": False})
        until(lambda: not link.feeds and kiwi.open == 0, 10)
        kiwi.close()


@needs_tools
@pytest.mark.parametrize("refuse,after,state,words", [
    ("too_busy=4", 0, "waiting", "slots are taken"),
    ("too_busy=0", 5, "waiting", "limits listening by programs"),
    ("down", 0, "waiting", "it is down"),
    ("", 1, "waiting", "hung up after"),
    ("ip_limit=60,1.2.3.4", 1, "stopped", "allows 60 minutes per person a day"),
    ("inactivity_timeout=30", 1, "stopped", "unattended listening to 30 minutes"),
])
def test_refusals_are_explained(temp_db, tmp_path, refuse, after, state, words):
    kiwi = FakeKiwi([], refuse=refuse, refuse_after=after)
    link = sdr.SdrLink(tmp_path / "sdr_config.json")
    threading.Thread(target=link.run, daemon=True).start()
    link.set_config({"enabled": True, "dials": [7078000], "sdrs": [{"name": "x", "address": kiwi.address}]})
    try:
        feed = until(lambda: next((f for f in link.feeds if f.state in ("waiting", "stopped")), None), 20)
        assert feed.state == state and words in feed.detail and "1.2.3.4" not in feed.detail
        n = kiwi.connections
        time.sleep(1)
        assert kiwi.connections == n             # doesn't ask again at once
    finally:
        link.set_config({"enabled": False})
        until(lambda: not link.feeds)
        kiwi.close()


@needs_tools
def test_one_connection_each_and_frequencies_per_sdr(temp_db, tmp_path):
    a, b = FakeKiwi([], one_each=True), FakeKiwi([], one_each=True)
    link = sdr.SdrLink(tmp_path / "sdr_config.json")
    threading.Thread(target=link.run, daemon=True).start()
    try:
        link.set_config({"enabled": True, "sdrs": [{"name": "a", "address": a.address}]})
        until(lambda: sorted(f.state for f in link.feeds) == ["listening", "stopped"], 15)
        assert "one connection per person" in next(f.detail for f in link.feeds if f.state == "stopped")
        link.set_config({"sdrs": [{"name": "a", "address": a.address, "dials": [7078000]},
                                  {"name": "b", "address": b.address, "dials": [7115000, 7107000]}]})
        until(lambda: [(f.sdr["name"], f.dials, f.state) for f in link.feeds] == [
            ("a", [7078000], "listening"), ("b", [7107000, 7115000], "listening")], 30)
    finally:
        link.set_config({"enabled": False})
        until(lambda: not link.feeds, 10)
        a.close()
        b.close()


def test_the_suggestions_are_valid():
    for sdrs in (sdr.SUGGESTED, [{"name": n, "address": a, "grid": g} for n, a, g in sdr.KNOWN][:sdr.MAX_SDRS]):
        assert len(sdr.validate_config({"sdrs": sdrs})["sdrs"]) == len(sdrs)


@needs_tools
def test_stops_by_itself(temp_db, tmp_path):
    link = sdr.SdrLink(tmp_path / "sdr_config.json")
    threading.Thread(target=link.run, daemon=True).start()
    link.set_config({"enabled": True, "stop_after_h": 0.0003, "sdrs": [{"name": "x", "address": "127.0.0.1:1"}]})
    until(lambda: link.feeds)
    until(lambda: not link.config["enabled"] and not link.feeds, 15)
    assert "Stopped by itself" in link.status()["detail"]


# ---- storage and settings ----------------------------------------------------

def put(text, sdr_name="Michigan", snr=-10, missing=(), at=NOW, dial=7078000):
    con = db.connect()
    try:
        got = sdr.store(con.cursor(), sdr_name, dial,
                        AssembledMessage(text=text, offset=1500, speed=0, frames=1, missing=list(missing), rx_snr=snr), at)
        con.commit()
        return got
    finally:
        con.close()


def listed(**kw):
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        return sdr.listing(con.cursor(), 60, NOW, **kw)
    finally:
        con.close()


def test_compared_with_your_radio(temp_db):
    put("K4ABC: @HB HEARTBEAT FM18", "Michigan", -12, at=NOW - timedelta(minutes=5))
    put("K4ABC: W1AW SNR -09", "Michigan", -8, at=NOW - timedelta(minutes=2))
    put("K4ABC: @HB HEARTBEAT FM18", "East coast", 3, at=NOW - timedelta(minutes=5))
    put("KE8SWO: @HB HEARTBEAT EN82", "East coast", -15)
    con = db.connect()
    con.execute("INSERT INTO events (id, timestamp, raw_text, event_type, source_station, hearing_layer, confidence, rx_snr) "
                "VALUES ('1', ?, 'x', 'x', 'K4ABC', 'direct', 'high', -20)", (NOW.isoformat(),))
    con.commit()
    con.close()
    d = listed(my_call="KE8SWO")
    (s,) = d["stations"]
    assert (s["callsign"], s["grid"], s["radio_snr"]) == ("K4ABC", "FM18", -20)
    assert [(h["sdr"], h["snr"], h["n"]) for h in s["heard"]] == [("Michigan", -8, 2), ("East coast", 3, 1)]
    assert [(h["sdr"], h["snr"]) for h in d["me"]] == [("East coast", -15)]


def test_no_sender_is_made_up(temp_db):
    assert put("W1AW 73 DE K4ABC", missing=["start"]) is None
    assert put("SOME TEXT K4ABC") is None
    assert put("K4ABC: GOING TO EN82 TODAY") == "K4ABC"
    d = listed()
    assert [s["callsign"] for s in d["stations"]] == ["K4ABC"] and d["stations"][0]["grid"] is None
    assert len(d["messages"]) == 3


def test_prune(temp_db):
    put("K4ABC: @HB HEARTBEAT FM18")
    con = db.connect()
    assert sdr.prune(con.cursor(), NOW + timedelta(days=6)) == 0
    assert sdr.prune(con.cursor(), NOW + timedelta(days=8)) == 1
    con.close()


def test_addresses():
    assert sdr.parse_address(" http://Name.Example.com:8073/?f=7078usb ") == "name.example.com:8073"
    assert sdr.parse_address("name.example.com") == "name.example.com:8073"
    assert sdr.parse_address("http://name.example.com") == "name.example.com:80"
    for bad in ("-s evil", "--admin", "https://x.com", "a b", "x:0", "x:99999", "x;ls", ""):
        with pytest.raises(ValueError):
            sdr.parse_address(bad)


def test_settings_are_checked_and_off_by_default(temp_db, tmp_path, client, monkeypatch):
    path = tmp_path / "sdr_config.json"
    monkeypatch.setattr(core, "sdr_link", sdr.SdrLink(path))
    assert client.get("/api/sdr").json()["status"]["enabled"] is False
    for bad in ({"dials": []}, {"dials": [7078]}, {"speeds": ["warp"]}, {"stop_after_h": 999},
                {"sdrs": [{"address": "--admin"}]}, {"sdrs": [{"address": "a.com", "grid": "nope"}]},
                {"sdrs": [{"address": "a.com"}, {"address": "a.com"}]}):
        assert client.post("/api/sdr", json=bad).status_code == 422, bad
    assert not path.exists()
    assert client.post("/api/sdr", json={"dials": [7115000, 7078000]}).json()["dials"] == [7078000, 7115000]
    assert json.loads(path.read_text())["enabled"] is False
    monkeypatch.setattr(sdr, "missing_tools", lambda: "run ./install.sh --sdr")
    r = client.post("/api/sdr", json={"enabled": True})
    assert r.status_code == 422 and "--sdr" in r.json()["detail"]


def test_health_only_mentions_sdrs_when_on():
    def row(s):
        return [c for c in health.evaluate({"sdr": s}, NOW)["checks"] if c["id"] == "sdr"]
    ok, bad = {"sdr": "A", "state": "listening"}, {"sdr": "B", "state": "waiting", "detail": "busy"}
    assert row({"enabled": False}) == []
    assert row({"enabled": True, "feeds": [ok]})[0]["state"] == "ok"
    assert row({"enabled": True, "feeds": [ok, bad]})[0]["fix"] == "B: busy"
    assert row({"enabled": True, "feeds": [ok], "skipped": 3})[0]["state"] == "warn"


@pytest.mark.skipif(sys.platform != "linux", reason="Linux only")
def test_no_listener_outlives_the_tracker():
    """Killed outright, the tracker must still not leave kiwirecorder on someone's receiver."""
    code = ("import subprocess, os, signal, sdr\n"
            "p = subprocess.Popen(['sleep', '60'], preexec_fn=sdr._die_with_us)\n"
            "print(p.pid, flush=True)\n"
            "os.kill(os.getpid(), signal.SIGKILL)\n")
    out = subprocess.run([sys.executable, "-c", code], cwd=Path(sdr.__file__).parent, capture_output=True, text=True)
    stat = Path(f"/proc/{int(out.stdout)}/stat")
    until(lambda: not stat.exists() or stat.read_text().split()[2] == "Z", 3)
