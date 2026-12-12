"""Read whole messages back out of JS8Call's ALL.TXT log.

ALL.TXT has one line per decoded frame, with the frame flags, so messages
can be put back together with the same FrameAssembler the live feed uses:

    2026-12-10 13:15:56  7.107 MHz  JS8                         <- dial change
    2026-12-10 13:15:30 -3  0.2 1193 A  AW7WJSf4OlN0   1    K9DGY:
    2026-12-10 13:15:45-15  0.1 1193 A  KlytytyIw+KW   0    @GHOSTNET MSG TO:
    2026-12-10 13:14:00  Transmitting 7.107 MHz  JS8:  KE8SWO: K9DGY SNR +02

Fields: UTC, SNR (glued to the time when negative), time offset, audio
offset Hz, speed letter, frame hash, frame flags, text.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, Optional

from parsing import FrameAssembler, freq_to_band_mhz

DEFAULT_PATH = Path(os.path.expanduser("~/.local/share/JS8Call/ALL.TXT"))

FRAME_RE = re.compile(
    r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\s*(-?\d+)\s+-?[\d.]+\s+(\d+) ([A-Z])\s+\S+\s+(\d+)    (.*)$")
DIAL_RE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\s+([\d.]+) MHz\s+JS8\s*$")
TX_RE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\s+Transmitting ([\d.]+) MHz\s+JS8:\s+(.*)$")

# speed letter -> JS8 SPEED value used by FrameAssembler
SPEED = {"A": 0, "B": 1, "C": 2, "E": 4, "I": 8}


@dataclass
class LogMessage:
    timestamp: str          # ISO 8601, UTC
    text: str
    band: Optional[str]
    missing: list[str]
    snr: Optional[int]
    transmitted: bool = False
    raw: str = ""           # transmitted frame text as logged, spacing kept (frames join on it)


def _iso(stamp: str) -> str:
    return datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).isoformat()


def _epoch(stamp: str) -> float:
    return datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()


class _DayFix:
    """JS8Call sometimes writes the last decodes before midnight UTC with the next
    day's date (2026-12-11 23:59:45 logged as 2026-12-12 23:59:45). A line that
    jumps ahead of the line before it by about a day, while one day earlier would
    follow it closely, is moved back a day."""

    def __init__(self):
        self.prev: Optional[datetime] = None

    def __call__(self, stamp: str) -> str:
        try:
            t = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return stamp
        if self.prev is not None and t - self.prev > timedelta(hours=12):
            back = t - timedelta(days=1)
            if timedelta(minutes=-10) <= back - self.prev <= timedelta(minutes=30):
                t = back
                stamp = t.strftime("%Y-%m-%d %H:%M:%S")
        self.prev = t
        return stamp


def iter_messages(path: Path = DEFAULT_PATH, since: Optional[datetime] = None) -> Iterator[LogMessage]:
    """Whole messages from ALL.TXT, oldest first, optionally only after `since`."""
    since_stamp = since.strftime("%Y-%m-%d %H:%M:%S") if since else ""
    asm = FrameAssembler()
    band: Optional[str] = None
    last_stamp = ""
    dayfix = _DayFix()

    def emit(msgs, stamp):
        for m in msgs:
            if m.text:
                yield LogMessage(_iso(stamp), m.text, band, m.missing, m.rx_snr)

    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.rstrip("\n")
            if line[:4].isdigit() and line[4:5] == "-":
                fixed = dayfix(line[:19])
                if fixed != line[:19]:
                    line = fixed + line[19:]
            if line[:19] < since_stamp:
                # still read dial lines before the window, so the band is known
                d = DIAL_RE.match(line)
                if d:
                    band = freq_to_band_mhz(float(d.group(2)))
                continue
            d = DIAL_RE.match(line)
            if d:
                band = freq_to_band_mhz(float(d.group(2)))
                continue
            t = TX_RE.match(line)
            if t:
                yield LogMessage(_iso(t.group(1)), re.sub(r"\s+", " ", t.group(3).replace("♢", "")).strip(),
                                 freq_to_band_mhz(float(t.group(2))), [], None, transmitted=True,
                                 raw=t.group(3).replace("♢", ""))
                continue
            m = FRAME_RE.match(line)
            if not m:
                continue
            stamp, snr, offset, speed, bits, text = m.groups()
            last_stamp = stamp
            yield from emit(asm.push(text, int(bits), int(offset), SPEED.get(speed, 0),
                                     now=_epoch(stamp), snr=int(snr)), stamp)
    if last_stamp:
        yield from emit(asm.expire(now=float("inf")), last_stamp)
