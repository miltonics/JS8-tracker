"""Online SDRs in, receive only: JS8 decoded from other people's KiwiSDR receivers.

For each SDR, kiwirecorder (jks-prv/kiwiclient) streams a slice of radio spectrum
over the internet; this module cuts it at the JS8 frame times, runs JS8Call's own
stand-alone decoder on every frequency and speed asked for, and joins the frames
into messages. No sound card, no second JS8Call, nothing that can transmit.

What an SDR hears is not what your station hears, so it stays in a table of its
own, sdr_messages. It never enters the JS8 tables, the relay finder, coverage,
the CoT output or anything that transmits.

These receivers belong to hobbyists and have a handful of listener slots each:
  - frequencies up to 8.6 kHz apart share one slot (7.107 and 7.115 do),
  - listening stops by itself after stop_after_h hours,
  - a busy SDR is asked again after ever longer waits,
  - an owner's limit (one connection per person, daily time, unattended time) is
    final: that stream stops until someone switches it on again.

Off until switched on in Settings. The tools come from ./install.sh --sdr.
"""
from __future__ import annotations

import ctypes
import json
import os
import queue
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import wave
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

import db
import js8frames
from parsing import GRID_RE, FrameAssembler, classify_line, looks_like_callsign

TOOLS = Path(__file__).resolve().parent / "sdr_tools"
KIWIRECORDER = TOOLS / "kiwiclient" / "kiwirecorder.py"
JS8 = TOOLS / "js8"

