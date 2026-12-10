"""Solar numbers and a band guide, built to keep working off-grid.

Where the numbers come from, newest observation wins:
  - NOAA SWPC, fetched every 30 minutes when there is internet;
  - #SWX reports another station sent over the air (F: flux, K: K index);
  - numbers typed in by hand;
  - and when all of those are over a day old, today's line of NOAA's
    27-day outlook, saved the last time we were online.

The band guide is a rule of thumb from flux, K and whether the sun is up at
our grid. It is not a prediction; the "heard here" numbers from our own
decodes say what is actually open.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

import geo

FLUX_URL = "https://services.swpc.noaa.gov/json/f107_cm_flux.json"
KP_NOW_URL = "https://services.swpc.noaa.gov/json/planetary_k_index_1m.json"
KP_3H_URL = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json"
OUTLOOK_URL = "https://services.swpc.noaa.gov/text/27-day-outlook.txt"

STALE_HOURS = 24          # older than this, today's outlook line takes over
SFI_RANGE = (50.0, 400.0)
K_RANGE = (0.0, 9.0)


# ---- storage ----------------------------------------------------------------

def init_schema(cur: sqlite3.Cursor) -> None:
    cur.execute("""
        CREATE TABLE IF NOT EXISTS space_weather (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            observed_at TEXT NOT NULL,
            recorded_at TEXT NOT NULL,
            sfi REAL,
            k REAL,
            a REAL,
            source TEXT NOT NULL
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_sw_observed ON space_weather(observed_at DESC)")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS space_weather_outlook (
            date TEXT PRIMARY KEY,
            sfi REAL,
            a REAL,
            kp_max REAL,
            issued TEXT
        )
    """)


def record(cur: sqlite3.Cursor, sfi: Optional[float], k: Optional[float], a: Optional[float],
           source: str, observed_at: datetime) -> None:
    if sfi is not None and not SFI_RANGE[0] <= sfi <= SFI_RANGE[1]:
        raise ValueError(f"solar flux {sfi} is outside {SFI_RANGE[0]:.0f}-{SFI_RANGE[1]:.0f}")
    if k is not None and not K_RANGE[0] <= k <= K_RANGE[1]:
        raise ValueError(f"K index {k} is outside 0-9")
    cur.execute(
        "INSERT INTO space_weather (observed_at, recorded_at, sfi, k, a, source) VALUES (?, ?, ?, ?, ?, ?)",
        (_utc(observed_at).isoformat(), datetime.now(timezone.utc).isoformat(), sfi, k, a, source),
    )


def prune(cur: sqlite3.Cursor, days: int = 60) -> None:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days))
    cur.execute("DELETE FROM space_weather WHERE observed_at < ?", (cutoff.isoformat(),))
    cur.execute("DELETE FROM space_weather_outlook WHERE date < ?", (cutoff.date().isoformat(),))


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _parse_time(s: str) -> datetime:
    return _utc(datetime.fromisoformat(s.replace("Z", "+00:00")))


# ---- NOAA parsing -----------------------------------------------------------

def parse_flux(text: str) -> tuple[float, datetime]:
    rows = [r for r in json.loads(text) if r.get("flux") is not None and r.get("time_tag")]
    newest = max(rows, key=lambda r: r["time_tag"])
    return float(newest["flux"]), _parse_time(newest["time_tag"])


def parse_kp_now(text: str) -> tuple[float, datetime]:
    rows = [r for r in json.loads(text) if r.get("time_tag") and
            (r.get("estimated_kp") is not None or r.get("kp_index") is not None)]
    newest = max(rows, key=lambda r: r["time_tag"])
    k = newest.get("estimated_kp")
    return float(k if k is not None else newest["kp_index"]), _parse_time(newest["time_tag"])


def parse_kp_3h(text: str) -> tuple[Optional[float], Optional[float], datetime]:
    """(Kp, running A index, time) from the 3-hourly product. NOAA has shipped it
    both as a list of objects and as a list of rows with a header row."""
    data = json.loads(text)
    rows: list[dict] = []
    if data and isinstance(data[0], list):
        head = data[0]
        rows = [dict(zip(head, r)) for r in data[1:]]
    else:
        rows = [r for r in data if isinstance(r, dict)]
    rows = [r for r in rows if r.get("time_tag")]
    newest = max(rows, key=lambda r: r["time_tag"])
    kp = newest.get("Kp", newest.get("kp"))
    a = newest.get("a_running")
    return (float(kp) if kp not in (None, "") else None,
            float(a) if a not in (None, "") else None,
            _parse_time(newest["time_tag"].replace(" ", "T")))


_OUTLOOK_LINE = re.compile(r"^(\d{4})\s+([A-Z][a-z]{2})\s+(\d{1,2})\s+(\d+)\s+(\d+)\s+(\d+)\s*$")
_MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}


def parse_outlook(text: str) -> tuple[Optional[str], list[tuple[str, float, float, float]]]:
    """(issued, [(date, flux, A index, largest Kp)]) from 27-day-outlook.txt."""
    issued = None
    m = re.search(r"^:Issued:\s*(.+)$", text, re.M)
    if m:
        issued = m.group(1).strip()
    out = []
    for line in text.splitlines():
        m = _OUTLOOK_LINE.match(line.strip())
        if m and m.group(2) in _MONTHS:
            d = datetime(int(m.group(1)), _MONTHS[m.group(2)], int(m.group(3))).date().isoformat()
            out.append((d, float(m.group(4)), float(m.group(5)), float(m.group(6))))
    return issued, out


def fetch_noaa(cur: sqlite3.Cursor, get: Callable[[str], str]) -> dict:
    """Fetch and store NOAA's numbers. get(url) returns the body or raises.
    Any one feed may fail; the others are still stored."""
    got: dict = {}
    sfi = k = a = None
    observed = None
    try:
        sfi, t = parse_flux(get(FLUX_URL))
        got["sfi"] = sfi
        observed = t
    except Exception as exc:
        got["sfi_error"] = str(exc)
    try:
        k, t = parse_kp_now(get(KP_NOW_URL))
        got["k"] = k
        observed = max(observed, t) if observed else t
    except Exception as exc:
        got["k_error"] = str(exc)
    try:
        kp3, a, t = parse_kp_3h(get(KP_3H_URL))
        got["a"] = a
        if k is None and kp3 is not None:
            k = kp3
            observed = max(observed, t) if observed else t
    except Exception as exc:
        got["a_error"] = str(exc)
    if sfi is not None or k is not None:
        record(cur, sfi, k, a, "noaa", observed or datetime.now(timezone.utc))
    try:
        issued, rows = parse_outlook(get(OUTLOOK_URL))
        for d, f, aa, kp in rows:
            cur.execute(
                "INSERT OR REPLACE INTO space_weather_outlook (date, sfi, a, kp_max, issued) VALUES (?, ?, ?, ?, ?)",
                (d, f, aa, kp, issued),
            )
        got["outlook_days"] = len(rows)
    except Exception as exc:
        got["outlook_error"] = str(exc)
    got["ok"] = sfi is not None or k is not None
    return got


# ---- #SWX over the air ------------------------------------------------------

def dtg_to_time(dtg: str, now: datetime) -> Optional[datetime]:
    """'101800Z' -> the latest moment not after now (+5 min) with that day, hour and minute."""
    m = re.match(r"^(\d{2})(\d{2})(\d{2})Z?$", (dtg or "").strip().upper())
    if not m:
        return None
    d, h, mi = (int(x) for x in m.groups())
    if not 1 <= d <= 31 or h > 23 or mi > 59:
        return None
    y, mo = now.year, now.month
    for _ in range(2):
        try:
            t = datetime(y, mo, d, h, mi, tzinfo=timezone.utc)
            if t <= now + timedelta(minutes=5):
                return t
        except ValueError:
            pass
        mo -= 1
        if mo == 0:
            y, mo = y - 1, 12
    return None


def _num(s) -> Optional[float]:
    m = re.match(r"^\s*(\d+(?:\.\d+)?)", str(s or ""))
    return float(m.group(1)) if m else None


def latest_relayed(cur: sqlite3.Cursor, now: datetime) -> Optional[dict]:
    """The newest #SWX report heard, with sensible numbers."""
    for ts, src, fields_json in cur.execute(
        "SELECT timestamp, from_call, fields_json FROM tactical_reports "
        "WHERE report_type = 'SWX' ORDER BY timestamp DESC LIMIT 20"
    ).fetchall():
        try:
            f = json.loads(fields_json or "{}")
        except ValueError:
            continue
        sfi, k = _num(f.get("SFI")), _num(f.get("K"))
        if sfi is not None and not SFI_RANGE[0] <= sfi <= SFI_RANGE[1]:
            sfi = None
        if k is not None and not K_RANGE[0] <= k <= K_RANGE[1]:
            k = None
        if sfi is None and k is None:
            continue
        heard = _parse_time(ts)
        observed = dtg_to_time(f.get("TIME", ""), now) or heard
        return {"sfi": sfi, "k": k, "a": None, "observed_at": min(observed, heard),
                "source": f"relay:{src or '?'}"}
    return None


