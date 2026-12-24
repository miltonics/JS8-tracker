"""A pretend KiwiSDR: enough of its WebSocket protocol for the real kiwirecorder,
with real JS8 signals on a pretend 40 m band, on time by this computer's clock.

    venv/bin/python tests/fake_kiwi.py 8073        a small band to look at by hand
"""
from __future__ import annotations

import base64
import hashlib
import re
import socket
import struct
import sys
import threading
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import js8_signal as js8

RATE = 12000
BLOCK = 512
NOISE = 200.0


def tx(dial: int, offset: float, frames: list, mode: str = "A", snr: float = 0, first_slot: int = 0, every: int = 0):
    """Frames sent in consecutive slots, starting at slot `first_slot` (a slot number since
    1970), again every `every` slots (0: straight after the last frame)."""
    return {"rf": dial + offset, "frames": frames, "mode": mode, "snr": snr, "first": first_slot,
            "every": every or len(frames)}


class FakeKiwi:
    def __init__(self, band: list, port: int = 0, refuse: str = "", refuse_after: float = 0,
                 one_each: bool = False, delay: float = 0.4, seed: int = 0):
        self.band, self.refuse, self.delay, self.seed = band, refuse, delay, seed
        self.refuse_after, self.one_each = refuse_after, one_each
        self.commands: list[str] = []
        self.connections = self.open = 0
        self.stopping = threading.Event()
        self.sock = socket.create_server(("127.0.0.1", port))
        self.address = f"127.0.0.1:{self.sock.getsockname()[1]}"
        self._cache: dict = {}
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self) -> None:
        self.stopping.set()
        self.sock.close()

    def _accept(self) -> None:
        while not self.stopping.is_set():
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    @staticmethod
    def _send(c: socket.socket, payload: bytes) -> None:
        n = len(payload)
        c.sendall(b"\x82" + (bytes([n]) if n < 126 else b"\x7e" + struct.pack(">H", n)) + payload)

    def _serve(self, c: socket.socket) -> None:
        self.open += 1
        try:
            f = c.makefile("rb")
            key = ""
            while (line := f.readline().strip()):
                if line.lower().startswith(b"sec-websocket-key:"):
                    key = line.split(b":", 1)[1].strip().decode()
            accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
            c.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
            tuned = threading.Event()
            state: dict = {}

            def read():
                try:
                    while True:
                        h = f.read(2)
                        if len(h) < 2:
                            break
                        n = h[1] & 127
                        if n == 126:
                            n = struct.unpack(">H", f.read(2))[0]
                        mask = f.read(4)
                        text = bytes(b ^ mask[i % 4] for i, b in enumerate(f.read(n))).decode("latin-1")
                        self.commands.append(text)
                        m = re.match(r"SET mod=(\w+) low_cut=(-?\d+) high_cut=(-?\d+) freq=([\d.]+)", text)
                        if m:
                            state.update(mod=m[1], low=int(m[2]), high=int(m[3]), centre=float(m[4]) * 1000)
                            tuned.set()
                except (OSError, ValueError):
                    pass
                state["gone"] = True
                tuned.set()
            threading.Thread(target=read, daemon=True).start()
            refuse = "badp=5" if self.one_each and self.open > 1 else "" if self.refuse_after else self.refuse
            if refuse:
                self._send(c, b"MSG " + refuse.encode())
                time.sleep(1)
                return
            self._send(c, b"MSG version_maj=1 version_min=700 bandwidth=30000000 freq_offset=0.000")
            self._send(c, f"MSG audio_rate={RATE} sample_rate={RATE}.0".encode())
            tuned.wait(5)
            assert state["mod"] == "iq"
            self._stream(c, state)
        except OSError:
            pass
        finally:
            self.open -= 1
            c.close()

    def _wave(self, t: dict, frame: tuple, centre: float):
        key = (t["rf"], frame, t["mode"], centre)
        if key not in self._cache:
            a = js8.amplitude(t["snr"], NOISE)
            self._cache[key] = (a * js8.signal(*frame, t["mode"], t["rf"] - centre)).astype(np.complex64)
        return self._cache[key]

    def _stream(self, c: socket.socket, state: dict) -> None:
        rng = np.random.default_rng(self.seed)
        centre = state["centre"]
        begin = time.time()
        n = 0
        while not self.stopping.is_set() and not state.get("gone"):
            at = begin + n / RATE                       # when this block's first sample was on the air
            wait = at + BLOCK / RATE + self.delay - time.time()
            if wait > 0:
                time.sleep(wait)
            # a real sideband's noise: NOISE is its rms, so twice that power over the full IQ width
            x = (rng.normal(0, NOISE, BLOCK) + 1j * rng.normal(0, NOISE, BLOCK)).astype(np.complex64)
            for t in self.band:
                if not state["low"] - 100 < t["rf"] - centre < state["high"]:
                    continue
                _, start, period = js8.MODES[t["mode"]]
                slot = int(at // period)
                if slot < t["first"]:
                    continue
                i = (slot - t["first"]) % t["every"]
                if i >= len(t["frames"]):
                    continue
                w = self._wave(t, t["frames"][i], centre)
                a = round((at - slot * period - start) * RATE)
                lo, hi = max(a, 0), min(a + BLOCK, len(w))
                if hi > lo:
                    x[lo - a:hi - a] += w[lo:hi]
            s = np.empty(2 * BLOCK, dtype=">i2")
            s[0::2], s[1::2] = np.clip(x.real, -32767, 32767), np.clip(x.imag, -32767, 32767)
            self._send(c, b"SND" + struct.pack("<BI", 0x08, n // BLOCK) + struct.pack(">H", 300)
                       + bytes(10) + s.tobytes())
            n += BLOCK
            if self.refuse_after and n > self.refuse_after * RATE:
                if self.refuse:
                    self._send(c, b"MSG " + self.refuse.encode())
                c.sendall(b"\x88\x02\x03\xe8")      # a clean close
                return


def demo_band() -> list:
    m = js8.message
    return [
        tx(7078000, 700, m(js8.heartbeat("K4ABC", "FM18")), snr=-6, every=4),
        tx(7078000, 1100, m(js8.heartbeat("W7XYZ", "CN85", cq=True)), snr=-12, every=5),
        tx(7078000, 1500, m(js8.directed("N8DEF", "W1AW", "SNR", -9)), snr=-3, every=3),
        tx(7078000, 1900, m(js8.heartbeat("VE3TST", "FN03")), "B", snr=-8, every=6),
        tx(7107000, 1200, m(js8.compound("KE8TST"), js8.compound("@GHOSTNET", "MSG"),
                            *js8.text_frames("NET STARTS AT 0100Z")), snr=-5, every=9),
        tx(7115000, 900, m(js8.directed("W8NET", "@ALLCALL", ""), *js8.text_frames("CHECK INS PLEASE")), snr=-8, every=7),
        tx(7115000, 2100, m(js8.heartbeat("WB9SLO", "EN61")), "E", snr=-18, every=2),
    ]


if __name__ == "__main__":
    for i, p in enumerate(sys.argv[1:] or ["8073"]):
        k = FakeKiwi(demo_band(), int(p), seed=i)
        print("pretend KiwiSDR at", k.address, flush=True)
    threading.Event().wait()