RATE = 12000                         # what the decoder wants
AUDIO_LOW, AUDIO_HIGH = 100, 3100    # Hz above the dial that JS8 stations use
IQ_HALF = 5900                       # an IQ stream reaches this far either side of its centre
GROUP_SPREAD = 2 * IQ_HALF - (AUDIO_HIGH - AUDIO_LOW) - 200    # dials this close share a stream
SPEEDS = {"normal": ("A", 15), "fast": ("B", 10), "turbo": ("C", 6), "slow": ("E", 30)}
MAX_SDRS, MAX_DIALS = 6, 4
RETRY_SECONDS = (15, 60, 120, 300, 600)      # waits between attempts; the last one repeats
GAP_SECONDS = 3                      # silence longer than this: start counting samples afresh
KEEP_DAYS = 7
DECODERS = max(1, min(4, (os.cpu_count() or 2) // 2))

DEFAULT_CONFIG = {
    "enabled": False,
    "dials": [7078000, 7107000, 7115000],
    "speeds": ["normal", "fast", "slow"],
    "ident": "js8-tracker",
    "stop_after_h": 3,
    "sdrs": [],
}

# Two receivers per coast, one group of frequencies each: many owners allow one
# connection per person. dials: [] means all of the frequencies above.
SUGGESTED = [
    {"name": "Michigan", "address": "misdr.proxy.kiwisdr.com:8073", "grid": "EN82dh", "dials": [], "on": True},
    {"name": "East 1 NA5B", "address": "na5b.com:8073", "grid": "FM18js", "dials": [7078000], "on": True},
    {"name": "East 2 K1RA", "address": "kiwisdr.k1ra.us:8073", "grid": "FM18cr", "dials": [7107000, 7115000], "on": True},
    {"name": "West 1 KPH", "address": "kphsdr.com:8073", "grid": "CM88mc", "dials": [7078000], "on": True},
    {"name": "West 2 KFS", "address": "69.27.184.58:8073", "grid": "CM87tj", "dials": [7107000, 7115000], "on": True},
]
DEFAULT_CONFIG["sdrs"] = [{**s, "on": i == 0} for i, s in enumerate(SUGGESTED)]
# More to choose from in the SDR panel, from https://rx-tx.info/map-sdr-points
KNOWN = [
    ("N2YO Virginia", "kiwisdr.n2yo.net:8073", "FM18gv"), ("W7PUA Oregon", "w7pua-2.ddns.net:8073", "CN84jq"),
    ("KFS SE California", "69.27.184.58:8076", ""), ("KB6C California", "kb6c.proxy.kiwisdr.com:8073", ""),
    ("K3FEF Pennsylvania", "kiwisdr.k3fef.com:8073", ""), ("W3HFU Maryland", "sdr.hfunderground.com:8073", ""),
    ("K2ZN New York", "k2zn.ddns.net:8073", ""), ("KU4BY North Carolina", "kiwisdr.ku4by.com:8073", ""),
    ("ND8D Ohio", "nd8d.proxy.kiwisdr.com:8073", ""), ("K9MQ Indiana", "sdr.k9mq.com:8073", ""),
]


def missing_tools() -> Optional[str]:
    """What to tell the operator when the tools are not (all) there."""
    if KIWIRECORDER.exists() and JS8.exists() and js8frames.WORDS_PATH.exists():
        return None
    return "The SDR tools are not installed. In a terminal, in the js8-tracker folder: ./install.sh --sdr"


# ---- settings ----------------------------------------------------------------

def parse_address(text: str) -> str:
    """'http://host:8073/?f=7078usb' or 'host' to 'host:port'."""
    m = re.fullmatch(r"(?:(https?)://)?([A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?)(?::(\d{1,5}))?(?:[/?#].*)?",
                     text.strip())
    port = int(m[3] or (80 if m[1] else 8073)) if m else 0
    if not m or m[1] == "https" or not 0 < port < 65536:
        raise ValueError(f"'{text.strip()[:80]}' is not a KiwiSDR address (example: http://name.example.com:8073)")
    return f"{m[2].lower()}:{port}"


def check_dials(values) -> list[int]:
    dials = sorted({int(d) for d in values})
    if len(dials) > MAX_DIALS:
        raise ValueError(f"up to {MAX_DIALS} frequencies")
    if any(not 100_000 <= d <= 29_990_000 for d in dials):
        raise ValueError("frequencies are dial frequencies between 0.1 and 29.99 MHz, for example 7.078")
    return dials


def validate_config(cfg: dict) -> dict:
    out = {**DEFAULT_CONFIG, **{k: v for k, v in cfg.items() if k in DEFAULT_CONFIG}}
    out["enabled"] = bool(out["enabled"])
    out["dials"] = check_dials(out["dials"])
    if not out["dials"]:
        raise ValueError(f"give 1 to {MAX_DIALS} frequencies")
    out["speeds"] = [s for s in SPEEDS if s in out["speeds"]]
    if not out["speeds"]:
        raise ValueError("choose at least one speed")
    out["ident"] = re.sub(r"[^A-Za-z0-9 /._-]", "", str(out["ident"])).strip(" -")[:30] or DEFAULT_CONFIG["ident"]
    out["stop_after_h"] = float(out["stop_after_h"])
    if not 0 <= out["stop_after_h"] <= 168:
        raise ValueError("hours must be between 0 (never stop) and 168")
    sdrs = []
    for s in out["sdrs"]:
        if not str(s.get("address") or "").strip():
            continue
        address = parse_address(str(s["address"]))
        grid = str(s.get("grid") or "").strip()
        if grid and not GRID_RE.fullmatch(grid):
            raise ValueError(f"'{grid[:12]}' is not a grid square (example: EN82)")
        name = " ".join(str(s.get("name") or "").split())[:24] or address.split(":")[0][:24]
        sdrs.append({"name": name, "address": address, "grid": grid[:4].upper() + grid[4:].lower(),
                     "dials": check_dials(s.get("dials") or []), "on": bool(s.get("on", True))})
    if len(sdrs) > MAX_SDRS:
        raise ValueError(f"up to {MAX_SDRS} SDRs")
    if len({s["address"] for s in sdrs}) < len(sdrs) or len({s["name"].lower() for s in sdrs}) < len(sdrs):
        raise ValueError("two SDRs have the same name or address")
    out["sdrs"] = sdrs
    return out


def group_dials(dials: list[int]) -> list[list[int]]:
    """Frequencies that fit in one stream, and so in one listener slot."""
    groups: list[list[int]] = []
    for d in sorted(dials):
        if groups and d - groups[-1][0] <= GROUP_SPREAD:
            groups[-1].append(d)
        else:
            groups.append([d])
    return groups


def centre_of(dials: list[int]) -> int:
    return round((dials[0] + AUDIO_LOW + dials[-1] + AUDIO_HIGH) / 2)


# ---- storage -----------------------------------------------------------------

def init_schema(cur: sqlite3.Cursor) -> None:
    cur.execute("""
        CREATE TABLE IF NOT EXISTS sdr_messages (
            id TEXT PRIMARY KEY,
            timestamp TEXT NOT NULL,
            sdr TEXT NOT NULL,
            dial_hz INTEGER NOT NULL,
            offset_hz INTEGER,
            speed INTEGER,
            snr INTEGER,
            from_call TEXT,
            to_call TEXT,
            grid TEXT,
            text TEXT NOT NULL,
            missing TEXT
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_sdr_messages_ts ON sdr_messages(timestamp DESC)")


def prune(cur: sqlite3.Cursor, now: datetime) -> int:
    return cur.execute("DELETE FROM sdr_messages WHERE timestamp < ?",
                       ((now - timedelta(days=KEEP_DAYS)).isoformat(),)).rowcount


OWN_GRID_RE = re.compile(r"(?:@HB HEARTBEAT|@ALLCALL CQ[A-Z ]*| GRID) ([A-R]{2}\d{2}(?:[A-X]{2})?)\b")


def store(cur: sqlite3.Cursor, sdr: str, dial: int, msg, at: datetime) -> Optional[str]:
    """Keep one assembled message. Returns the sender's callsign, if it is known."""
    if not msg.text:
        return None
    sender = target = grid = None
    if "start" not in msg.missing:           # without its first frame, any callsign is a guess
        event = classify_line(msg.text)
        head, colon, _ = msg.text.partition(":")
        if event and colon and looks_like_callsign(head.strip()):
            sender = event.source_station
            target = event.group_name or event.target_station
            m = OWN_GRID_RE.search(msg.text)
            grid = m[1] if m else None
    cur.execute("""
        INSERT INTO sdr_messages (id, timestamp, sdr, dial_hz, offset_hz, speed, snr, from_call, to_call, grid,
                                  text, missing)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (str(uuid.uuid4()), at.isoformat(), sdr, dial, round(msg.offset), msg.speed, msg.rx_snr, sender, target,
          grid, msg.text, msg.missing_parts or None))
    return sender


def listing(cur: sqlite3.Cursor, minutes: int, now: datetime, my_call: str = "",
            cached_grid: Callable = lambda call: None, limit: int = 300) -> dict:
    """Messages in the window, and per station where it was heard. Needs sqlite3.Row rows."""
    since = (now - timedelta(minutes=minutes)).isoformat()
    messages = [dict(r) for r in cur.execute(
        "SELECT * FROM sdr_messages WHERE timestamp >= ? ORDER BY timestamp DESC, rowid DESC LIMIT ?", (since, limit))]
    stations: dict[str, dict] = {}
    # SQLite: with MAX(), the other columns come from the row that has the maximum
    for r in cur.execute("SELECT from_call, sdr, dial_hz, snr, COUNT(*) AS n, MAX(timestamp) AS at FROM sdr_messages "
                         "WHERE timestamp >= ? AND from_call IS NOT NULL GROUP BY from_call, sdr, dial_hz "
                         "ORDER BY at DESC", (since,)):
        s = stations.setdefault(r["from_call"], {"callsign": r["from_call"], "last_heard_at": r["at"], "heard": [],
                                                 "grid": None, "radio_at": None, "radio_snr": None})
        s["heard"].append({"sdr": r["sdr"], "dial_hz": r["dial_hz"], "snr": r["snr"], "at": r["at"], "n": r["n"]})
    for call, s in stations.items():
        r = cur.execute("SELECT grid FROM sdr_messages WHERE from_call = ? AND grid IS NOT NULL "
                        "ORDER BY timestamp DESC LIMIT 1", (call,)).fetchone()
        r = r or cur.execute("SELECT best_grid FROM stations WHERE callsign = ?", (call,)).fetchone()
        s["grid"] = (r[0] if r else None) or cached_grid(call)
        r = cur.execute("SELECT rx_snr, MAX(timestamp) AS at FROM events WHERE source_station = ? AND timestamp >= ?",
                        (call, since)).fetchone()
        if r and call != my_call:
            s["radio_at"], s["radio_snr"] = r["at"], r["rx_snr"]
    me = stations.pop(my_call, None) if my_call else None
    return {"messages": messages, "stations": list(stations.values()), "me": me["heard"] if me else []}


# ---- audio -------------------------------------------------------------------

def tune(x, rate: int, shift: float, seconds: int):
    """`seconds` of an IQ stream, retuned so that `shift` Hz becomes 0, as the 12 kHz
    upper-sideband audio a radio on that dial would give (16-bit)."""
    import numpy as np
    spectrum = np.fft.fft(x)
    n = seconds * RATE
    out = np.zeros(n // 2 + 1, dtype=np.complex64)
    half = rate * seconds // 2 - 1
    audio = np.arange(AUDIO_LOW * seconds, AUDIO_HIGH * seconds)
    source = audio + round(shift * seconds)
    inside = np.abs(source) <= half
    out[audio[inside]] = spectrum[source[inside] % len(spectrum)]
    y = np.fft.irfft(out, n)
    rms = float(np.sqrt(np.mean(y * y))) or 1.0
    return np.clip(y * (2000 / rms), -32767, 32767).astype("<i2")


class Slicer:
    """Cuts a stream into JS8 frame slots.

    Time comes from this computer's clock: a sample was heard `lag` seconds before it
    arrived. The network's delay varies, so the least delayed samples of the last
    minute set the clock. The lag starts as a guess and is then corrected with the
    DT the decoder reports: most stations send on time."""

    def __init__(self, rate: int, periods: list[int], lag: float = 0.7):
        self.rate = rate
        self.lag = lag
        self.keep = (max(periods) + 5) * rate
        self.chunks: deque = deque()         # (index of first sample, samples)
        self.count = 0                       # samples so far
        self.starts: deque = deque()         # (arrival, arrival - count / rate)
        self.next = {p: None for p in periods}

    def push(self, x, now: float) -> None:
        self.chunks.append((self.count, x))
        self.count += len(x)
        while self.chunks and self.chunks[0][0] + len(self.chunks[0][1]) < self.count - self.keep:
            self.chunks.popleft()
        self.starts.append((now, now - self.count / self.rate))
        while self.starts[0][0] < now - 60:
            self.starts.popleft()

    def ready(self) -> list[tuple[int, int, object]]:
        """(period, slot start, samples) for every slot that is complete now."""
        import numpy as np
        t0 = min(s for _, s in self.starts) - self.lag       # when sample 0 was on the air
        out = []
        for p, slot in self.next.items():
            if slot is None:
                slot = self.next[p] = (int(t0) // p + 1) * p
            first = round((slot - t0) * self.rate)
            if first + p * self.rate > self.count:
                continue
            self.next[p] = slot + p
            if not self.chunks or first < self.chunks[0][0]:
                continue
            x = np.concatenate([c for _, c in self.chunks])
            a = first - self.chunks[0][0]
            out.append((p, slot, x[a:a + p * self.rate]))
        return out


# ---- decoding ----------------------------------------------------------------

def run_decoder(audio, slot: int, letter: str, workdir: str) -> list[js8frames.Frame]:
    """JS8Call's decoder on one slot of audio."""
    name = datetime.fromtimestamp(slot, timezone.utc).strftime("%y%m%d_%H%M%S.wav")
    folder = tempfile.mkdtemp(dir=workdir)
    try:
        with wave.open(f"{folder}/{name}", "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(audio.tobytes())
        r = subprocess.run([str(JS8), "--js8", "-b", letter, "-d", "3", "-H", str(AUDIO_HIGH), name], cwd=folder,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=60,
                           env={**os.environ, "OMP_NUM_THREADS": "1"}, preexec_fn=lambda: os.nice(10))
        if "<DecodeFinished>" not in r.stdout:
            raise RuntimeError((r.stderr.strip() or "it stopped without an answer").splitlines()[0][:160])
        return [f for f in map(js8frames.parse_line, r.stdout.splitlines()) if f]
    finally:
        shutil.rmtree(folder, ignore_errors=True)


_libc = ctypes.CDLL(None) if sys.platform == "linux" else None


def _die_with_us() -> None:
    """In the child, before it starts: end when the tracker ends, however it ends, so no
    kiwirecorder stays behind on someone's receiver. (PR_SET_PDEATHSIG, SIGTERM)"""
    if _libc:
        _libc.prctl(1, 15)


KEEP_FROM_LOG = ("ip_limit", "inactivity_timeout", "too_busy", "badp", "(SND) down")
REASON_RE = re.compile(r"recv MSG \(SND\) (ip_limit|inactivity_timeout|too_busy|badp|down)(?:: (\d+))?")


def explain(log: list[str], heard: float = 0.0) -> tuple[str, bool]:
    """Why kiwirecorder stopped, for someone who isn't reading its log, and whether
    that is the owner's limit (then we don't come back by ourselves)."""
    text = "".join(log)
    said = {m[1]: m[2] for m in REASON_RE.finditer(text) if not (m[1] == "badp" and m[2] == "0")}
    if "ip_limit" in said:
        return f"The owner allows {said['ip_limit'] or 'limited'} minutes per person a day, and they are used up.", True
    if "inactivity_timeout" in said:
        return f"The owner limits unattended listening to {said['inactivity_timeout'] or 'some'} minutes.", True
    if said.get("badp") == "5":
        return ("This SDR allows one connection per person. In Settings, give it fewer frequencies "
                "and another SDR nearby the rest."), True
    if "too_busy" in said:
        if heard > 3:                        # let in, then sent away once it saw we are not a browser
            return "The owner limits listening by programs, and that share is full or zero. Try another SDR.", False
        return "All listener slots are taken. Trying again later.", False
    if "badp" in said:
        return "This SDR wants a password, or all its open slots are taken.", False
    if "down" in said:
        return "The SDR says it is down.", False
    for sign, meaning in (
        ("Failed to connect", "No answer. Check the address and your internet connection."),
        ("server closed", f"The SDR hung up after {round(heard)} s without saying why. If it keeps doing that, try another."),
        ("numpy", "A Python package is missing: run ./install.sh --sdr again."),
    ):
        if sign in text:
            return meaning, False
    last = next((ln.strip() for ln in reversed(log) if ln.strip()), "it stopped")
    return f"kiwirecorder: {last}"[:200], False


class Feed(threading.Thread):
    """One stream: one SDR, one group of nearby frequencies, one listener slot."""

    def __init__(self, link: "SdrLink", sdr: dict, dials: list[int], config: dict, delay: float):
        super().__init__(daemon=True, name=f"sdr-{sdr['name']}-{dials[0] // 1000}")
        self.link, self.sdr, self.dials, self.config, self.delay = link, sdr, dials, config, delay
        self.stop = threading.Event()
        self.proc: Optional[subprocess.Popen] = None
        self.state, self.detail = "connecting", None      # connecting, listening, waiting, stopped
        self.frames = 0
        self.last_frame_at: Optional[str] = None
        self.checked = 0.0                   # when the decoder last went through sound from here, heard or not
        self.lag = 0.7
        self.dts: deque = deque(maxlen=20)

    def status(self) -> dict:
        return {"sdr": self.sdr["name"], "dials": self.dials, "state": self.state, "detail": self.detail,
                "frames": self.frames, "last_frame_at": self.last_frame_at,
                "checked_ago_s": round(time.time() - self.checked) if self.checked else None}

    def end(self) -> None:
        self.stop.set()
        proc = self.proc
        if proc:
            proc.terminate()

    def note_dt(self, dt: float) -> None:
        self.dts.append(dt)
        if len(self.dts) >= 8:
            mid = sorted(self.dts)[len(self.dts) // 2]
            if abs(mid) > 0.25:
                self.lag = min(max(self.lag - mid, -1.0), 6.0)
                self.dts.clear()

    def command(self) -> list[str]:
        host, port = self.sdr["address"].rsplit(":", 1)
        return [sys.executable, str(KIWIRECORDER), "-s", host, "-p", port, "-u", self.config["ident"],
                "-f", f"{centre_of(self.dials) / 1000:.3f}", "-m", "iq", "-L", str(-IQ_HALF), "-H", str(IQ_HALF),
                "--nc", "--nc-wav", "--log", "debug", "--connect-retries", "1", "--busy-retries", "1",
                "--socket-timeout", "20"]

    def run(self) -> None:
        self.stop.wait(self.delay)           # don't knock on one SDR twice in the same second
        tries = 0
        while not self.stop.is_set():
            self.state, self.detail = "connecting", None
            log: list[str] = []
            heard = 0.0
            final = False
            try:
                heard = self._listen(log)
                problem, final = explain(log, heard)
                if "one connection" in problem and not self.link.has_other(self):
                    final = False            # our own last connection, not yet hung up over there
            except Exception as exc:
                problem = f"{type(exc).__name__}: {exc}"[:200]
            if self.stop.is_set():
                break
            if heard > 600:
                tries = 0
            print(f"[js8-tracker] sdr: {self.sdr['name']} {self.dials[0] / 1e6:.3f}: {problem}", flush=True)
            if final:
                self.state, self.detail = "stopped", problem
                return
            self.state, self.detail = "waiting", problem
            self.stop.wait(RETRY_SECONDS[min(tries, len(RETRY_SECONDS) - 1)])
            tries += 1

    def _watch_log(self, proc: subprocess.Popen, log: list[str]) -> None:
        for raw in proc.stderr:
            line = raw.decode("utf-8", "replace")
            if not any(x in line for x in KEEP_FROM_LOG):
                if "DEBUG" in line or "recv MSG" in line or "send SET" in line:
                    continue
            log.append(line)
            del log[:-40]
            if "server closed" in line:      # kiwirecorder would be back in 5 s, for ever; our waits are longer
                proc.terminate()

    def _listen(self, log: list[str]) -> float:
        """Stream until it ends. Returns the seconds of signal that came in."""
        import numpy as np
        proc = self.proc = subprocess.Popen(self.command(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                            stderr=subprocess.PIPE, cwd=self.link.workdir,
                                            preexec_fn=_die_with_us)
        watcher = threading.Thread(target=self._watch_log, args=(proc, log), daemon=True)
        watcher.start()
        try:
            if self.stop.is_set():
                return 0.0
            header = proc.stdout.read(44)
            if len(header) < 44:
                return 0.0
            channels, rate = struct.unpack("<HI", header[22:28])
            if channels != 2 or not 8000 <= rate <= 50000:
                raise ValueError(f"unexpected stream: {channels} channels at {rate} Hz")
            periods = sorted({SPEEDS[s][1] for s in self.config["speeds"]})
            slicer, last, total, rest = None, 0.0, 0, b""
            print(f"[js8-tracker] sdr: listening to {self.sdr['name']} on "
                  f"{', '.join(f'{d / 1e6:.3f}' for d in self.dials)}", flush=True)
            while True:
                data = proc.stdout.read1(65536)
                if not data:
                    return total / rate
                now = time.time()
                if slicer is None or now - last > GAP_SECONDS:
                    slicer = Slicer(rate, periods, self.lag)
                self.state, last = "listening", now
                data = rest + data
                whole = len(data) // 4 * 4
                rest = data[whole:]
                pairs = np.frombuffer(data[:whole], dtype="<i2").astype(np.float32)
                slicer.lag = self.lag
                slicer.push(pairs[0::2] + 1j * pairs[1::2], now)
                total += whole // 4
                for period, slot, x in slicer.ready():
                    self.link.submit(self, rate, period, slot, x)
        finally:
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            watcher.join(2)
            proc.stdout.close()
            proc.stderr.close()
            self.proc = None


class SdrLink:
    """Runs the feeds the settings ask for, and stores what they hear."""

    def __init__(self, config_path: Path, on_station: Callable[[str], None] = lambda call: None):
        self.path = Path(config_path)
        self.on_station = on_station         # told every callsign heard, to look up its grid
        self._lock = threading.Lock()
        self._store_lock = threading.Lock()
        self._wake = threading.Event()
        self.feeds: list[Feed] = []
        self.detail: Optional[str] = None
        self.stops_at: Optional[float] = None
        self.skipped = 0                     # slots dropped because decoding fell behind
        self.decode_seconds: deque = deque(maxlen=100)
        self.workdir: Optional[str] = None
        self._queues = [queue.Queue() for _ in range(DECODERS)]
        self._workers: list[threading.Thread] = []
        self._assemblers: dict[tuple, FrameAssembler] = {}
        self.config = validate_config({})
        try:
            self.config = validate_config(json.loads(self.path.read_text()))
        except FileNotFoundError:
            pass
        except (ValueError, TypeError, OSError, AttributeError) as exc:
            self.detail = f"sdr_config.json ignored: {exc}"

    def set_config(self, cfg: dict) -> dict:
        with self._lock:
            new = validate_config({**self.config, **cfg})
            if new["enabled"] and not self.config["enabled"] and missing_tools():
                raise ValueError(missing_tools())
            self.path.write_text(json.dumps(new, indent=2))
            changed, self.config = new != self.config, new
            if changed:
                self.detail = None
        if changed:
            self._wake.set()
        return new

    def status(self) -> dict:
        d = list(self.decode_seconds)
        return {**self.config, "detail": self.detail, "tools_missing": missing_tools(),
                "stops_at": datetime.fromtimestamp(self.stops_at, timezone.utc).isoformat() if self.stops_at else None,
                "suggested": SUGGESTED,
                "known": [{"name": n, "address": a, "grid": g} for n, a, g in KNOWN], "skipped": self.skipped,
                "decode_seconds": round(sum(d) / len(d), 2) if d else None,
                "feeds": [f.status() for f in list(self.feeds)]}

    def has_other(self, feed: Feed) -> bool:
        """Is another of our streams using the same SDR?"""
        return any(f is not feed and f.sdr["address"] == feed.sdr["address"] and f.state in ("connecting", "listening")
                   for f in list(self.feeds))

    # -- decoding --

    def submit(self, feed: Feed, rate: int, period: int, slot: int, x) -> None:
        letter = next(let for let, p in SPEEDS.values() if p == period)
        centre = centre_of(feed.dials)
        for dial in feed.dials:
            # one queue per frequency and speed, so a message's frames stay in order
            q = self._queues[hash((feed.sdr["name"], dial, period)) % len(self._queues)]
            q.put((feed, dial, letter, rate, period, slot, x, dial - centre))

    def _decode_worker(self, q: queue.Queue) -> None:
        while True:
            feed, dial, letter, rate, period, slot, x, shift = q.get()
            if feed.stop.is_set():
                continue
            if time.time() - slot > 3 * period + 10:
                self.skipped += 1            # too slow: better the newest than an ever longer queue
                continue
            t = time.monotonic()
            try:
                frames = run_decoder(tune(x, rate, shift, period), slot, letter, self.workdir)
            except Exception as exc:
                if feed.detail is None:
                    print(f"[js8-tracker] sdr: decoder: {type(exc).__name__}: {exc}", flush=True)
                feed.detail = f"The decoder failed: {exc}"[:200]
                continue
            self.decode_seconds.append(time.monotonic() - t)
            if feed.stop.is_set():
                continue
            feed.detail = None
            feed.checked = time.time()
            self.take(feed, dial, frames, slot + period)

    def take(self, feed: Feed, dial: int, frames: list, at: float) -> None:
        done = []
        with self._store_lock:
            asm = self._assemblers.setdefault((feed.sdr["name"], dial), FrameAssembler())
            for f in frames:
                feed.frames += 1
                feed.last_frame_at = datetime.fromtimestamp(at, timezone.utc).isoformat()
                feed.note_dt(f.dt)
                done += asm.push(f.text, f.flags, f.offset, f.speed, now=at, snr=f.snr)
        self._store(feed.sdr["name"], dial, done, at)

    def _store(self, sdr: str, dial: int, messages: list, at: float) -> None:
        if not messages:
            return
        calls = []
        con = db.connect()
        try:
            cur = con.cursor()
            for m in messages:
                calls.append(store(cur, sdr, dial, m, datetime.fromtimestamp(at, timezone.utc)))
            con.commit()
        finally:
            con.close()
        for call in {c for c in calls if c}:
            self.on_station(call)

    def _expire(self) -> None:
        now = time.time()
        with self._store_lock:
            late = [(key, asm.expire(now)) for key, asm in self._assemblers.items()]
        for (sdr, dial), messages in late:
            self._store(sdr, dial, messages, now)

    # -- the thread --

    def _start(self) -> None:
        cfg = self.config
        if not self.workdir:
            self._tmp = tempfile.TemporaryDirectory(prefix="js8t-sdr-", ignore_cleanup_errors=True)
            self.workdir = self._tmp.name
        if not self._workers:
            self._workers = [threading.Thread(target=self._decode_worker, args=(q,), daemon=True, name=f"sdr-decode-{i}")
                             for i, q in enumerate(self._queues)]
            for w in self._workers:
                w.start()
        self.stops_at = time.time() + cfg["stop_after_h"] * 3600 if cfg["stop_after_h"] else None
        self.skipped = 0
        self.feeds = [Feed(self, s, dials, cfg, 3.0 * i)
                      for s in cfg["sdrs"] if s["on"] for i, dials in enumerate(group_dials(s["dials"] or cfg["dials"]))]
        for f in self.feeds:
            f.start()

    def _end(self) -> None:
        feeds, self.feeds, self.stops_at = self.feeds, [], None
        for f in feeds:
            f.end()
        for f in feeds:
            f.join(8)
        self._expire()

    def close(self) -> None:
        """The tracker is stopping: leave no kiwirecorder behind on someone's SDR."""
        for f in list(self.feeds):
            f.end()
        if self.workdir:
            self._tmp.cleanup()

    def run(self) -> None:
        running = None
        while True:
            self._wake.clear()
            try:
                if self.stops_at and time.time() >= self.stops_at:
                    hours = f"{self.config['stop_after_h']:g}"
                    self.set_config({"enabled": False})
                    self.detail = f"Stopped by itself after {hours} h, to free the listener slots. Switch it on to go on."
                cfg = self.config
                want = cfg if cfg["enabled"] else None
                if want and missing_tools():
                    self.detail, want = missing_tools(), None
                if want != running:
                    self._end()
                    if want:
                        self._start()
                    running = want
                self._expire()
            except Exception as exc:
                self.detail = f"{type(exc).__name__}: {exc}"[:200]
                print(f"[js8-tracker] sdr: {self.detail}", flush=True)
            self._wake.wait(5)