# ---- what to show -----------------------------------------------------------

def current(cur: sqlite3.Cursor, now: Optional[datetime] = None) -> dict:
    now = now or datetime.now(timezone.utc)
    cands = []
    row = cur.execute(
        "SELECT observed_at, sfi, k, a, source FROM space_weather ORDER BY observed_at DESC LIMIT 1"
    ).fetchone()
    if row:
        cands.append({"observed_at": _parse_time(row[0]), "sfi": row[1], "k": row[2], "a": row[3],
                      "source": row[4]})
    relayed = latest_relayed(cur, now)
    if relayed:
        cands.append(relayed)
    best = max(cands, key=lambda c: c["observed_at"]) if cands else None
    # Fill a missing number (e.g. a relay with only K) from the newest other source
    if best:
        for c in sorted(cands, key=lambda c: c["observed_at"], reverse=True):
            for key in ("sfi", "k", "a"):
                if best.get(key) is None and c.get(key) is not None:
                    best[key] = c[key]

    if best is None or now - best["observed_at"] > timedelta(hours=STALE_HOURS):
        ol = cur.execute(
            "SELECT sfi, a, kp_max, issued FROM space_weather_outlook WHERE date = ?",
            (now.date().isoformat(),),
        ).fetchone()
        if ol:
            best = {"observed_at": datetime.combine(now.date(), datetime.min.time(), timezone.utc),
                    "sfi": ol[0], "a": ol[1], "k": ol[2], "source": "outlook",
                    "issued": ol[3]}

    if best is None:
        return {"source": "none", "sfi": None, "k": None, "a": None, "observed_at": None,
                "age_minutes": None, "stale": True}
    age = (now - best["observed_at"]).total_seconds() / 60
    out = dict(best)
    out["observed_at"] = best["observed_at"].isoformat()
    out["age_minutes"] = round(age)
    out["stale"] = age > STALE_HOURS * 60
    out["ssn_est"] = round(max(0.0, 1.14 * best["sfi"] - 73.21)) if best.get("sfi") else None
    return out


