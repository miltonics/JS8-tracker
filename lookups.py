"""Callsign to Maidenhead grid lookups for JS8-tracker.

Online sources: HamQTH (account needed), callook.info (US, no account).
Offline sources: FCC database (setup_fcc_db.py) and Canada database
(setup_canada_db.py). resolve_grid() runs them in that order and reports
which source answered.

This module has no knowledge of the tracker database. The backend decides
what to do with a grid once it has one.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

import requests

GRID_RE = re.compile(r"\b([A-R]{2}\d{2}(?:[A-X]{2})?)\b", re.I)

# HamQTH — same credential file the old bridge used
HAMQTH_CRED_FILE = Path.home() / ".config" / "js8_gt_bridge" / "hamqth.json"
HAMQTH_LOOKUP_TIMEOUT = 6          # seconds per HTTP request
HAMQTH_CACHE_TTL = 7 * 24 * 3600  # 7 days in seconds
HAMQTH_FAIL_TTL  = 3600            # suppress re-lookup of unknown calls for 1 hour

# Offline FCC database (optional) — built by running setup_fcc_db.py
FCC_DB_PATH = Path(__file__).parent / "fcc_offline.db"

# Offline Canadian database (optional) — built by running setup_canada_db.py
CA_DB_PATH = Path(__file__).parent / "ca_offline.db"


# ============================================================
# HamQTH credential loader  (same file as old bridge)
# ============================================================

def load_hamqth_credentials() -> tuple[str, str]:
    """Load from env vars first, then ~/.config/js8_gt_bridge/hamqth.json."""
    env_user = os.environ.get("HAMQTH_USER", "").strip()
    env_pass = os.environ.get("HAMQTH_PASS", "").strip()
    if env_user and env_pass:
        return env_user, env_pass

    if HAMQTH_CRED_FILE.exists():
        try:
            data = json.loads(HAMQTH_CRED_FILE.read_text())
            user = str(data.get("user", "")).strip()
            password = str(data.get("password", "")).strip()
            if user and password:
                return user, password
        except Exception as exc:
            print(f"[js8-tracker] WARNING: could not read HamQTH creds: {exc}", flush=True)

    return "", ""


# ============================================================
# HamQTH XML API client  (ported from old bridge v4)
# ============================================================

class HamQTHClient:
    def __init__(self, user: str, password: str) -> None:
        self.user = user
        self.password = password
        self.session_id: Optional[str] = None
        self.session_expires_at: float = 0.0
        self.http = requests.Session()

    def _ensure_session(self) -> None:
        if not self.user or not self.password:
            raise RuntimeError("HamQTH credentials not configured")
        now = time.time()
        if self.session_id and now < self.session_expires_at - 30:
            return

        r = self.http.get(
            "https://www.hamqth.com/xml.php",
            params={"u": self.user, "p": self.password},
            timeout=HAMQTH_LOOKUP_TIMEOUT,
        )
        r.raise_for_status()
        root = ET.fromstring(r.text)

        sid = None
        err = None
        for el in root.iter():
            tag = el.tag.lower()
            if tag.endswith("session_id"):
                sid = (el.text or "").strip()
            if tag.endswith("error"):
                err = (el.text or "").strip()

        if err:
            raise RuntimeError(f"HamQTH login error: {err}")
        if not sid:
            raise RuntimeError("HamQTH login failed: no session_id returned")

        self.session_id = sid
        self.session_expires_at = now + 3600

    def lookup_grid(self, callsign: str) -> Optional[str]:
        self._ensure_session()
        r = self.http.get(
            "https://www.hamqth.com/xml.php",
            params={"id": self.session_id, "callsign": callsign},
            timeout=HAMQTH_LOOKUP_TIMEOUT,
        )
        r.raise_for_status()
        root = ET.fromstring(r.text)

        grid = None
        err = None
        for el in root.iter():
            tag = el.tag.lower()
            if tag.endswith("grid"):
                grid = (el.text or "").strip()
            if tag.endswith("error"):
                err = (el.text or "").strip()

        if err:
            return None
        if grid and GRID_RE.match(grid):
            return grid.upper()
        return None


# ============================================================
# callook.info fallback lookup (no auth required)
# ============================================================

def callook_lookup_grid(callsign: str) -> Optional[str]:
    """
    Free fallback lookup via callook.info JSON API.
    No authentication needed. US callsigns only.
    Returns grid square or None.
    """
    try:
        r = requests.get(
            f"https://callook.info/{callsign}/json",
            timeout=HAMQTH_LOOKUP_TIMEOUT,
        )
        if r.status_code != 200:
            return None
        data = r.json()
        if data.get("status") != "VALID":
            return None
        grid = (data.get("location") or {}).get("gridsquare", "").strip()
        if grid and GRID_RE.match(grid):
            return grid.upper()
    except Exception:
        pass
    return None


def fcc_lookup_grid(callsign: str) -> Optional[str]:
    """
    Offline FCC database lookup. Returns grid or None.
    Only available if setup_fcc_db.py has been run.
    Covers all US callsigns with active licenses.
    """
    if not FCC_DB_PATH.exists():
        return None
    try:
        con = sqlite3.connect(str(FCC_DB_PATH))
        try:
            row = con.execute(
                "SELECT grid FROM callsigns WHERE callsign = ? AND status = 'A'",
                (callsign.upper(),)
            ).fetchone()
            return row[0] if row and row[0] else None
        finally:
            con.close()
    except Exception:
        return None


def ca_lookup_grid(callsign: str) -> Optional[str]:
    """
    Offline Canadian database lookup. Returns a 4-char grid or None.
    Only available if setup_canada_db.py has been run.
    """
    if not CA_DB_PATH.exists():
        return None
    base = callsign.upper().split("/")[0].strip()
    try:
        con = sqlite3.connect(str(CA_DB_PATH))
        try:
            row = con.execute(
                "SELECT grid FROM callsigns WHERE callsign = ?", (base,)
            ).fetchone()
            return row[0] if row and row[0] else None
        finally:
            con.close()
    except Exception:
        return None


# ============================================================
# Grid cache  (thread-safe, TTL-based)
# ============================================================

class GridCache:
    """
    Stores successful lookups for HAMQTH_CACHE_TTL seconds.
    Stores failed lookups (None) for HAMQTH_FAIL_TTL seconds
    so we don't hammer HamQTH for calls that aren't in the database.
    """
    def __init__(self) -> None:
        self._data: dict[str, tuple[Optional[str], float]] = {}
        self._lock = threading.Lock()

    def get(self, callsign: str) -> tuple[bool, Optional[str]]:
        """Returns (found_in_cache, grid_or_None)."""
        now = time.time()
        key = callsign.upper()
        with self._lock:
            if key in self._data:
                grid, ts = self._data[key]
                ttl = HAMQTH_CACHE_TTL if grid else HAMQTH_FAIL_TTL
                if now - ts < ttl:
                    return True, grid
                del self._data[key]
        return False, None

    def put(self, callsign: str, grid: Optional[str]) -> None:
        with self._lock:
            self._data[callsign.upper()] = (grid, time.time())


# ============================================================
# Lookup chain
# ============================================================

def resolve_grid(callsign: str, hamqth_client: Optional["HamQTHClient"] = None,
                 log=print) -> tuple[Optional[str], Optional[str]]:
    """
    Try each source in order: HamQTH, callook, FCC offline, Canada offline.
    Returns (grid, source_name). Both are None if nothing answered.
    A source that raises is logged and skipped, never fatal.
    """
    sources: list[tuple[str, object]] = []
    if hamqth_client is not None:
        sources.append(("HamQTH", hamqth_client.lookup_grid))
    sources.append(("callook", callook_lookup_grid))
    sources.append(("FCC offline", fcc_lookup_grid))
    sources.append(("Canada offline", ca_lookup_grid))

    for name, fn in sources:
        try:
            grid = fn(callsign)
        except Exception as exc:
            log(f"[js8-tracker] {name} error for {callsign}: {exc}", flush=True)
            continue
        if grid:
            return grid, name
    return None, None
