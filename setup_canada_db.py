#!/usr/bin/env python3
"""
setup_canada_db.py - build an offline Canadian callsign -> grid database for js8-tracker.

Sources (both free):
  1. ISED Canada amateur radio call sign listing (callsign + postal code)
       https://apc-cap.ic.gc.ca/datafiles/amateur_delim.zip
  2. GeoNames Canadian postal code centroids (first 3 chars = FSA -> lat/lon)
       https://download.geonames.org/export/zip/CA.zip
     GeoNames data is licensed CC BY 4.0. Attribution: GeoNames, geonames.org

Only the callsign, postal code FSA and resulting grid are stored. Names and
street addresses from the ISED file are NOT kept.

Precision: an FSA (first 3 characters of a postal code) is a neighbourhood in a
city or a large area in rural Canada. The grid is a 4-character Maidenhead
square, about the same quality as the US ZIP3 lookup.

Usage:
    python3 setup_canada_db.py                 # download and build
    python3 setup_canada_db.py --check         # show stats
    python3 setup_canada_db.py --ised-file amateur_delim.zip --geonames-file CA.zip
                                               # use files you downloaded by hand
"""

import argparse
import csv
import io
import sqlite3
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).parent
DB_PATH = HERE / "ca_offline.db"
CACHE_DIR = HERE / ".ca_cache"

ISED_URL = "https://apc-cap.ic.gc.ca/datafiles/amateur_delim.zip"
GEONAMES_URL = "https://download.geonames.org/export/zip/CA.zip"


def progress(msg):
    print(f"[setup_canada_db] {msg}", flush=True)


