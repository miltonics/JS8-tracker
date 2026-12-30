"""Shared state and services for the JS8-tracker backend.

Station config (MYCALL, grid), status counters, the grid lookup queue, event
storage, the two-way JS8Call API link, the TX confirm store, rig/config reads,
the CoT bridge, space weather and ALL.TXT coverage sync.

Other modules reach these as core.NAME (never from-import), so a value that
changes at run time, or that a test patches, is seen everywhere.
"""
from __future__ import annotations

import json
import queue
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

import requests
from fastapi import HTTPException
from pydantic import BaseModel

import db
from db import grid_source_beats
from models import CONF_HIGH, CONF_LOW, CONF_MED, ParsedEvent, utc_now
import cot
import mesh
import sdr
import tx
import nets
import coverage
import watch
import mcforms
import commstat
import alltxt
import spaceweather
from parsing import freq_to_band, GRID_RE, PacketParseResult, TYPE_DECODE
from lookups import GridCache, HamQTHClient, resolve_grid


UDP_HOST = "127.0.0.1"
UDP_PORT = 2237
HTTP_HOST = "127.0.0.1"
HTTP_PORT = 5000
FORWARD_UDP_ENABLED = False
FORWARD_UDP_HOST = "127.0.0.1"
FORWARD_UDP_PORT = 2240
BUILD_TAG = "js8-tracker-0.9.42"


# JS8Call UDP JSON API (port 2239) — richer data, no fragmentation, includes grids
JS8CALL_API_HOST = "127.0.0.1"
JS8CALL_API_PORT = 2239


# ── USER CONFIG ───────────────────────────────────────────
# Your callsign and grid come from the web UI (Settings) or install.sh. Until
# they are set there, the ones given to et-user on an emcommtools laptop are
# used. N0CALL means nobody has set a callsign yet.
MYCALL = "N0CALL"
MY_GRID_OVERRIDE = ""       # empty: look the grid up from the callsign

# Callsign and grid entered in the web UI Settings panel are saved here and
# win over everything above. Delete the file to go back to the defaults.
HERE = Path(__file__).parent
STATION_CONFIG_PATH = HERE / "station_config.json"
ET_STATE_PATH = Path("/etc/hamradio/state")     # emcommtools-mint, written by et-user
CALLSIGN_RE = re.compile(r"^[A-Z0-9]{1,3}[0-9][A-Z0-9]{0,3}[A-Z](/[A-Z0-9]{1,4})?$")


def read_et_state() -> dict:
    """Callsign and grid from emcommtools' state file; nothing else in it is kept."""
    keys = {"CALLSIGN": "callsign", "GRIDSQUARE": "grid"}
    out = {}
    try:
        for line in ET_STATE_PATH.read_text().splitlines():
            key, _, value = line.partition("=")
            if key in keys:
                out[keys[key]] = value.strip().strip("\"'")
    except (OSError, ValueError):
        pass
    return out


def load_station_config() -> None:
    """Apply station_config.json, or else et-user's callsign and grid, over the defaults."""
    global MYCALL, MY_GRID_OVERRIDE
    try:
        data = json.loads(STATION_CONFIG_PATH.read_text())
    except (OSError, ValueError):
        data = read_et_state()
    call = str(data.get("callsign", "")).strip().upper()
    if CALLSIGN_RE.match(call):
        MYCALL = call
    grid = str(data.get("grid", "")).strip()
    if grid == "" or GRID_RE.fullmatch(grid):
        MY_GRID_OVERRIDE = grid


load_station_config()


# ============================================================
# Pydantic response models
# ============================================================
class StatusResponse(BaseModel):
    app_name: str
    build_tag: str
    udp_host: str
    udp_port: int
    http_host: str
    http_port: int
    started_at: str
    total_events: int
    high_confidence: int
    medium_confidence: int
    low_confidence: int
    dropped_lines: int
    ignored_packets: int
    decode_packets: int
    non_decode_packets: int
    parse_errors: int
    empty_decodes: int
    last_event_at: Optional[str]
    last_decode_text: Optional[str]
    last_packet_type: Optional[str]
    lookup_hits: int
    lookup_misses: int
    lookup_errors: int
    lookup_queue_depth: int
    hamqth_configured: bool
    my_call: str
    my_grid: Optional[str]
    last_prune_at: Optional[str]
    last_prune_deleted: int
    js8call_api_connected: bool
    js8call_api_packets: int
    fcc_db_available: bool
    ca_db_available: bool = False
    current_band: Optional[str]
    current_dial_freq_hz: Optional[int]


