"""Cursor-on-Target (CoT) output for ATAK, WinTAK and iTAK.

Located reports become ATAK spot-map points (type b-m-p-s-m, the coloured
dots a TAK user drops by hand), so a TAK user sees JS8 traffic without a
plugin. Format follows S2 Underground's JS8-Tactical so both look alike on a
TAK map: name "<TYPE> <CALL> (JS8)", status colour, the report in remarks,
and a circular error (ce) that says how precise the sent location was.

Nothing is sent unless the operator switches it on. Targets:
  mesh    239.2.3.1:6969  ATAK's mesh SA multicast (TTL 1: this network only)
  local   127.0.0.1:4242  a TAK client on this machine with a UDP input
  custom  host:port       another device, or a TAK Server UDP input
"""

from __future__ import annotations

import json
import math
import re
import socket
import threading
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

import geo

SPOT_TYPE = "b-m-p-s-m"
UID_PREFIX = "JS8-Tracker"
UNKNOWN_CE = 9_999_999.0

# ATAK spot-map colours, as the signed ARGB ints ATAK itself writes
RED, YELLOW, GREEN, CYAN, MAGENTA, WHITE = -65536, -256, -16711936, -16711681, -65281, -1

TARGETS = {
    "mesh": ("239.2.3.1", 6969),
    "local": ("127.0.0.1", 4242),
}
RESEND_SECONDS = 600

REPORT_TITLES = {
    "CHECK-IN": "Check-in", "SPOT": "Spot report", "SALUTE": "SALUTE report", "SITREP": "Situation report",
    "POSREP": "Position report", "JAM": "Interference / jamming", "WX": "Weather", "SWX": "Space weather",
}


@dataclass
class Point:
    uid: str
    callsign: str
    lat: float
    lon: float
    ce: float
    time: datetime
    stale: datetime
    argb: int
    remarks: str
    type: str = SPOT_TYPE

    @property
    def signature(self) -> str:
        """Changes when anything a TAK user would see changes."""
        return f"{self.type}|{self.callsign}|{self.lat:.6f}|{self.lon:.6f}|{self.ce:.0f}|{self.argb}|{self.remarks}"


# ---- precision --------------------------------------------------------------

def ce_for(loc_text: Optional[str]) -> float:
    """Circular error in metres implied by how a location was written:
    half the cell diagonal for grids and MGRS, by decimals for lat/lon."""
    t = (loc_text or "").strip().upper()
    loc = geo.parse_location(t)
    if not loc:
        return UNKNOWN_CE
    if loc.kind == "mgrs":
        m = geo.MGRS_RE.match(t)
        digits = len(m.group(5) + m.group(6)) // 2
        cell = 10 ** (5 - min(5, digits))
        return cell * math.sqrt(2) / 2
    if loc.kind == "grid":
        n = len(t)
        d_lat, d_lon = {4: (1.0, 2.0), 6: (1 / 24, 1 / 12)}.get(n, (1 / 240, 1 / 120))
        h = d_lat * 111_320
        w = d_lon * 111_320 * math.cos(math.radians(loc.lat))
        return 0.5 * math.hypot(h, w)
    decimals = [len(x) for x in re.findall(r"\.(\d+)", t)]
    dec = min(decimals) if len(decimals) == 2 else 0
    return {0: 80_000.0, 1: 8_000.0, 2: 800.0, 3: 80.0}.get(dec, 10.0)


def precision_text(ce: float) -> str:
    if ce >= UNKNOWN_CE:
        return "precision unknown"
    return f"±{round(ce / 1000)} km" if ce >= 1000 else f"±{round(ce)} m"


# ---- points -----------------------------------------------------------------

def color_for(report_type: str, fields: dict) -> int:
    status = (fields.get("STATUS") or "").strip().upper()
    if report_type == "CHECK-IN":
        return RED if status.startswith("EMERG") else YELLOW if status.startswith("NEED") \
            else GREEN if status.startswith("GOOD") else CYAN
    if report_type == "SITREP":
        return RED if status.startswith("RED") else YELLOW if status.startswith("AMBER") \
            else GREEN if status.startswith("GREEN") else CYAN
    if report_type in ("SPOT", "SALUTE"):
        return MAGENTA
    if report_type == "JAM":
        return YELLOW
    return CYAN


def _safe_uid(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._/-]", "_", s)


