"""Locations written in reports: Maidenhead grids, MGRS, and plain lat/lon.

parse_location() turns the text of a report's location field into a point.
Grids and MGRS cells become the centre of the cell. The UTM maths follows the
standard USGS series (Snyder, "Map Projections: A Working Manual", 1987) on
the WGS84 ellipsoid; it is accurate to well under a metre inside a zone.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Optional

# ---- Maidenhead -------------------------------------------------------------

GRID_RE = re.compile(r"^[A-R]{2}\d{2}(?:[A-X]{2}(?:\d{2})?)?$", re.I)


def grid_to_latlon(grid: str) -> Optional[tuple[float, float]]:
    """Centre of a 4, 6 or 8 character Maidenhead locator."""
    g = (grid or "").strip().upper()
    if not GRID_RE.match(g):
        return None
    lon = (ord(g[0]) - 65) * 20 - 180 + int(g[2]) * 2
    lat = (ord(g[1]) - 65) * 10 - 90 + int(g[3])
    w, h = 2.0, 1.0
    if len(g) >= 6:
        w, h = 2 / 24, 1 / 24
        lon += (ord(g[4]) - 65) * w
        lat += (ord(g[5]) - 65) * h
    if len(g) >= 8:
        w, h = w / 10, h / 10
        lon += int(g[6]) * w
        lat += int(g[7]) * h
    return lat + h / 2, lon + w / 2


def latlon_to_grid(lat: float, lon: float, chars: int = 6) -> str:
    lon = min(max(lon + 180, 0), 359.999999)
    lat = min(max(lat + 90, 0), 179.999999)
    s = chr(65 + int(lon // 20)) + chr(65 + int(lat // 10))
    lon %= 20
    lat %= 10
    s += str(int(lon // 2)) + str(int(lat))
    if chars >= 6:
        lon %= 2
        lat %= 1
        s += chr(65 + int(lon * 12)) + chr(65 + int(lat * 24))
    return s


# ---- UTM (WGS84) ------------------------------------------------------------

_A = 6378137.0
_F = 1 / 298.257223563
_E2 = _F * (2 - _F)
_EP2 = _E2 / (1 - _E2)
_K0 = 0.9996
_M1 = 1 - _E2 / 4 - 3 * _E2**2 / 64 - 5 * _E2**3 / 256
_M2 = 3 * _E2 / 8 + 3 * _E2**2 / 32 + 45 * _E2**3 / 1024
_M3 = 15 * _E2**2 / 256 + 45 * _E2**3 / 1024
_M4 = 35 * _E2**3 / 3072


def _central_meridian(zone: int) -> float:
    return zone * 6 - 183


def latlon_to_utm(lat: float, lon: float, zone: Optional[int] = None) -> tuple[int, float, float]:
    """(zone, easting, northing); northing carries the 10,000 km false northing south of the equator."""
    if zone is None:
        zone = int((lon + 180) // 6) + 1
    phi = math.radians(lat)
    lam = math.radians(lon - _central_meridian(zone))
    n = _A / math.sqrt(1 - _E2 * math.sin(phi) ** 2)
    t = math.tan(phi) ** 2
    c = _EP2 * math.cos(phi) ** 2
    a = lam * math.cos(phi)
    m = _A * (_M1 * phi - _M2 * math.sin(2 * phi) + _M3 * math.sin(4 * phi) - _M4 * math.sin(6 * phi))
    x = _K0 * n * (a + (1 - t + c) * a**3 / 6 + (5 - 18 * t + t * t + 72 * c - 58 * _EP2) * a**5 / 120)
    y = _K0 * (m + n * math.tan(phi) * (
        a * a / 2
        + (5 - t + 9 * c + 4 * c * c) * a**4 / 24
        + (61 - 58 * t + t * t + 600 * c - 330 * _EP2) * a**6 / 720
    ))
    if lat < 0:
        y += 10_000_000
    return zone, x + 500_000, y


def utm_to_latlon(zone: int, easting: float, northing: float, south: bool) -> tuple[float, float]:
    x = easting - 500_000
    y = northing - (10_000_000 if south else 0)
    mu = y / _K0 / (_A * _M1)
    e1 = (1 - math.sqrt(1 - _E2)) / (1 + math.sqrt(1 - _E2))
    phi1 = (mu
            + (3 * e1 / 2 - 27 * e1**3 / 32) * math.sin(2 * mu)
            + (21 * e1**2 / 16 - 55 * e1**4 / 32) * math.sin(4 * mu)
            + (151 * e1**3 / 96) * math.sin(6 * mu)
            + (1097 * e1**4 / 512) * math.sin(8 * mu))
    s1 = math.sin(phi1)
    c1 = _EP2 * math.cos(phi1) ** 2
    t1 = math.tan(phi1) ** 2
    n1 = _A / math.sqrt(1 - _E2 * s1 * s1)
    r1 = _A * (1 - _E2) / (1 - _E2 * s1 * s1) ** 1.5
    d = x / (n1 * _K0)
    phi = phi1 - (n1 * math.tan(phi1) / r1) * (
        d * d / 2
        - (5 + 3 * t1 + 10 * c1 - 4 * c1 * c1 - 9 * _EP2) * d**4 / 24
        + (61 + 90 * t1 + 298 * c1 + 45 * t1 * t1 - 252 * _EP2 - 3 * c1 * c1) * d**6 / 720
    )
    lam = (d
           - (1 + 2 * t1 + c1) * d**3 / 6
           + (5 - 2 * c1 + 28 * t1 - 3 * c1 * c1 + 8 * _EP2 + 24 * t1 * t1) * d**5 / 120
           ) / math.cos(phi1)
    return math.degrees(phi), _central_meridian(zone) + math.degrees(lam)


# ---- MGRS -------------------------------------------------------------------

_BANDS = "CDEFGHJKLMNPQRSTUVWX"          # 8 degrees each from 80S; X runs to 84N
_COL_SETS = ("ABCDEFGH", "JKLMNPQR", "STUVWXYZ")
_ROWS = "ABCDEFGHJKLMNPQRSTUV"
MGRS_RE = re.compile(
    r"^(\d{1,2})\s*([C-HJ-NP-X])\s*([A-HJ-NP-Z])([A-HJ-NP-V])\s*(\d{0,10})\s*(\d{0,5})$", re.I
)


def mgrs_to_latlon(text: str) -> Optional[tuple[float, float]]:
    """Centre of an MGRS cell, e.g. '18S UJ 2348 0648' or '18SUJ23480648'."""
    m = MGRS_RE.match((text or "").strip().upper())
    if not m:
        return None
    zone = int(m.group(1))
    band, col, row = m.group(2), m.group(3), m.group(4)
    if not 1 <= zone <= 60:
        return None
    if m.group(6):
        e_digits, n_digits = m.group(5), m.group(6)
    else:
        both = m.group(5)
        if len(both) % 2:
            return None
        e_digits, n_digits = both[: len(both) // 2], both[len(both) // 2:]
    if len(e_digits) != len(n_digits) or len(e_digits) > 5:
        return None

    col_set = _COL_SETS[(zone - 1) % 3]
    if col not in col_set:
        return None
    e100k = (col_set.index(col) + 1) * 100_000
    row_i = _ROWS.index(row)
    if zone % 2 == 0:
        row_i = (row_i - 5) % 20
    n100k = row_i * 100_000

    digits = len(e_digits)
    cell = 10 ** (5 - digits)                     # cell size in metres
    e = int(e_digits or 0) * cell + cell / 2
    n = int(n_digits or 0) * cell + cell / 2
    easting = e100k + e
    northing = n100k + n

    # The row letters repeat every 2,000 km; the latitude band says which repeat.
    south = band < "N"
    band_south = -80 + 8 * _BANDS.index(band)
    _, _, min_n = latlon_to_utm(band_south, _central_meridian(zone), zone)
    min_n -= 100_000
    while northing < min_n:
        northing += 2_000_000
    lat, lon = utm_to_latlon(zone, easting, northing, south)

    # Letters that name no square of this zone and band (e.g. "3XSU") still
    # project, but to somewhere off the Earth. Allow half a cell of slack for
    # a coarse cell's centre, and 6.5 degrees from the centre line (Norway's and
    # Svalbard's wide zones reach 6).
    slack = cell / 2 / 111_000
    band_north = 84 if band == "X" else band_south + 8
    if not band_south - slack <= lat <= band_north + slack:
        return None
    if abs(lon - _central_meridian(zone)) > 6.5:
        return None
    lon = (lon + 180) % 360 - 180               # zone 1's polar squares cross the date line
    return lat, lon


# ---- Plain lat/lon ----------------------------------------------------------

_LATLON_SIGNED_RE = re.compile(r"^(-?\d{1,2}(?:\.\d+)?)\s*[, ]\s*(-?\d{1,3}(?:\.\d+)?)$")
_LATLON_HEMI_RE = re.compile(r"^(\d{1,2}(?:\.\d+)?)\s*([NS])\s*[, ]?\s*(\d{1,3}(?:\.\d+)?)\s*([EW])$", re.I)


def _latlon(text: str) -> Optional[tuple[float, float]]:
    t = text.strip()
    m = _LATLON_HEMI_RE.match(t)
    if m:
        lat = float(m.group(1)) * (-1 if m.group(2).upper() == "S" else 1)
        lon = float(m.group(3)) * (-1 if m.group(4).upper() == "W" else 1)
    else:
        m = _LATLON_SIGNED_RE.match(t)
        if not m:
            return None
        lat, lon = float(m.group(1)), float(m.group(2))
    if abs(lat) > 90 or abs(lon) > 180:
        return None
    return lat, lon


# ---- Entry point ------------------------------------------------------------

@dataclass
class Location:
    lat: float
    lon: float
    kind: str          # grid | mgrs | latlon
    grid: str          # the grid as sent, or a 6-character locator for the point


def parse_location(text: Optional[str]) -> Optional[Location]:
    """Parse MGRS, a Maidenhead locator, or lat/lon. None if it is none of these."""
    t = (text or "").strip().strip(",;")
    if not t:
        return None
    ll = mgrs_to_latlon(t)
    if ll:
        return Location(ll[0], ll[1], "mgrs", latlon_to_grid(*ll))
    ll = grid_to_latlon(t)
    if ll:
        return Location(ll[0], ll[1], "grid", t.upper())
    ll = _latlon(t)
    if ll:
        return Location(ll[0], ll[1], "latlon", latlon_to_grid(*ll))
    return None