class EventResponse(BaseModel):
    id: str
    timestamp: str
    raw_text: str
    event_type: str
    source_station: Optional[str]
    target_station: Optional[str]
    group_name: Optional[str]
    snr: Optional[int]
    hearing_layer: str
    confidence: str
    grid_in_text: Optional[str]
    parser_note: Optional[str]
    tactical_type: Optional[str] = None
    priority: str = "normal"
    missing_parts: Optional[str] = None   # "" complete, "start,end" etc. partial, None unknown


class GridRecordResponse(BaseModel):
    grid: str
    source: str
    observed_at: str
    confidence: str


class StationResponse(BaseModel):
    callsign: str
    best_grid: Optional[str]
    best_grid_source: str
    last_heard_at: Optional[str]
    last_snr: Optional[int]
    snr_min: Optional[int]
    snr_max: Optional[int]
    hearing_layer: str
    confidence: str
    event_count: int
    active_groups: list[str]
    is_local: bool
    grid_status: str


class ConnectionResponse(BaseModel):
    source: str
    target: str
    target_type: str
    connection_type: str
    first_seen_at: str
    last_seen_at: str
    count: int
    last_snr: Optional[int]
    weight: float
    hearing_layer: str
    confidence: str


class GroupResponse(BaseModel):
    name: str
    last_activity_at: Optional[str]
    active_station_count: int
    event_count: int
    confidence: str
    members: list[str]  # callsigns active in this group within window


STARTED_AT = datetime.now(timezone.utc).isoformat()
STATUS_LOCK = threading.Lock()
STATUS: dict = {
    "total_events": 0,
    "high_confidence": 0,
    "medium_confidence": 0,
    "low_confidence": 0,
    "dropped_lines": 0,
    "ignored_packets": 0,
    "decode_packets": 0,
    "non_decode_packets": 0,
    "parse_errors": 0,
    "empty_decodes": 0,
    "last_event_at": None,
    "last_decode_text": None,
    "last_packet_type": None,
    "lookup_hits": 0,
    "lookup_misses": 0,
    "lookup_errors": 0,
    "lookup_queue_depth": 0,
    "my_call": "",
    "my_grid": None,
    "last_prune_at": None,
    "last_prune_deleted": 0,
    "js8call_api_connected": False,
    "fcc_db_available": False,
    "ca_db_available": False,
    "js8call_api_packets": 0,
    "current_band": None,
    "current_dial_freq_hz": None,
}


# ============================================================
# Background lookup worker
# ============================================================
_lookup_queue: queue.Queue[str] = queue.Queue(maxsize=500)
_grid_cache = GridCache()
_hamqth_client: Optional[HamQTHClient] = None


def _apply_lookup_grid(callsign: str, grid: str, timestamp: str) -> None:
    """Write a lookup-sourced grid into stations + station_grids."""
    con = db.connect()
    try:
        cur = con.cursor()
        cur.execute("SELECT best_grid, best_grid_source FROM stations WHERE callsign = ?", (callsign,))
        row = cur.fetchone()
        if row is None:
            con.close()
            return  # station disappeared; skip

        current_grid, current_source = row
        current_source = current_source or "unknown"

        # Only write if lookup beats or equals current source
        if current_grid is None or grid_source_beats("lookup", current_source):
            cur.execute("""
                UPDATE stations SET best_grid = ?, best_grid_source = ?, grid_status = 'found'
                WHERE callsign = ?
            """, (grid, "lookup", callsign))

        # Always record in station_grids
        cur.execute("""
            INSERT INTO station_grids (callsign, grid, source, observed_at, confidence)
            VALUES (?, ?, 'lookup', ?, 'medium')
            ON CONFLICT(callsign, grid, source) DO UPDATE SET
                observed_at = excluded.observed_at
        """, (callsign, grid, timestamp))

        con.commit()
        with STATUS_LOCK:
            STATUS["lookup_hits"] += 1
    finally:
        con.close()


def find_own_grid() -> tuple[Optional[str], Optional[str]]:
    """Our own grid: config override first, then HamQTH, callook, FCC and Canada."""
    override = MY_GRID_OVERRIDE.strip()
    if override and GRID_RE.fullmatch(override):
        return override.upper()[:4] + override[4:6].lower(), "config"
    return resolve_grid(MYCALL, _hamqth_client)