def latlon_to_grid4(lat, lon):
    """Lat/lon to a 4-character Maidenhead locator (e.g. FN25)."""
    lon += 180.0
    lat += 90.0
    f_lon = int(lon // 20)
    f_lat = int(lat // 10)
    s_lon = int((lon - f_lon * 20) // 2)
    s_lat = int((lat - f_lat * 10) // 1)
    return f"{chr(65 + f_lon)}{chr(65 + f_lat)}{s_lon}{s_lat}"


def fetch(url, dest, force=False):
    CACHE_DIR.mkdir(exist_ok=True)
    if dest.exists() and not force:
        progress(f"using cached {dest.name}")
        return dest
    progress(f"downloading {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "js8-tracker setup_canada_db"})
    with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
        f.write(r.read())
    return dest


def read_text_from_zip_or_file(path):
    """Return the text of the first .txt/.csv file in a zip, or of a plain file."""
    path = Path(path)
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.lower().endswith((".txt", ".csv"))]
            if not names:
                raise RuntimeError(f"no .txt or .csv inside {path}")
            # prefer the largest text file
            names.sort(key=lambda n: z.getinfo(n).file_size, reverse=True)
            raw = z.read(names[0])
    else:
        raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


def load_fsa_table(geonames_path):
    """Return {FSA: grid4}. Several rows per FSA are averaged."""
    text = read_text_from_zip_or_file(geonames_path)
    sums = {}
    for line in text.splitlines():
        p = line.split("\t")
        # country, postal, place, admin1, code1, admin2, code2, admin3, code3, lat, lon, acc
        if len(p) < 11:
            continue
        fsa = p[1].strip().upper().replace(" ", "")[:3]
        if len(fsa) != 3:
            continue
        try:
            lat, lon = float(p[9]), float(p[10])
        except ValueError:
            continue
        s = sums.setdefault(fsa, [0.0, 0.0, 0])
        s[0] += lat
        s[1] += lon
        s[2] += 1
    return {fsa: latlon_to_grid4(s[0] / s[2], s[1] / s[2]) for fsa, s in sums.items()}


def find_col(header, *wanted):
    """Index of the first header whose lowercase text contains any wanted word."""
    for i, h in enumerate(header):
        hl = h.strip().lower()
        for w in wanted:
            if w in hl:
                return i
    return None


def load_ised(ised_path):
    """Yield (callsign, postal_code) from the ISED file, locating columns by header name."""
    text = read_text_from_zip_or_file(ised_path)
    first = text.splitlines()[0] if text else ""
    delim = ";" if first.count(";") >= first.count(",") else ","
    rows = csv.reader(io.StringIO(text), delimiter=delim)
    header = next(rows)
    i_call = find_col(header, "callsign", "call_sign", "call sign")
    i_post = find_col(header, "postal")
    if i_call is None or i_post is None:
        raise RuntimeError(
            "Could not find callsign / postal code columns in the ISED file.\n"
            f"Header seen: {header}\n"
            "Please paste that header line so the script can be adjusted."
        )
    progress(f"ISED columns: callsign='{header[i_call]}', postal='{header[i_post]}'")
    for r in rows:
        if len(r) <= max(i_call, i_post):
            continue
        yield r[i_call].strip().upper(), r[i_post].strip().upper().replace(" ", "")


def build_db(ised_path, geonames_path):
    progress("reading GeoNames postal centroids")
    fsa_grid = load_fsa_table(geonames_path)
    progress(f"{len(fsa_grid):,} FSAs with a grid")
    if not fsa_grid:
        raise RuntimeError("GeoNames file produced no FSA entries; wrong file?")

    if DB_PATH.exists():
        DB_PATH.unlink()
    con = sqlite3.connect(DB_PATH)
    con.execute("CREATE TABLE callsigns (callsign TEXT PRIMARY KEY, fsa TEXT, grid TEXT)")
    con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")

    total = gridded = 0
    batch = []
    for call, postal in load_ised(ised_path):
        if not call:
            continue
        total += 1
        fsa = postal[:3]
        grid = fsa_grid.get(fsa)
        if grid:
            gridded += 1
        batch.append((call, fsa or None, grid))
        if len(batch) >= 5000:
            con.executemany("INSERT OR REPLACE INTO callsigns VALUES (?,?,?)", batch)
            batch.clear()
    if batch:
        con.executemany("INSERT OR REPLACE INTO callsigns VALUES (?,?,?)", batch)

    con.execute("INSERT INTO meta VALUES ('built', ?)", (time.strftime("%Y-%m-%d %H:%M:%S"),))
    con.execute("INSERT INTO meta VALUES ('attribution', 'Postal centroids: GeoNames, geonames.org, CC BY 4.0')")
    con.commit()
    con.close()
    pct = (100.0 * gridded / total) if total else 0.0
    progress(f"done: {total:,} callsigns, {gridded:,} with a grid ({pct:.0f}%)")
    progress(f"database: {DB_PATH}")


def check_db():
    if not DB_PATH.exists():
        progress("no database yet. Run: python3 setup_canada_db.py")
        return 1
    con = sqlite3.connect(DB_PATH)
    n = con.execute("SELECT COUNT(*) FROM callsigns").fetchone()[0]
    g = con.execute("SELECT COUNT(*) FROM callsigns WHERE grid IS NOT NULL").fetchone()[0]
    built = con.execute("SELECT value FROM meta WHERE key='built'").fetchone()
    progress(f"{n:,} callsigns, {g:,} gridded, built {built[0] if built else '?'}")
    for r in con.execute("SELECT callsign, fsa, grid FROM callsigns LIMIT 5"):
        progress(f"  sample: {r}")
    con.close()
    return 0


def main():
    ap = argparse.ArgumentParser(description="Build the Canadian offline callsign database")
    ap.add_argument("--check", action="store_true", help="show stats only")
    ap.add_argument("--update", action="store_true", help="re-download source files")
    ap.add_argument("--ised-file", help="path to a hand-downloaded ISED zip or text file")
    ap.add_argument("--geonames-file", help="path to a hand-downloaded GeoNames CA.zip")
    a = ap.parse_args()

    if a.check:
        sys.exit(check_db())

    try:
        ised = Path(a.ised_file) if a.ised_file else fetch(ISED_URL, CACHE_DIR / "amateur_delim.zip", a.update)
        geo = Path(a.geonames_file) if a.geonames_file else fetch(GEONAMES_URL, CACHE_DIR / "CA.zip", a.update)
        build_db(ised, geo)
    except Exception as exc:
        progress(f"failed: {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