def _human(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%d %b %H:%MZ")


def report_point(r: dict, stale_hours: float) -> Point:
    """A stored tactical report (row dict with fields parsed) as a spot-map point."""
    heard = datetime.fromisoformat(r["timestamp"])
    fields = r.get("fields") or {}
    rtype = r["report_type"]
    sender = r.get("from_call") or "UNKNOWN"
    status = fields.get("STATUS") if rtype in ("CHECK-IN", "SITREP") else None
    # "(JS8)": heard over the radio, not from a TAK user. Anyone can send under any call.
    name = " ".join(x for x in (rtype, sender, f"({status})" if status else None, "(JS8)") if x)
    ce = ce_for(r.get("loc_text"))
    lines = [f"{REPORT_TITLES.get(rtype, rtype)} from {sender}, heard on JS8 {_human(heard)}"
             + (f" on {r['band']}" if r.get("band") else ""),
             "Unverified: heard over the radio. JS8 has no sign-in, so anyone can send under any callsign."]
    lines += [f"{k.title()}: {v}" for k, v in fields.items() if k not in ("LOC", "LOCATION", "GRID", "LATLON")]
    if r.get("loc_source") == "sender":
        lines.append(f"No position in the report; placed at the sender's grid {r.get('loc_text')} ({precision_text(ce)})")
    else:
        lines.append(f"Position as sent: {r.get('loc_text')} ({precision_text(ce)})")
    lines.append(f"Raw: {r.get('raw_text', '')}")
    return Point(
        uid=_safe_uid(f"{UID_PREFIX}.{sender}.{rtype}.{str(r['id'])[:8]}"),
        callsign=name, lat=r["lat"], lon=r["lon"], ce=ce,
        time=heard, stale=heard + timedelta(hours=stale_hours),
        argb=color_for(rtype, fields), remarks="\n".join(lines),
    )


def station_point(call: str, grid: str, heard_iso: str, snr: Optional[int], band: Optional[str],
                  stale_hours: float) -> Optional[Point]:
    ll = geo.grid_to_latlon(grid)
    if not ll:
        return None
    heard = datetime.fromisoformat(heard_iso)
    ce = ce_for(grid)
    snr_txt = f" at {snr:+d} dB" if snr is not None else ""
    band_txt = f" on {band}" if band else ""
    return Point(
        uid=_safe_uid(f"{UID_PREFIX}.station.{call}"),
        callsign=f"{call} (JS8)", lat=ll[0], lon=ll[1], ce=ce,
        time=heard, stale=heard + timedelta(hours=stale_hours), argb=WHITE,
        remarks=(f"JS8 station {call}, last heard {_human(heard)}{band_txt}{snr_txt}.\n"
                 f"Grid {grid}: the dot is the centre of the square ({precision_text(ce)}), "
                 "not the station's exact position."),
    )


def test_point(lat: float, lon: float, now: datetime) -> Point:
    return Point(
        uid=f"{UID_PREFIX}.test", callsign="JS8-Tracker test", lat=lat, lon=lon, ce=UNKNOWN_CE,
        time=now, stale=now + timedelta(minutes=5), argb=CYAN,
        remarks="Test point from JS8-Tracker. If you can see this, TAK is receiving. It disappears after 5 minutes.",
    )


# ---- XML --------------------------------------------------------------------

def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def _num(x: float) -> str:
    s = f"{x:.7f}".rstrip("0")
    return s + "0" if s.endswith(".") else s


def to_xml(p: Point, now: datetime) -> bytes:
    ev = ET.Element("event", {
        "version": "2.0", "uid": p.uid, "type": p.type, "how": "h-g-i-g-o",
        "time": _iso(now), "start": _iso(now), "stale": _iso(p.stale),
    })
    ET.SubElement(ev, "point", {"lat": _num(p.lat), "lon": _num(p.lon), "hae": "9999999.0",
                                "ce": _num(p.ce), "le": "9999999.0"})
    d = ET.SubElement(ev, "detail")
    ET.SubElement(d, "status", {"readiness": "true"})
    ET.SubElement(d, "contact", {"callsign": p.callsign})
    ET.SubElement(d, "color", {"argb": str(p.argb)})
    ET.SubElement(d, "usericon", {"iconsetpath": f"COT_MAPPING_SPOTMAP/{p.type}/{p.argb}"})
    ET.SubElement(d, "precisionlocation", {"altsrc": "???", "geopointsrc": "???"})
    ET.SubElement(d, "remarks").text = p.remarks
    return b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' + ET.tostring(ev, encoding="utf-8")


# ---- config and sending -----------------------------------------------------

DEFAULT_CONFIG = {"enabled": False, "target": "mesh", "host": "", "port": 4242,
                  "stations": False, "stale_hours": 6.0}


def validate_config(cfg: dict) -> dict:
    out = dict(DEFAULT_CONFIG)
    out.update({k: v for k, v in cfg.items() if k in DEFAULT_CONFIG})
    out["enabled"] = bool(out["enabled"])
    out["stations"] = bool(out["stations"])
    if out["target"] not in ("mesh", "local", "custom"):
        raise ValueError("target must be mesh, local or custom")
    try:
        out["port"] = int(out["port"])
        out["stale_hours"] = float(out["stale_hours"])
    except (TypeError, ValueError):
        raise ValueError("port and stale hours must be numbers")
    if not 1 <= out["port"] <= 65535:
        raise ValueError("port must be 1-65535")
    if not 0.25 <= out["stale_hours"] <= 72:
        raise ValueError("stale hours must be between 0.25 and 72")
    out["host"] = str(out["host"] or "").strip()
    if out["target"] == "custom" and not re.fullmatch(r"[A-Za-z0-9.\-:]{1,253}", out["host"]):
        raise ValueError("custom target needs a host name or IP address")
    return out


class CotBridge:
    """Sends points when they appear or change, and again every RESEND_SECONDS
    while not stale, so a TAK client that restarted picks them up."""

    def __init__(self, config_path: Path, send: Optional[Callable[[bytes, tuple[str, int]], None]] = None):
        self.path = Path(config_path)
        self._send = send or self._udp_send
        self._lock = threading.Lock()
        self._last: dict[str, tuple[str, datetime]] = {}
        self.sent_total = 0
        self.last_sent_at: Optional[str] = None
        self.last_error: Optional[str] = None
        self.config = dict(DEFAULT_CONFIG)
        try:
            self.config = validate_config(json.loads(self.path.read_text()))
        except FileNotFoundError:
            pass
        except (ValueError, OSError) as exc:
            self.last_error = f"cot_config.json ignored: {exc}"

    def target(self) -> tuple[str, int]:
        if self.config["target"] == "custom":
            return self.config["host"], self.config["port"]
        return TARGETS[self.config["target"]]

    def set_config(self, cfg: dict) -> dict:
        new = validate_config({**self.config, **cfg})
        with self._lock:
            self.config = new
            self._last.clear()          # send everything again to the (maybe new) target
            self.last_error = None
        self.path.write_text(json.dumps(new, indent=2))
        return new

    def status(self) -> dict:
        host, port = self.target()
        return {**self.config, "address": f"{host}:{port}", "sent_total": self.sent_total,
                "last_sent_at": self.last_sent_at, "last_error": self.last_error,
                "points_live": len(self._last)}

    @staticmethod
    def _udp_send(data: bytes, addr: tuple[str, int]) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            try:
                if ipaddress_is_multicast(addr[0]):
                    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
            except ValueError:
                pass
            s.sendto(data, addr)

    def send_point(self, p: Point, now: datetime) -> bool:
        try:
            self._send(to_xml(p, now), self.target())
        except OSError as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return False
        self.sent_total += 1
        self.last_sent_at = now.isoformat()
        self.last_error = None
        return True

    def tick(self, points: list[Point], now: datetime) -> int:
        """Send what is due. Returns how many were sent."""
        if not self.config["enabled"]:
            return 0
        sent = 0
        with self._lock:
            live = {p.uid for p in points if p.stale > now}
            for uid in list(self._last):
                if uid not in live:
                    del self._last[uid]
            for p in points:
                if p.stale <= now:
                    continue
                prev = self._last.get(p.uid)
                if prev and prev[0] == p.signature and (now - prev[1]).total_seconds() < RESEND_SECONDS:
                    continue
                if not self.send_point(p, now):
                    break                    # network down: try again next tick
                self._last[p.uid] = (p.signature, now)
                sent += 1
        return sent


def ipaddress_is_multicast(host: str) -> bool:
    import ipaddress
    return ipaddress.ip_address(host).is_multicast