def _set_own_grid(grid: str, source: str) -> None:
    with STATUS_LOCK:
        STATUS["my_grid"] = grid
    con = db.connect()
    try:
        con.execute(
            "UPDATE stations SET best_grid = ?, best_grid_source = 'lookup', grid_status = 'found' WHERE callsign = ?",
            (grid, MYCALL),
        )
        con.commit()
    finally:
        con.close()
    print(f"[js8-tracker] own grid: {grid} (from {source})", flush=True)


def _own_grid_worker() -> None:
    """Find our own grid at startup. Retries with backoff until something answers,
    so a slow or unreachable HamQTH never leaves the map without our position."""
    delay = 5
    while True:
        try:
            grid, source = find_own_grid()
            if grid:
                _set_own_grid(grid, source)
                return
            print(f"[js8-tracker] own grid not found yet, retrying in {delay}s", flush=True)
        except Exception as exc:
            print(f"[js8-tracker] own grid lookup failed: {exc}", flush=True)
        time.sleep(delay)
        delay = min(delay * 2, 300)


def apply_station_config(callsign: str, grid: str) -> dict:
    """Change our own callsign and/or grid while running, save it, and refresh the map position."""
    global MYCALL, MY_GRID_OVERRIDE
    call = callsign.strip().upper()
    grid = grid.strip()
    if not CALLSIGN_RE.match(call):
        raise HTTPException(status_code=422, detail=f"'{callsign}' does not look like a callsign")
    if grid and not GRID_RE.fullmatch(grid):
        raise HTTPException(status_code=422, detail=f"'{grid}' is not a valid grid square (example: EN82 or EN82pi)")
    old_call = MYCALL
    MYCALL = call
    MY_GRID_OVERRIDE = grid
    STATION_CONFIG_PATH.write_text(json.dumps({"callsign": call, "grid": grid}, indent=2))
    if old_call != call:
        con = db.connect()
        try:
            con.execute("UPDATE stations SET is_local = 0 WHERE callsign = ?", (old_call,))
            con.commit()
        finally:
            con.close()
    with STATUS_LOCK:
        STATUS["my_call"] = call
        if not grid:
            STATUS["my_grid"] = ""
    _register_local_station()
    if grid:
        _set_own_grid(*find_own_grid())
    else:
        threading.Thread(target=_own_grid_worker, daemon=True, name="own-grid").start()
    return {"callsign": MYCALL, "grid": MY_GRID_OVERRIDE}


def _register_local_station() -> None:
    """Insert own callsign into stations table as local station on startup."""
    now = utc_now()
    con = db.connect()
    try:
        cur = con.cursor()
        cur.execute("SELECT callsign FROM stations WHERE callsign = ?", (MYCALL,))
        if cur.fetchone() is None:
            cur.execute("""
                INSERT INTO stations
                    (callsign, best_grid, best_grid_source, last_heard_at,
                     snr_min, snr_max, last_snr, hearing_layer, confidence,
                     event_count, active_groups, is_local, grid_status)
                VALUES (?, NULL, 'unknown', ?, NULL, NULL, NULL, 'direct', 'high', 0, '', 1, 'pending')
            """, (MYCALL, now))
        else:
            cur.execute("UPDATE stations SET is_local = 1 WHERE callsign = ?", (MYCALL,))
        con.commit()
        print(f"[js8-tracker] registered local station: {MYCALL}", flush=True)
    finally:
        con.close()


def enqueue_lookup(callsign: str) -> None:
    """Queue a callsign for grid lookup if not already cached and queue not full."""
    found, _ = _grid_cache.get(callsign)
    if found:
        return
    try:
        _lookup_queue.put_nowait(callsign)
    except queue.Full:
        pass  # drop silently if queue is full


def store_event(event: ParsedEvent) -> None:
    """Persist an event, then queue grid lookups and update the status counters."""
    db.store_event(event)
    _check_watch(event)

    # Enqueue grid lookups for any station without a transmitted grid
    if event.source_station and not event.grid_in_text:
        enqueue_lookup(event.source_station)
    if event.target_station and not event.grid_in_text:
        enqueue_lookup(event.target_station)

    with STATUS_LOCK:
        STATUS["total_events"] += 1
        if event.confidence == CONF_HIGH:
            STATUS["high_confidence"] += 1
        elif event.confidence == CONF_MED:
            STATUS["medium_confidence"] += 1
        elif event.confidence == CONF_LOW:
            STATUS["low_confidence"] += 1
        STATUS["last_event_at"] = event.timestamp