def outlook(cur: sqlite3.Cursor, now: Optional[datetime] = None, days: int = 7) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    rows = cur.execute(
        "SELECT date, sfi, a, kp_max FROM space_weather_outlook WHERE date >= ? ORDER BY date LIMIT ?",
        (now.date().isoformat(), days),
    ).fetchall()
    return [{"date": d, "sfi": s, "a": a, "kp_max": k} for d, s, a, k in rows]


# ---- the sun at our grid ----------------------------------------------------

def subsolar_point(t: datetime) -> tuple[float, float]:
    """Latitude and longitude where the sun is overhead (low-precision almanac, ~0.01 deg)."""
    t = _utc(t)
    d = (t - datetime(2000, 1, 1, 12, tzinfo=timezone.utc)).total_seconds() / 86400
    g = math.radians((357.529 + 0.98560028 * d) % 360)
    q = (280.459 + 0.98564736 * d) % 360
    lam = math.radians(q + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    eps = math.radians(23.439 - 0.00000036 * d)
    ra = math.degrees(math.atan2(math.cos(eps) * math.sin(lam), math.cos(lam)))
    dec = math.degrees(math.asin(math.sin(eps) * math.sin(lam)))
    gmst = (18.697374558 + 24.06570982441908 * d) % 24
    lon = (ra - gmst * 15 + 540) % 360 - 180
    return dec, lon


def sun_elevation(lat: float, lon: float, t: datetime) -> float:
    slat, slon = subsolar_point(t)
    p, s = math.radians(lat), math.radians(slat)
    c = math.sin(p) * math.sin(s) + math.cos(p) * math.cos(s) * math.cos(math.radians(lon - slon))
    return 90 - math.degrees(math.acos(max(-1.0, min(1.0, c))))


SUNRISE_ELEVATION = -0.833   # upper limb on the horizon, with refraction (almanac convention)


def sun_times(lat: float, lon: float, now: datetime) -> dict:
    """Elevation now, and the next sunrise and sunset (UTC) within 24 h."""
    now = _utc(now).replace(second=0, microsecond=0)
    elev = sun_elevation(lat, lon, now)
    h = SUNRISE_ELEVATION
    out = {"elevation": round(elev, 1), "is_day": elev > h, "next_sunrise": None, "next_sunset": None}
    prev = elev
    for minute in range(1, 24 * 60 + 1):
        t = now + timedelta(minutes=minute)
        e = sun_elevation(lat, lon, t)
        if prev <= h < e and not out["next_sunrise"]:
            out["next_sunrise"] = t.isoformat()
        if prev > h >= e and not out["next_sunset"]:
            out["next_sunset"] = t.isoformat()
        prev = e
        if out["next_sunrise"] and out["next_sunset"]:
            break
    return out


# ---- band guide (rule of thumb) ---------------------------------------------

GUIDE_BANDS = ["160m", "80m", "60m", "40m", "30m", "20m", "17m", "15m", "12m", "10m"]
_LEVELS = ["poor", "fair", "good"]


def _base(band: str, sfi: float, day: bool) -> int:
    def by_sfi(good: float, fair: float) -> int:
        return 2 if sfi >= good else (1 if sfi >= fair else 0)
    if band == "160m":
        return 0 if day else 2
    if band == "80m":
        return 1 if day else 2
    if band in ("60m", "40m"):
        return 2
    if band == "30m":
        return 2 if day else 1
    if band == "20m":
        return 2 if day else by_sfi(130, 90)
    if band in ("17m", "15m"):
        return by_sfi(110, 80) if day else by_sfi(250, 170)
    if band in ("12m", "10m"):
        return by_sfi(150, 110) if day else 0
    return 1


def band_guide(sfi: Optional[float], k: Optional[float]) -> list[dict]:
    """Day and night rating per band. Geomagnetic storms (K 4+) knock the
    higher bands down a step, K 6+ everything a further step."""
    if sfi is None:
        return []
    k = k or 0
    out = []
    for band in GUIDE_BANDS:
        row = {"band": band}
        for label, day in (("day", True), ("night", False)):
            lvl = _base(band, sfi, day)
            if k >= 4 and band in ("20m", "17m", "15m", "12m", "10m"):
                lvl -= 1
            if k >= 6:
                lvl -= 1
            row[label] = _LEVELS[max(0, lvl)]
        out.append(row)
    return out


# ---- what we actually hear --------------------------------------------------

def heard_here(cur: sqlite3.Cursor, my_call: Optional[str], my_grid: Optional[str],
               minutes: int = 60, now: Optional[datetime] = None) -> list[dict]:
    """Per band in the last `minutes`: stations we decoded, best SNR, farthest one."""
    now = now or datetime.now(timezone.utc)
    cutoff = (now - timedelta(minutes=minutes)).isoformat()
    me = geo.grid_to_latlon(my_grid) if my_grid else None
    rows = cur.execute("""
        SELECT e.band, e.source_station, MAX(COALESCE(e.rx_snr, CASE WHEN e.hearing_layer = 'direct' THEN e.snr END)),
               MAX(e.timestamp), s.best_grid
        FROM events e LEFT JOIN stations s ON s.callsign = e.source_station
        WHERE e.timestamp >= ? AND e.band IS NOT NULL AND e.band != '?' AND e.source_station IS NOT NULL
          AND e.source_station != COALESCE(?, '')
        GROUP BY e.band, e.source_station
    """, (cutoff, my_call)).fetchall()
    bands: dict[str, dict] = {}
    for band, call, snr, last, grid in rows:
        b = bands.setdefault(band, {"band": band, "stations": 0, "best_snr": None, "best_snr_call": None,
                                    "farthest_call": None, "farthest_km": None, "last_heard": None})
        b["stations"] += 1
        if snr is not None and (b["best_snr"] is None or snr > b["best_snr"]):
            b["best_snr"], b["best_snr_call"] = snr, call
        if b["last_heard"] is None or last > b["last_heard"]:
            b["last_heard"] = last
        there = geo.grid_to_latlon(grid) if grid else None
        if me and there:
            km = round(_km(me, there))
            if b["farthest_km"] is None or km > b["farthest_km"]:
                b["farthest_km"], b["farthest_call"] = km, call
    order = {b: i for i, b in enumerate(GUIDE_BANDS)}
    return sorted(bands.values(), key=lambda b: order.get(b["band"], 99))


def _km(a: tuple[float, float], b: tuple[float, float]) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(min(1.0, h)))
