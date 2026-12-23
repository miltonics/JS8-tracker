"""Dial readback after a frequency change, against a simulated JS8Call and radio.

The simulation follows JS8Call 3's source: RIG.SET_FREQ makes it report the asked
frequency at once, and its next polls of the radio bring back the real dial."""

import json
import socket
import threading
import time

import pytest

import core
import dialcheck
import ingest
import tx

pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

pytestmark = pytest.mark.real_dial_check

HOME, NET = 14_078_000, 7_078_000


class Sim:
    """JS8Call plus a radio on a UDP port. mode: what the radio does with a change."""

    def __init__(self, sock, tracker_addr):
        self.sock, self.to = sock, tracker_addr
        self.mode, self.radio, self.shown = "moves", HOME, HOME
        self.ptt, self.poll_at, self.arrive_at, self.want = False, None, None, None
        self.poll, self.slow, self.types = 0.4, 0.8, []

    def tick(self):
        now = time.time()
        if self.arrive_at and now >= self.arrive_at:
            self.radio, self.arrive_at = self.want, None
        if self.poll_at and now >= self.poll_at:
            self.shown = self.radio

    def set(self, hz):
        self.want = hz
        if self.mode == "refused":                # Monitor off, or transmitting
            return
        self.shown, self.poll_at = hz, time.time() + self.poll
        if self.mode == "moves":
            self.radio = hz
        elif self.mode == "rounds":
            self.radio = hz + 60
        elif self.mode == "slow":
            self.arrive_at = time.time() + self.slow

    def run(self):
        while True:
            try:
                msg = json.loads(self.sock.recvfrom(65535)[0])
            except socket.timeout:
                self.tick()
                continue
            except (OSError, ValueError):          # closed at the end of the test
                return
            self.tick()
            self.types.append(msg["type"])
            if msg["type"] == "RIG.SET_FREQ":
                self.set(msg["params"]["DIAL"])
            elif msg["type"] == "RIG.GET_PTT":
                self.answer("RIG.PTT_STATUS", {"PTT": self.ptt})
            elif msg["type"] == "RIG.GET_FREQ" and self.mode != "silent":
                dial = 0 if self.mode == "no_cat" else self.shown + (1500 if self.ptt else 0)
                self.answer("RIG.FREQ", {"DIAL": dial, "OFFSET": 1500, "FREQ": dial + 1500})
            elif msg["type"] == "MODE.GET_SPEED":
                self.answer("MODE.SPEED", {"SPEED": 0})

    def answer(self, kind, params):
        self.sock.sendto(json.dumps({"type": kind, "value": "", "params": params}).encode(), self.to)


@pytest.fixture
def sim(backend_module, temp_db, monkeypatch):
    ours = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ours.bind(("127.0.0.1", 0))
    js8 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    js8.bind(("127.0.0.1", 0))
    js8.settimeout(0.05)
    monkeypatch.setattr(core, "_js8_api_sock", ours)
    monkeypatch.setattr(core, "_js8_api_peer", {"addr": js8.getsockname(), "at": time.time()})
    monkeypatch.setattr(core, "tx_pending", tx.PendingStore())
    monkeypatch.setattr(dialcheck, "QUICK_WAIT", 0.6)
    monkeypatch.setattr(dialcheck, "WATCH_SECONDS", 1.6)
    monkeypatch.setattr(dialcheck, "WATCH_EVERY", 0.2)
    monkeypatch.setattr(dialcheck, "_check", None)
    with core.STATUS_LOCK:
        core.STATUS.update(current_dial_freq_hz=HOME, current_offset=1500, current_speed=0, rig_read_dial=HOME)

    def listen():                                 # the tracker's side, through the real ingest
        while True:
            try:
                ingest._handle_js8call_api_packet(json.loads(ours.recvfrom(65535)[0]))
            except (OSError, ValueError):          # closed at the end of the test
                return
    s = Sim(js8, ours.getsockname())
    threads = [threading.Thread(target=f, daemon=True) for f in (listen, s.run)]
    for t in threads:
        t.start()
    yield s
    monkeypatch.setattr(dialcheck, "_check", None)      # stops a watcher still running
    for t in threading.enumerate():
        if t.name == "dial-check":
            t.join(3)
    for sock in (ours, js8):
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        sock.close()