def _check_watch(event: ParsedEvent) -> None:
    """Watchlist: record hits for a newly stored event (never let it break ingest)."""
    try:
        con = db.connect()
        try:
            hit = watch.check(con.cursor(), event.__dict__, _tx_context()[0], datetime.now(timezone.utc))
            con.commit()
        finally:
            con.close()
        if hit:
            print(f"[js8-tracker] watch: {', '.join(h['value'] for h in hit)} in {event.raw_text[:60]}", flush=True)
    except Exception as exc:
        print(f"[js8-tracker] watch check failed: {exc}", flush=True)


def note_drop() -> None:
    with STATUS_LOCK:
        STATUS["dropped_lines"] += 1


def note_packet(parse_result: PacketParseResult) -> None:
    with STATUS_LOCK:
        if parse_result.packet_type_name:
            STATUS["last_packet_type"] = parse_result.packet_type_name
        if parse_result.parse_error:
            STATUS["parse_errors"] += 1
            STATUS["ignored_packets"] += 1
            return
        if parse_result.packet_type == TYPE_DECODE:
            STATUS["decode_packets"] += 1
            STATUS["last_decode_text"] = parse_result.text
            if not parse_result.text:
                STATUS["empty_decodes"] += 1
        else:
            STATUS["non_decode_packets"] += 1
            STATUS["ignored_packets"] += 1


# The API is two-way: JS8Call (UDP server 127.0.0.1:2239, "Accept UDP requests")
# takes commands sent back to the address its packets come from.
_js8_api_sock = None
_js8_api_lock = threading.Lock()
_js8_api_peer: dict = {"addr": None, "at": None}
JS8_API_STALE_SECONDS = 120


def js8call_link() -> dict:
    with _js8_api_lock:
        addr, at = _js8_api_peer["addr"], _js8_api_peer["at"]
    if addr is None or _js8_api_sock is None:
        return {"state": "never", "age_seconds": None}
    age = time.time() - at
    return {"state": "ok" if age <= JS8_API_STALE_SECONDS else "stale", "age_seconds": round(age)}


def send_js8call(msg_type: str, value: str, params: Optional[dict] = None) -> None:
    """Send one API command to JS8Call. Raises tx.TxError if JS8Call cannot be reached."""
    with _js8_api_lock:
        addr, at = _js8_api_peer["addr"], _js8_api_peer["at"]
    if addr is None or _js8_api_sock is None:
        raise tx.TxError("JS8Call has not been heard on the API yet: is it running with UDP 2239 reporting on?")
    if time.time() - at > JS8_API_STALE_SECONDS:
        raise tx.TxError(f"nothing from JS8Call for {round(time.time() - at)} s: is it still running?")
    msg = {"type": msg_type, "value": value, "params": {"_ID": int(time.time() * 1000), **(params or {})}}
    try:
        _js8_api_sock.sendto(json.dumps(msg).encode("utf-8"), addr)
    except OSError as exc:
        raise tx.TxError(f"could not send to JS8Call: {exc}")


def _report_row_to_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    try:
        d["fields"] = json.loads(d.pop("fields_json", "{}") or "{}")
    except Exception:
        d["fields"] = {}
    return d


# ---- Transmit: report composer (every send confirmed by the operator) ----
tx_pending = tx.PendingStore()


def _tx_context() -> tuple[str, Optional[str], Optional[int], Optional[str]]:
    with STATUS_LOCK:
        return (STATUS.get("my_call") or MYCALL, STATUS.get("my_grid") or None,
                STATUS.get("current_speed"), STATUS.get("current_band"))


def _tx_preview(text: str) -> dict:
    my_call, _, speed, band = _tx_context()
    return {"text": text, "on_air": f"{my_call}: {text}", "estimate": tx.estimate(text, my_call, speed),
            "band": band, "link": js8call_link(), "parses_back": tx.round_trips(text)}


def rig_state() -> dict:
    with STATUS_LOCK:
        dial = STATUS.get("current_dial_freq_hz")
        return {"dial_hz": dial, "offset_hz": STATUS.get("current_offset"), "speed": STATUS.get("current_speed"),
                "band": freq_to_band(dial) if dial else None,
                "speed_name": nets.SPEED_NAMES.get(STATUS.get("current_speed"))}


def _read_rig(wait: float = 2.0) -> dict:
    """Ask JS8Call for dial, offset and speed (read-only) and wait briefly for the answers."""
    asked = time.time()
    try:
        send_js8call("RIG.GET_FREQ", "")
        send_js8call("MODE.GET_SPEED", "")
    except tx.TxError:
        return rig_state()
    while time.time() - asked < wait:
        with STATUS_LOCK:
            done = (STATUS.get("rig_read_at") or 0) >= asked and (STATUS.get("speed_read_at") or 0) >= asked
        if done:
            break
        time.sleep(0.05)
    return rig_state()


# ---- CoT output to ATAK / WinTAK / iTAK (off until switched on) ----
COT_CONFIG_PATH = HERE / "cot_config.json"
COT_TICK_SECONDS = 30
COT_STATION_MINUTES = 60
cot_bridge = cot.CotBridge(COT_CONFIG_PATH)

# Meshtastic board on USB, receive only (mesh.py)
mesh_link = mesh.MeshLink(HERE / "mesh_config.json")

# JS8 heard by online SDRs, receive only (sdr.py)
sdr_link = sdr.SdrLink(HERE / "sdr_config.json", on_station=enqueue_lookup)


def _cot_points(now: datetime) -> list:
    cfg = cot_bridge.config
    stale_h = cfg["stale_hours"]
    since = (now - timedelta(hours=stale_h)).isoformat()
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT * FROM tactical_reports WHERE lat IS NOT NULL AND timestamp >= ? ORDER BY timestamp",
            (since,),
        ).fetchall()
        points = [cot.report_point(_report_row_to_dict(r), stale_h) for r in rows]
        if cfg["stations"]:
            st_since = (now - timedelta(minutes=COT_STATION_MINUTES)).isoformat()
            for r in con.execute(
                "SELECT callsign, best_grid, last_heard_at, last_snr, last_band FROM stations "
                "WHERE best_grid IS NOT NULL AND last_heard_at >= ? AND callsign != ?",
                (st_since, MYCALL),
            ).fetchall():
                p = cot.station_point(r["callsign"], r["best_grid"], r["last_heard_at"], r["last_snr"],
                                      r["last_band"], COT_STATION_MINUTES / 60)
                if p:
                    points.append(p)
    finally:
        con.close()
    return points


# ---- Propagation: solar numbers, band guide, what we hear ----
SPACE_WEATHER_REFRESH_MIN = 30
_sw_last_fetch: dict = {"at": None, "ok": None}


def _http_get_text(url: str) -> str:
    r = requests.get(url, timeout=15, headers={"User-Agent": "js8-tracker"})
    r.raise_for_status()
    return r.text


def refresh_space_weather() -> dict:
    # Download everything before opening a write: a transaction held across
    # slow HTTP calls blocks the decode feed and the ALL.TXT reader.
    bodies: dict = {}
    for url in (spaceweather.FLUX_URL, spaceweather.KP_NOW_URL, spaceweather.KP_3H_URL, spaceweather.OUTLOOK_URL):
        try:
            bodies[url] = _http_get_text(url)
        except Exception as exc:
            bodies[url] = exc

    def get(url: str) -> str:
        b = bodies[url]
        if isinstance(b, Exception):
            raise b
        return b

    con = db.connect()
    try:
        got = spaceweather.fetch_noaa(con.cursor(), get)
        con.commit()
    finally:
        con.close()
    was_ok = _sw_last_fetch["ok"]
    _sw_last_fetch.update(at=datetime.now(timezone.utc).isoformat(), ok=got["ok"])
    if got["ok"] != was_ok:   # log changes only, not every offline retry
        print(f"[js8-tracker] space weather: {'NOAA fetched' if got['ok'] else 'NOAA unreachable, using saved numbers'}",
              flush=True)
    return got


# ---- Reply tracking and coverage, from ALL.TXT (receive-only) ----
COVERAGE_SYNC_S = 60
_coverage_state: dict = {"last": None, "running": False}