@pytest.fixture
def client(sim, backend_module):
    return TestClient(backend_module.app)


def qsy(client, freq="7.078"):
    token = client.post("/api/rig/prepare-qsy", json={"freq": freq}).json()["token"]
    r = client.post("/api/nets/apply", json={"token": token})
    assert r.status_code == 200, r.text
    return r.json()["dial_check"]


def later(client, state, timeout=5):
    """Wait for the page's view of the check to reach a state."""
    end = time.time() + timeout
    while time.time() < end:
        d = client.get("/api/nets/plans").json()["dial_check"]
        if d["state"] == state:
            return d
        time.sleep(0.05)
    raise AssertionError(f"never {state}: {d}")


def finish():
    for t in threading.enumerate():
        if t.name == "dial-check":
            t.join(5)


def log(client):
    return client.get("/api/tx/log").json()[0]["result"]


def test_radio_moves(client, sim):
    assert qsy(client)["state"] == "ok"
    finish()
    d = client.get("/api/nets/plans").json()["dial_check"]
    assert d["state"] == "ok" and d["text"] == "" and log(client) == "sent"
    assert sim.types.count("RIG.SET_FREQ") == 1


def test_js8call_refuses_the_change(client, sim):
    sim.mode = "refused"
    d = qsy(client)
    assert d["state"] == "off" and d["got"] == HOME
    assert "did not move: it is still on 14.078 MHz, not 7.078 MHz" in d["text"]
    assert log(client) == "error: dial reads 14.078 MHz"
    finish()
    assert sim.types.count("RIG.SET_FREQ") == 1                    # never retried by itself


def test_radio_ignores_it_but_js8call_echoes(client, sim):
    """The first answer repeats what we asked; only the later polls tell."""
    sim.mode = "ignores"
    assert qsy(client)["state"] == "ok" and log(client) == "sent"
    d = later(client, "off")
    assert d["got"] == HOME and "still on 14.078 MHz" in d["text"]
    assert log(client) == "error: dial reads 14.078 MHz"


def test_slow_radio_clears_the_warning(client, sim):
    sim.mode, sim.poll, sim.slow = "slow", 0.0, 1.0
    assert qsy(client)["state"] == "off"
    assert later(client, "ok")["text"] == ""
    finish()
    assert log(client) == "sent"


def test_no_dial_from_js8call(client, sim):
    sim.mode = "no_cat"                                            # answers with dial 0
    d = qsy(client)
    assert d["state"] == "unknown" and "did not report the dial" in d["text"]
    assert "could not be read back" in log(client)
    sim.mode = "silent"
    assert qsy(client)["state"] == "unknown"


def test_rounding_and_split_are_not_warnings(client, sim):
    sim.mode = "rounds"
    qsy(client)
    finish()
    assert client.get("/api/nets/plans").json()["dial_check"]["state"] == "ok"
    sim.mode, sim.ptt = "moves", True                              # TX dial shifted by split
    assert qsy(client)["state"] == "ok"
    assert dialcheck.judge(NET, {"hz": NET + 1500, "ptt": False}) == "off"


def test_newer_change_replaces_the_older_check(client, sim):
    sim.mode = "refused"
    first = qsy(client)
    sim.mode = "moves"
    second = qsy(client, "3.578")
    finish()
    d = client.get("/api/nets/plans").json()["dial_check"]
    assert second["id"] != first["id"] and (d["id"], d["state"]) == (second["id"], "ok")


def test_warning_goes_when_the_dial_is_set_by_hand(client, sim):
    sim.mode = "refused"
    qsy(client)
    finish()
    sim.shown = sim.radio = NET                                    # the operator turns the knob
    client.post("/api/nets/read-rig")
    assert client.get("/api/nets/plans").json()["dial_check"]["state"] == "ok"
    assert log(client) == "error: dial reads 14.078 MHz"           # the log keeps what happened


def test_net_switch_and_return_are_checked(client, sim):
    pid = client.post("/api/nets/plans", json={"name": "Net", "dial_hz": NET}).json()["id"]
    for action, want in (("switch", NET), ("return", HOME)):
        token = client.post("/api/nets/prepare", json={"plan_id": pid, "action": action}).json()["token"]
        d = client.post("/api/nets/apply", json={"token": token}).json()["dial_check"]
        assert (d["state"], d["want"]) == ("ok", want)