def sync_coverage() -> dict:
    my_call = _tx_context()[0]
    _coverage_state["running"] = True
    con = db.connect()
    try:
        r = coverage.sync(con, alltxt.DEFAULT_PATH, my_call)
    except Exception as exc:          # keep the worker alive; report on the API
        r = {"ok": False, "error": str(exc)}
    finally:
        con.close()
        _coverage_state["running"] = False
    r["at"] = datetime.now(timezone.utc).isoformat()
    _coverage_state["last"] = r
    if r.get("full"):
        print(f"[js8-tracker] coverage: read ALL.TXT, {r.get('new_obs')} SNR readings, {r.get('new_sent')} transmissions", flush=True)
    return r


def sync_forms() -> None:
    """MCForms: pick up new forms from DIRECTED.TXT (read only)."""
    try:
        con = db.connect()
        try:
            n = mcforms.sync(con)
        finally:
            con.close()
        if n:
            print(f"[js8-tracker] forms: {n} new", flush=True)
    except Exception as exc:
        print(f"[js8-tracker] forms sync failed: {exc}", flush=True)
    try:
        con = db.connect()
        try:
            n = commstat.sync(con)
        finally:
            con.close()
        if n:
            print(f"[js8-tracker] CommStat: {n} new StatReps, alerts or acks", flush=True)
    except Exception as exc:
        print(f"[js8-tracker] CommStat sync failed: {exc}", flush=True)


# ---- JS8Call's outgoing box and queue (read only) ----------------------------------
# TX.GET_TEXT answers TX.TEXT with the box's text. Asked before every confirm,
# and on every key-up so the tracker can tell its own message from an auto reply.
_js8_box: dict = {"text": None, "at": 0.0, "id": None}
_js8_queue: dict = {"depth": None, "at": 0.0}          # TX.QUEUE_DEPTH (JS8Call 3.0.3+)
_js8_ptt: dict = {"ptt": None, "at": 0.0}              # RIG.PTT_STATUS (3.0.3+)
_js8_free: dict = {"free": None, "bandwidth": None, "low": None, "high": None, "at": 0.0}   # RX.FREE_OFFSETS
_js8_halt: dict = {"at": 0.0}                          # RIG.TX_HALT answered
_ptt_probe: dict = {"id": None, "at": 0.0, "answered": False}
PTT_PROBE_WAIT = 3.0


def note_box_text(text: str, msg_id) -> None:
    """ingest: a TX.TEXT arrived."""
    with _js8_api_lock:
        _js8_box.update(text=text or "", at=time.time(), id=msg_id)


def note_queue_depth(depth) -> None:
    """ingest: TX.QUEUE_DEPTH: messages JS8Call holds besides its box (+1 while transmitting with none queued)."""
    with _js8_api_lock:
        try:
            _js8_queue.update(depth=int(depth), at=time.time())
        except (TypeError, ValueError):
            pass


def note_ptt_status(ptt) -> None:
    with _js8_api_lock:
        _js8_ptt.update(ptt=bool(ptt), at=time.time())


def note_free_offsets(params: dict) -> None:
    """ingest: RX.FREE_OFFSETS: clear stretches of the passband (no decode there in the last 30 s)."""
    free = []
    for seg in params.get("FREE") or []:
        try:
            free.append({"low": int(seg["LOW"]), "high": int(seg["HIGH"])})
        except (KeyError, TypeError, ValueError):
            continue
    with _js8_api_lock:
        _js8_free.update(free=free, bandwidth=params.get("BANDWIDTH"), low=params.get("LOW"),
                         high=params.get("HIGH"), at=time.time())


def note_halt() -> None:
    with _js8_api_lock:
        _js8_halt["at"] = time.time()


def read_js8_state(wait: float = 1.2, free: bool = False) -> Optional[dict]:
    """One read of JS8Call: box text, Auto reply, queue depth, PTT and (optionally)
    free offsets. Fields JS8Call doesn't answer stay None (older JS8Call).
    None when the request can't be sent. Changes nothing in JS8Call."""
    try:
        asked = time.time()
        send_js8call("TX.GET_TEXT", "")
        send_js8call("STATION.GET_CONFIG", "")
        send_js8call("TX.GET_QUEUE_DEPTH", "")
        send_js8call("RIG.GET_PTT", "")
        if free:
            send_js8call("RX.GET_FREE_OFFSETS", "")
    except tx.TxError:
        return None

    def answered():
        return {"box": _js8_box["at"] >= asked, "config": (_js8_api_peer.get("config_at") or 0) >= asked,
                "queue": _js8_queue["at"] >= asked, "ptt": _js8_ptt["at"] >= asked,
                "free": _js8_free["at"] >= asked or not free}
    while time.time() - asked < wait:
        with _js8_api_lock:
            if all(answered().values()):
                break
        time.sleep(0.05)
    with _js8_api_lock:
        a = answered()
        return {"box": _js8_box["text"] if a["box"] else None, "box_read": a["box"],
                "auto_reply": (_js8_api_peer.get("config") or {}).get("AUTO_REPLY") if a["config"] else None,
                "queue": _js8_queue["depth"] if a["queue"] else None,
                "ptt": _js8_ptt["ptt"] if a["ptt"] else None,
                "free": list(_js8_free["free"]) if free and _js8_free["at"] >= asked else None,
                "bandwidth": _js8_free["bandwidth"] if free and _js8_free["at"] >= asked else None,
                "free_range": (_js8_free["low"], _js8_free["high"]) if free and _js8_free["at"] >= asked else None}


def settle_waiting(state: Optional[dict]) -> int:
    """Match our waiting list to what JS8Call says it holds (box + queue). Only when
    JS8Call reported both; returns how many sends stopped counting as waiting."""
    if not state or not state["box_read"] or state["queue"] is None:
        return 0
    held = (1 if (state["box"] or "").strip() else 0) + max(0, state["queue"])
    con = db.connect()
    try:
        n = tx.clear_waiting(con.cursor(), datetime.now(timezone.utc), keep=held)
        con.commit()
    finally:
        con.close()
    return n


def js8_held_text(state: Optional[dict]) -> str:
    if not state or state["queue"] is None:
        return ""
    in_box = bool((state["box"] or "").strip())
    q = state["queue"]
    parts = (["one in its box"] if in_box else []) + ([f"{q} queued behind it" if in_box else f"{q} queued"] if q else [])
    return "JS8Call holds " + (" and ".join(parts) if parts else "nothing") + "."


def js8_halt(wait: float = 1.5) -> dict:
    """RIG.TX_HALT: what pressing Halt in JS8Call does. Stops a transmission and
    clears the box; JS8Call keeps its queue and loads the next message from it.
    Only after the operator confirmed. Returns JS8Call's state afterwards."""
    asked = time.time()
    send_js8call("RIG.TX_HALT", "")
    while time.time() - asked < wait:
        with _js8_api_lock:
            if _js8_halt["at"] >= asked:
                break
        time.sleep(0.05)
    with _js8_api_lock:
        ok = _js8_halt["at"] >= asked
    time.sleep(0.3)                       # let JS8Call load the next queued message, if any
    state = read_js8_state()
    settle_waiting(state)
    con = db.connect()
    try:
        held = tx.waiting(con.cursor(), datetime.now(timezone.utc))
    finally:
        con.close()
    return {"halted": ok, "state": state, "waiting": held, "held_text": js8_held_text(state)}


def read_js8_box(wait: float = 1.0) -> Optional[str]:
    """The text in JS8Call's outgoing box now, or None if JS8Call doesn't answer."""
    asked = time.time()
    send_js8call("TX.GET_TEXT", "")
    while time.time() - asked < wait:
        with _js8_api_lock:
            if _js8_box["at"] >= asked:
                return _js8_box["text"]
        time.sleep(0.05)
    return None


def on_ptt(now_ts: float) -> None:
    """ingest: JS8Call keyed the radio. Ask what's in the box; the answer (or its
    absence after a few seconds) decides which of our sends just went out."""
    probe_id = int(now_ts * 1000) % 1_000_000_000
    with _js8_api_lock:
        _ptt_probe.update(id=probe_id, at=now_ts, answered=False)
    try:
        send_js8call("TX.GET_TEXT", "", {"_ID": probe_id})
    except tx.TxError:
        pass
    t = threading.Timer(PTT_PROBE_WAIT, _ptt_probe_timeout, args=(probe_id,))
    t.daemon = True
    t.start()


def ptt_probe_answer(text: str, msg_id) -> bool:
    """ingest: is this TX.TEXT the answer to the key-up probe? Then credit the send."""
    with _js8_api_lock:
        mine = _ptt_probe["id"] is not None and str(msg_id) == str(_ptt_probe["id"]) and not _ptt_probe["answered"]
        if mine:
            _ptt_probe["answered"] = True
    if mine:
        con = db.connect()
        try:
            tx.mark_keyed(con.cursor(), datetime.now(timezone.utc), text)
            con.commit()
        finally:
            con.close()
    return mine


def _ptt_probe_timeout(probe_id: int) -> None:
    with _js8_api_lock:
        unanswered = _ptt_probe["id"] == probe_id and not _ptt_probe["answered"]
        if unanswered:
            _ptt_probe["answered"] = True
    if unanswered:                       # older JS8Call without TX.GET_TEXT: credit without the text check
        con = db.connect()
        try:
            tx.mark_keyed_unread(con.cursor(), datetime.now(timezone.utc))
            con.commit()
        finally:
            con.close()


def tx_check(text: str, mode: str = "send") -> dict:
    """What JS8Call would do with this message now: read its box, Auto reply, queue
    and free offsets, settle our waiting list against its queue, and list our sends
    still waiting there. Changes nothing in JS8Call."""
    state = read_js8_state(free=True)
    if mode == "send":
        settle_waiting(state)
    now = datetime.now(timezone.utc)
    con = db.connect()
    try:
        held = tx.waiting(con.cursor(), now) if mode == "send" else []
    finally:
        con.close()
    out = {"mode": mode, "box": None, "box_read": False, "box_busy": False, "auto_reply": None,
           "queue": None, "ptt": None, "free": None, "offset": None,
           "waiting": held, "blocked": None, "warnings": [], "can_halt": False}
    if state:
        out.update(box=state["box"], box_read=state["box_read"], auto_reply=state["auto_reply"],
                   queue=state["queue"], ptt=state["ptt"], free=state["free"], can_halt=state["queue"] is not None)
    if held:
        first = held[0]
        out["blocked"] = (f"{len(held)} earlier message{'s are' if len(held) > 1 else ' is'} still waiting in JS8Call "
                          f"(\"{first['text']}\", handed over {first['sent_at'][11:16]}Z) and hasn't gone out. "
                          + (f"{js8_held_text(state)} Wait for it, or Halt: that drops the message in JS8Call's box, "
                             "then JS8Call loads the next one from its queue."
                             if out["can_halt"] else
                             "Wait for it, or press Halt in JS8Call to drop it and then \"I pressed Halt\" here."))
    if state is None:
        return out                       # the send itself will report the link problem
    box = (out["box"] or "").strip()
    if box:
        out["box_busy"] = True
        shown = box if len(box) <= 80 else box[:77] + "..."
        out["warnings"].append(
            f"JS8Call's message box isn't empty: \"{shown}\". Putting this in the box replaces that text."
            if mode == "box" else
            f"JS8Call's message box isn't empty: \"{shown}\". JS8Call holds this message until that text is "
            "sent or cleared, then sends it, which may be much later.")
    elif mode == "send" and out["queue"]:
        out["box_busy"] = True
        out["warnings"].append(f"JS8Call has {out['queue']} message{'s' if out['queue'] > 1 else ''} queued; "
                               "this one goes out after them.")
    if mode == "send" and out["auto_reply"] is False and not tx.keys_by_itself(text):
        out["warnings"].append("Auto reply is off in JS8Call, so it puts this in its box and waits for you "
                               "to press Send there; the radio doesn't key by itself.")
    with STATUS_LOCK:
        offset = STATUS.get("current_offset")
    out["offset"] = offset
    if mode == "send" and out["free"] is not None and offset is not None:
        lo, hi = state["free_range"] or (None, None)
        inside = lo is None or hi is None or lo <= offset <= hi
        clear = any(seg["low"] <= offset <= seg["high"] for seg in out["free"])
        if inside and not clear:
            gaps = ", ".join(f"{seg['low']}–{seg['high']}" for seg in out["free"][:4])
            out["warnings"].append(f"Your offset ({offset} Hz) is close to a station heard in the last 30 s. "
                                   + (f"Clear now: {gaps} Hz." if gaps else "No clear offset in the passband now."))
    if not out["box_read"]:
        out["warnings"].append("JS8Call didn't say what's in its message box; check it's empty before sending.")
    return out


def _read_js8_config(wait: float = 2.0) -> Optional[dict]:
    """Ask JS8Call for its settings (STATION.GET_CONFIG, read only). None if no answer:
    an older JS8Call without this command, or JS8Call not reachable."""
    asked = time.time()
    send_js8call("STATION.GET_CONFIG", "")
    while time.time() - asked < wait:
        with _js8_api_lock:
            if (_js8_api_peer.get("config_at") or 0) >= asked:
                return dict(_js8_api_peer["config"])
        time.sleep(0.05)
    return None
