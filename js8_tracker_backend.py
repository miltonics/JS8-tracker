from __future__ import annotations

import json
import os
import queue
import re
import sqlite3
import struct
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from enum import Enum
from pathlib import Path
from typing import Optional, Literal

import requests
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import uvicorn

from tactical_parser import extract_tactical
import db
from db import (
    CONNECTION_BASE_WEIGHTS,
    DB_PRUNE_EVENTS_DAYS,
    DB_PRUNE_INTERVAL_HOURS,
    DB_PRUNE_STATIONS_DAYS,
    EVENT_TO_CONNECTION_TYPE,
    grid_source_beats,
    init_db,
    prune_db,
)
from models import (
    CONF_HIGH,
    CONF_LOW,
    CONF_MED,
    CONF_NONE,
    Confidence,
    EventType,
    GridSource,
    HearingLayer,
    ParsedEvent,
    utc_now,
)
from digest_export import format_digest
from relay_finder import Hear, HearingGraph, find_relays
import cot
import tx
import nets
import inbox
import coverage
import hb
import watch
import mcforms
import netlog
import quiet
import tilecache
import health
import backup
import alltxt
import geo
import spaceweather
from parsing import (
    JS8_BAND_MAP,
    canonical_call,
    freq_to_band,
    AssembledMessage,
    FragmentBuffer,
    FrameAssembler,
    GRID_RE,
    PacketParseResult,
    TYPE_DECODE,
    classify_line,
    parse_wsjtx_packet,
)
from lookups import (
    CA_DB_PATH,
    FCC_DB_PATH,
    GridCache,
    HAMQTH_CRED_FILE,
    HamQTHClient,
    callook_lookup_grid,
    ca_lookup_grid,
    fcc_lookup_grid,
    load_hamqth_credentials,
    resolve_grid,
)

# ============================================================
# JS8-tracker backend
#
# User config: set MYCALL near the top of this file.
#
# Features:
# - UDP listener for JS8Call WSJT-X decode stream
# - Event classifier (heartbeat, SNR, directed, group, hearing, etc.)
# - SQLite storage: events, stations, connections, groups
# - HamQTH + callook.info grid lookup with background worker
# - Automatic DB pruning (configurable retention windows)
# - FastAPI REST endpoints + serves browser UI at /
# - CORS enabled for local network access
#
# Versioning: 0.phase.feature.patch — 1.0.0 = first stable release
# ============================================================

UDP_HOST = "127.0.0.1"
UDP_PORT = 2237
HTTP_HOST = "127.0.0.1"
HTTP_PORT = 5000
FORWARD_UDP_ENABLED = False
FORWARD_UDP_HOST = "127.0.0.1"
FORWARD_UDP_PORT = 2240
BUILD_TAG = "js8-tracker-0.9.14"

# Database pruning — old rows are deleted automatically in the background

# JS8Call UDP JSON API (port 2239) — richer data, no fragmentation, includes grids
JS8CALL_API_HOST = "127.0.0.1"
JS8CALL_API_PORT = 2239

# Band mapping — dial frequency (Hz) → band name
# Matches within ±100 kHz of the center frequency





# ── USER CONFIG ───────────────────────────────────────────
# Set your callsign here. This is the only line most users need to change.
MYCALL = "KE8SWO"
# Optional: your own grid, e.g. "EN82" or "EN82pi". Leave empty to look it up.
MY_GRID_OVERRIDE = ""

# Callsign and grid entered in the web UI Settings panel are saved here and
# win over the two lines above. Delete the file to go back to the defaults.
STATION_CONFIG_PATH = Path(__file__).parent / "station_config.json"
CALLSIGN_RE = re.compile(r"^[A-Z0-9]{1,3}[0-9][A-Z0-9]{0,3}[A-Z](/[A-Z0-9]{1,4})?$")


def load_station_config() -> None:
    """Apply station_config.json (if present) over the MYCALL / MY_GRID_OVERRIDE defaults."""
    global MYCALL, MY_GRID_OVERRIDE
    try:
        data = json.loads(STATION_CONFIG_PATH.read_text())
    except (OSError, ValueError):
        return
    call = str(data.get("callsign", "")).strip().upper()
    if CALLSIGN_RE.match(call):
        MYCALL = call
    grid = str(data.get("grid", "")).strip()
    if grid == "" or GRID_RE.fullmatch(grid):
        MY_GRID_OVERRIDE = grid


load_station_config()

# WSJT-X / JS8 UDP constants




# Grid source priority — lower index = higher priority

# Base connection weights by event type


# ============================================================
# Enums + dataclasses
# ============================================================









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


# ============================================================
# App + shared state
# ============================================================

app = FastAPI(title="JS8-tracker")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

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


def _lookup_worker() -> None:
    """Background thread: drains the lookup queue, calls HamQTH then callook fallback."""
    while True:
        callsign = _lookup_queue.get()
        try:
            # Check cache first — may already be resolved by a prior event
            found, grid = _grid_cache.get(callsign)
            if found:
                if grid:
                    _apply_lookup_grid(callsign, grid, utc_now())
                continue

            # HamQTH, callook, FCC offline, Canada offline (see lookups.py)
            grid, source = resolve_grid(callsign, _hamqth_client)
            if grid:
                print(f"[js8-tracker] lookup {callsign} -> {grid} ({source})", flush=True)

            # Store result and update DB
            _grid_cache.put(callsign, grid)
            if grid:
                _apply_lookup_grid(callsign, grid, utc_now())
            else:
                print(f"[js8-tracker] lookup {callsign} -> not found", flush=True)
                with STATUS_LOCK:
                    STATUS["lookup_misses"] += 1
                con2 = db.connect()
                try:
                    con2.execute(
                        "UPDATE stations SET grid_status = 'not_found' "
                        "WHERE callsign = ? AND best_grid IS NULL",
                        (callsign,)
                    )
                    con2.commit()
                finally:
                    con2.close()

        except Exception as exc:
            print(f"[js8-tracker] lookup worker unexpected error: {exc}", flush=True)
        finally:
            _lookup_queue.task_done()

        time.sleep(0.1)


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


# ============================================================
# Database init
# ============================================================



# ============================================================
# Database pruning
# ============================================================



def _prune_worker() -> None:
    """Background thread: run prune_db() at startup and then every DB_PRUNE_INTERVAL_HOURS."""
    # Brief delay so startup messages print first
    time.sleep(5)
    while True:
        try:
            deleted = prune_db()
            ts = utc_now()
            with STATUS_LOCK:
                STATUS["last_prune_at"] = ts
                STATUS["last_prune_deleted"] = deleted
            if deleted:
                print(f"[js8-tracker] prune: removed {deleted} old rows", flush=True)
        except Exception as exc:
            print(f"[js8-tracker] prune error: {exc}", flush=True)
        time.sleep(DB_PRUNE_INTERVAL_HOURS * 3600)


# ============================================================
# Grid priority helper
# ============================================================





# ============================================================
# Event type → connection type mapping
# ============================================================



# ============================================================
# Upsert helpers
# ============================================================







# ============================================================
# Store event + trigger Phase 2 upserts
# ============================================================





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


# ============================================================
# WSJT-X packet parsing (unchanged from Phase 1)
# ============================================================















# ============================================================
# Text parsing / event classifier (unchanged from Phase 1)
# ============================================================













# ============================================================
# CLI event formatter
# ============================================================

def format_cli_event(event: ParsedEvent) -> str:
    parts = [f"[{event.timestamp}] [js8-tracker]"]
    parts.append(f"class={event.event_type}")
    if event.source_station:
        parts.append(f"src={event.source_station}")
    if event.target_station:
        parts.append(f"dst={event.target_station}")
    if event.group_name:
        parts.append(f"group={event.group_name}")
    if event.snr is not None:
        parts.append(f"snr={event.snr:+d}")
    parts.append(f"layer={event.hearing_layer}")
    parts.append(f"conf={event.confidence}")
    if event.grid_in_text:
        parts.append(f"grid={event.grid_in_text}")
    if event.parser_note:
        parts.append(f"note={event.parser_note}")
    parts.append(f"text={event.raw_text}")
    return " ".join(parts)


# ============================================================
# UDP forwarding (optional)
# ============================================================

def maybe_forward_udp(packet: bytes) -> None:
    if not FORWARD_UDP_ENABLED:
        return
    import socket
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.sendto(packet, (FORWARD_UDP_HOST, FORWARD_UDP_PORT))
    finally:
        sock.close()


# ============================================================
# UDP listener
# ============================================================

# ============================================================

# Fragment reassembly
# ============================================================






_frag_buffer = FragmentBuffer()

# Frame-flag assembly from RX.ACTIVITY. While this is fed (JS8Call sends BITS),
# it is the only source of message events: port 2237 and RX.DIRECTED carry the
# same traffic without frame flags, so they stop storing events.
_frame_assembler = FrameAssembler()
_assembler_last_frame_at = 0.0
ASSEMBLER_ACTIVE_SECS = 300


def assembler_active() -> bool:
    return time.time() - _assembler_last_frame_at < ASSEMBLER_ACTIVE_SECS


def _store_assembled(msg: AssembledMessage, dial: Optional[int]) -> None:
    """Classify and store one message put together from frames."""
    if not msg.text:
        return
    event = classify_line(msg.text)
    if event is None:
        note_drop()
        return
    event.missing_parts = msg.missing_parts
    event.rx_snr = msg.rx_snr
    event.offset_hz = round(msg.offset) if msg.offset is not None else None
    if "start" in msg.missing:
        # The routing header was in the lost first frame, so any callsign the
        # classifier picked out of the middle of the text is a guess.
        event.source_station = None
        event.target_station = None
        event.confidence = CONF_LOW
    if msg.missing:
        note = f"incomplete: missing {', '.join(msg.missing)} ({msg.frames} frame{'s' if msg.frames != 1 else ''})"
        event.parser_note = f"{event.parser_note}; {note}" if event.parser_note else note
    if dial:
        event.dial_freq_hz = dial
        event.band = freq_to_band(dial)
    store_event(event)
    print(f"[js8-tracker] assembled: {format_cli_event(event)}", flush=True)


def _assembler_expiry_worker() -> None:
    """Flush messages whose next frame never arrived."""
    while True:
        time.sleep(2)
        try:
            for msg in _frame_assembler.expire():
                with STATUS_LOCK:
                    dial = STATUS.get("current_dial_freq_hz")
                _store_assembled(msg, dial)
        except Exception as exc:
            print(f"[js8-tracker] assembler expiry error: {exc}", flush=True)


# ============================================================
# JS8Call UDP JSON API listener (port 2239)
# ============================================================

def _apply_spot_grid(callsign: str, grid: str) -> None:
    """Apply a grid from RX.SPOT directly — highest confidence, transmitted source."""
    grid = grid.strip().upper()
    if not grid or not GRID_RE.match(grid):
        return
    now = utc_now()
    con = db.connect()
    try:
        cur = con.cursor()
        cur.execute("SELECT best_grid, best_grid_source FROM stations WHERE callsign = ?", (callsign,))
        row = cur.fetchone()
        if row is None:
            return  # station not yet in DB — will be added when event arrives
        current_grid, current_source = row
        current_source = current_source or "unknown"
        # Transmitted grid always wins
        cur.execute("""
            UPDATE stations
            SET best_grid = ?, best_grid_source = 'transmitted', grid_status = 'found'
            WHERE callsign = ?
        """, (grid, callsign))
        cur.execute("""
            INSERT INTO station_grids (callsign, grid, source, observed_at, confidence)
            VALUES (?, ?, 'transmitted', ?, 'high')
            ON CONFLICT(callsign, grid, source) DO UPDATE SET observed_at = excluded.observed_at
        """, (callsign, grid, now))
        con.commit()
        # Also cache so lookup worker skips it
        _grid_cache.put(callsign, grid)
    finally:
        con.close()


def _handle_js8call_api_packet(data: dict) -> None:
    """Process one parsed JSON packet from the JS8Call UDP API."""
    ptype = data.get("type", "")
    params = data.get("params", {})
    value = data.get("value", "")

    if ptype == "RX.SPOT":
        # Free grid data — apply immediately
        call = params.get("CALL", "").strip().upper()
        grid = params.get("GRID", "").strip()
        if call and grid:
            _apply_spot_grid(call, grid)
            _grid_cache.put(call, grid.upper())

    elif ptype in ("RX.DIRECTED", "RX.ACTIVITY"):
        # Use the value field — it's the full reassembled message text
        # Strip the JS8Call ♢ suffix and trailing whitespace
        text = value.replace("♢", "").strip()
        if not text:
            return

        if ptype == "RX.ACTIVITY" and isinstance(params.get("BITS"), int):
            global _assembler_last_frame_at
            _assembler_last_frame_at = time.time()
            utc_ms = params.get("UTC")
            now = utc_ms / 1000.0 if isinstance(utc_ms, (int, float)) else None
            for msg in _frame_assembler.push(
                value, params["BITS"], int(params.get("OFFSET") or 0),
                params.get("SPEED"), now=now, snr=params.get("SNR"),
            ):
                _store_assembled(msg, params.get("DIAL"))
            return

        # For RX.DIRECTED we also have pre-parsed FROM/TO/GRID
        if ptype == "RX.DIRECTED":
            from_call = params.get("FROM", "").strip().upper()
            grid = params.get("GRID", "").strip()
            if from_call and grid:
                _apply_spot_grid(from_call, grid)
            if assembler_active():
                return  # the same message is stored from its RX.ACTIVITY frames
            # The value text leaves out the sender; put it back for the classifier.
            if from_call and not text.upper().startswith(f"{from_call}:"):
                text = f"{from_call}: {text}"

        # Push through existing fragment buffer and classifier
        # RX.DIRECTED is already reassembled by JS8Call, so push directly
        completed = _frag_buffer.push(text) if ptype == "RX.ACTIVITY" else text
        if completed is None:
            return

        event = classify_line(completed)
        if event is None:
            return
        if ptype == "RX.DIRECTED" and isinstance(params.get("SNR"), (int, float)):
            event.rx_snr = int(params["SNR"])
        # Attach frequency data from this packet
        dial = params.get("DIAL")
        if dial:
            event.dial_freq_hz = dial
            event.band = freq_to_band(dial)
        # Avoid double-storing events we already got from port 2237
        # Use a short dedup cache keyed on (source, target, type, minute)
        dedup_key = (
            event.source_station, event.target_station,
            event.event_type,
            event.timestamp[:16]  # minute-level dedup
        )
        if dedup_key in _api_dedup_cache:
            return
        _api_dedup_cache.add(dedup_key)
        if len(_api_dedup_cache) > 2000:
            _api_dedup_cache.clear()

        store_event(event)
        print(f"[js8-tracker] api {ptype}: {format_cli_event(event)}", flush=True)

    elif ptype == "RIG.FREQ":
        # Answer to RIG.GET_FREQ (also sent by JS8Call when the dial changes)
        with STATUS_LOCK:
            if params.get("DIAL"):
                STATUS["current_dial_freq_hz"] = params["DIAL"]
                STATUS["current_band"] = freq_to_band(params["DIAL"])
            if params.get("OFFSET") is not None:
                STATUS["current_offset"] = params["OFFSET"]
            STATUS["rig_read_at"] = time.time()

    elif ptype == "MODE.SPEED":
        if params.get("SPEED") is not None:
            with STATUS_LOCK:
                STATUS["current_speed"] = params["SPEED"]
                STATUS["speed_read_at"] = time.time()

    elif ptype in ("STATION.CONFIG", "STATION.SET_AUTO_REPLY", "STATION.SET_JS8HB", "STATION.SET_HBACK",
                   "STATION.SET_HB_TIMER"):
        # GET_CONFIG answer, or a setter echoing the new state (quiet mode)
        with _js8_api_lock:
            cfg = dict(_js8_api_peer.get("config") or {})
            cfg.update({k: v for k, v in params.items() if k != "_ID"})
            _js8_api_peer["config"] = cfg
            if ptype == "STATION.CONFIG":
                _js8_api_peer["config_at"] = time.time()

    elif ptype == "STATION.CALLSIGN":
        # Answer to our STATION.GET_CALLSIGN link probe
        with _js8_api_lock:
            _js8_api_peer["probe_reply"] = (time.time(), value)

    elif ptype == "STATION.STATUS":
        # Track selected station and current frequency
        selected = params.get("SELECTED", "").strip()
        dial = params.get("DIAL")
        if params.get("SPEED") is not None:
            with STATUS_LOCK:
                STATUS["current_speed"] = params.get("SPEED")
        if params.get("OFFSET") is not None:
            with STATUS_LOCK:
                STATUS["current_offset"] = params.get("OFFSET")
        if selected:
            with STATUS_LOCK:
                STATUS["_selected_station"] = selected
        if dial:
            band = freq_to_band(dial)
            with STATUS_LOCK:
                STATUS["current_dial_freq_hz"] = dial
                STATUS["current_band"] = band

    elif ptype == "RIG.PTT":
        ptt_on = params.get("PTT", False)
        if ptt_on:
            _con = db.connect()
            try:
                tx.mark_keyed(_con.cursor(), datetime.now(timezone.utc))
                _con.commit()
            finally:
                _con.close()
            with STATUS_LOCK:
                selected = STATUS.get("_selected_station", "")
            if selected and selected != MYCALL:
                # We're transmitting to `selected` — create outbound connection
                now = utc_now()
                synthetic = ParsedEvent(
                    id=str(uuid.uuid4()),
                    timestamp=now,
                    raw_text=f"{MYCALL}: {selected} TX",
                    event_type=EventType.DIRECTED_CALL.value,
                    source_station=MYCALL,
                    target_station=selected if not selected.startswith("@") else None,
                    group_name=selected if selected.startswith("@") else None,
                    snr=None,
                    hearing_layer="direct",
                    confidence="medium",
                    grid_in_text=None,
                    parser_note="outbound TX via JS8Call API",
                )
                store_event(synthetic)
                print(f"[js8-tracker] TX -> {selected}", flush=True)


# Optional raw-packet log for debugging reassembly. Set JS8T_RAW_LOG to a file
# path to record every JS8Call API packet and every port-2237 decode as JSON lines.
RAW_LOG_PATH = os.environ.get("JS8T_RAW_LOG", "").strip()
_raw_log_lock = threading.Lock()


def raw_log(source: str, payload) -> None:
    if not RAW_LOG_PATH:
        return
    line = json.dumps({"t": utc_now(), "src": source, "data": payload}, ensure_ascii=False)
    with _raw_log_lock:
        try:
            with open(RAW_LOG_PATH, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


# Dedup cache for API events (avoid double-storing from both ports)
_api_dedup_cache: set = set()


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
    msg = {"type": msg_type, "value": value, "params": {**(params or {}), "_ID": int(time.time() * 1000)}}
    try:
        _js8_api_sock.sendto(json.dumps(msg).encode("utf-8"), addr)
    except OSError as exc:
        raise tx.TxError(f"could not send to JS8Call: {exc}")


def js8call_api_listener() -> None:
    """Listen on JS8Call UDP JSON API (port 2239)."""
    import socket as _socket
    sock = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
    sock.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
    try:
        sock.bind((JS8CALL_API_HOST, JS8CALL_API_PORT))
        print(f"[js8-tracker] JS8Call API listening on {JS8CALL_API_HOST}:{JS8CALL_API_PORT}", flush=True)
        with STATUS_LOCK:
            STATUS["js8call_api_connected"] = True
    except OSError as e:
        print(f"[js8-tracker] WARNING: could not bind JS8Call API port {JS8CALL_API_PORT}: {e}", flush=True)
        print(f"[js8-tracker]   Grid lookups and TX detection disabled from API.", flush=True)
        return

    global _js8_api_sock
    _js8_api_sock = sock
    while True:
        try:
            data, addr = sock.recvfrom(65535)
            with _js8_api_lock:
                _js8_api_peer.update(addr=addr, at=time.time())
            with STATUS_LOCK:
                STATUS["js8call_api_packets"] += 1
            try:
                packet = json.loads(data.decode("utf-8"))
                raw_log("api", packet)
                _handle_js8call_api_packet(packet)
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass
        except Exception as exc:
            print(f"[js8-tracker] JS8Call API error: {exc}", flush=True)


def udp_listener() -> None:
    import socket
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((UDP_HOST, UDP_PORT))
    print(f"[js8-tracker] UDP listening on {UDP_HOST}:{UDP_PORT}", flush=True)

    while True:
        packet, _addr = sock.recvfrom(65535)
        maybe_forward_udp(packet)

        parse_result = parse_wsjtx_packet(packet)
        note_packet(parse_result)
        if RAW_LOG_PATH and parse_result.text:
            raw_log("2237", {"type": parse_result.packet_type_name, "text": parse_result.text})

        if not parse_result.text:
            # No text in this packet — could mean end of a fragment sequence.
            # Flush buffer on a short timeout naturally; nothing to do here.
            continue

        raw = parse_result.text

        if assembler_active():
            # Messages come from the JS8Call API frames instead (see _frame_assembler).
            continue

        # Push through fragment reassembler
        completed = _frag_buffer.push(raw)
        if completed is None:
            # Fragment buffered, waiting for more
            print(f"[js8-tracker] fragment buffered: {raw!r}", flush=True)
            continue

        # We have a completed (possibly reassembled) message
        if completed != raw:
            print(f"[js8-tracker] reassembled: {completed!r}", flush=True)
        else:
            print(f"[js8-tracker] decode text={completed!r}", flush=True)

        event = classify_line(completed)
        if event is None:
            note_drop()
            continue

        store_event(event)
        print(format_cli_event(event), flush=True)


# ============================================================
# API routes — Phase 1 (unchanged)
# ============================================================

@app.get("/api/status", response_model=StatusResponse)
def api_status() -> StatusResponse:
    with STATUS_LOCK:
        snapshot = dict(STATUS)
    snapshot["lookup_queue_depth"] = _lookup_queue.qsize()
    return StatusResponse(
        app_name="JS8-tracker",
        build_tag=BUILD_TAG,
        udp_host=UDP_HOST,
        udp_port=UDP_PORT,
        http_host=HTTP_HOST,
        http_port=HTTP_PORT,
        started_at=STARTED_AT,
        total_events=snapshot["total_events"],
        high_confidence=snapshot["high_confidence"],
        medium_confidence=snapshot["medium_confidence"],
        low_confidence=snapshot["low_confidence"],
        dropped_lines=snapshot["dropped_lines"],
        ignored_packets=snapshot["ignored_packets"],
        decode_packets=snapshot["decode_packets"],
        non_decode_packets=snapshot["non_decode_packets"],
        parse_errors=snapshot["parse_errors"],
        empty_decodes=snapshot["empty_decodes"],
        last_event_at=snapshot["last_event_at"],
        last_decode_text=snapshot["last_decode_text"],
        last_packet_type=snapshot["last_packet_type"],
        lookup_hits=snapshot["lookup_hits"],
        lookup_misses=snapshot["lookup_misses"],
        lookup_errors=snapshot["lookup_errors"],
        lookup_queue_depth=snapshot["lookup_queue_depth"],
        hamqth_configured=(_hamqth_client is not None),
        my_call=snapshot["my_call"] or MYCALL,
        my_grid=snapshot["my_grid"],
        last_prune_at=snapshot["last_prune_at"],
        last_prune_deleted=snapshot["last_prune_deleted"],
        js8call_api_connected=snapshot["js8call_api_connected"],
        fcc_db_available=FCC_DB_PATH.exists(),
        ca_db_available=CA_DB_PATH.exists(),
        js8call_api_packets=snapshot["js8call_api_packets"],
        current_band=snapshot["current_band"],
        current_dial_freq_hz=snapshot["current_dial_freq_hz"],
    )


def _event_row_to_response(row: sqlite3.Row) -> EventResponse:
    d = dict(row)
    d["priority"] = d.get("priority") or "normal"
    return EventResponse(**d)


@app.get("/api/events", response_model=list[EventResponse])
def api_events(
    limit: int = Query(default=100, ge=1, le=1000),
    confidence: Optional[str] = Query(default=None),
    minutes: Optional[int] = Query(default=None),
    types: Optional[str] = Query(default=None),
    band: Optional[str] = Query(default=None),
) -> list[EventResponse]:
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        cur = con.cursor()
        clauses: list[str] = []
        params: list = []

        if confidence:
            allowed = [c.strip().lower() for c in confidence.split(",") if c.strip()]
            placeholders = ",".join("?" for _ in allowed)
            clauses.append(f"confidence IN ({placeholders})")
            params.extend(allowed)

        if minutes:
            cutoff = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
            clauses.append("timestamp >= ?")
            params.append(cutoff)

        if types:
            allowed_types = [t.strip().lower() for t in types.split(",") if t.strip()]
            placeholders = ",".join("?" for _ in allowed_types)
            clauses.append(f"event_type IN ({placeholders})")
            params.extend(allowed_types)

        if band:
            clauses.append("(band = ? OR band IS NULL)")
            params.append(band)

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(limit)
        cur.execute(f"SELECT * FROM events {where} ORDER BY timestamp DESC LIMIT ?", params)
        rows = cur.fetchall()
    finally:
        con.close()
    return [_event_row_to_response(row) for row in rows]


# ============================================================
# API routes — Phase 2 (new)
# ============================================================

@app.get("/api/stations", response_model=list[StationResponse])
def api_stations(
    confidence: Optional[str] = Query(default=None),
    hearing: Optional[str] = Query(default=None),
    active_only: bool = Query(default=False),
    minutes: Optional[int] = Query(default=None),
    band: Optional[str] = Query(default=None),
) -> list[StationResponse]:
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        cur = con.cursor()
        clauses: list[str] = []
        params: list = []

        if confidence:
            allowed = [c.strip().lower() for c in confidence.split(",") if c.strip()]
            placeholders = ",".join("?" for _ in allowed)
            clauses.append(f"confidence IN ({placeholders})")
            params.extend(allowed)

        if hearing:
            allowed = [h.strip().lower() for h in hearing.split(",") if h.strip()]
            placeholders = ",".join("?" for _ in allowed)
            clauses.append(f"hearing_layer IN ({placeholders})")
            params.extend(allowed)

        if active_only or minutes:
            mins = minutes or 30
            cutoff = (datetime.now(timezone.utc) - timedelta(minutes=mins)).isoformat()
            clauses.append("last_heard_at >= ?")
            params.append(cutoff)

        if band:
            clauses.append("(last_band = ? OR last_band IS NULL)")
            params.append(band)

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        cur.execute(f"SELECT * FROM stations {where} ORDER BY last_heard_at DESC", params)
        rows = cur.fetchall()
    finally:
        con.close()

    result = []
    for row in rows:
        d = dict(row)
        active_groups = [g for g in d.get("active_groups", "").split(",") if g]
        result.append(StationResponse(
            callsign=d["callsign"],
            best_grid=d["best_grid"],
            best_grid_source=d["best_grid_source"] or "unknown",
            last_heard_at=d["last_heard_at"],
            last_snr=d["last_snr"],
            snr_min=d["snr_min"],
            snr_max=d["snr_max"],
            hearing_layer=d["hearing_layer"],
            confidence=d["confidence"],
            event_count=d["event_count"],
            active_groups=active_groups,
            is_local=bool(d["is_local"]),
            grid_status=d.get("grid_status") or "pending",
            last_band=d.get("last_band"),
            last_dial_freq_hz=d.get("last_dial_freq_hz"),
        ))
    return result


@app.get("/api/connections", response_model=list[ConnectionResponse])
def api_connections(
    confidence: Optional[str] = Query(default=None),
    types: Optional[str] = Query(default=None),
    minutes: Optional[int] = Query(default=None),
    min_weight: Optional[float] = Query(default=None),
) -> list[ConnectionResponse]:
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        cur = con.cursor()
        clauses: list[str] = []
        params: list = []

        if confidence:
            allowed = [c.strip().lower() for c in confidence.split(",") if c.strip()]
            placeholders = ",".join("?" for _ in allowed)
            clauses.append(f"confidence IN ({placeholders})")
            params.extend(allowed)

        if types:
            allowed_types = [t.strip().lower() for t in types.split(",") if t.strip()]
            placeholders = ",".join("?" for _ in allowed_types)
            clauses.append(f"connection_type IN ({placeholders})")
            params.extend(allowed_types)

        if minutes:
            cutoff = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
            clauses.append("last_seen_at >= ?")
            params.append(cutoff)

        if min_weight is not None:
            clauses.append("weight >= ?")
            params.append(min_weight)

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        cur.execute(
            f"SELECT * FROM connections {where} ORDER BY last_seen_at DESC",
            params,
        )
        rows = cur.fetchall()
    finally:
        con.close()

    return [ConnectionResponse(**dict(row)) for row in rows]


@app.get("/api/groups", response_model=list[GroupResponse])
def api_groups(
    minutes: Optional[int] = Query(default=None),
) -> list[GroupResponse]:
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        cur = con.cursor()
        if minutes:
            cutoff = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
            cur.execute(
                "SELECT * FROM groups WHERE last_activity_at >= ? ORDER BY last_activity_at DESC",
                (cutoff,),
            )
        else:
            cur.execute("SELECT * FROM groups ORDER BY last_activity_at DESC")
        rows = cur.fetchall()

        # Fetch members for each group
        result = []
        member_cutoff = (datetime.now(timezone.utc) - timedelta(minutes=minutes or 90)).isoformat()
        for row in rows:
            d = dict(row)
            cur.execute("""
                SELECT DISTINCT source_station FROM events
                WHERE group_name = ?
                  AND source_station IS NOT NULL
                  AND timestamp >= ?
                ORDER BY timestamp DESC
            """, (d["name"], member_cutoff))
            members = [r[0] for r in cur.fetchall()]
            result.append(GroupResponse(
                name=d["name"],
                last_activity_at=d["last_activity_at"],
                active_station_count=d["active_station_count"],
                event_count=d["event_count"],
                confidence=d["confidence"],
                members=members,
            ))
    finally:
        con.close()
    return result


@app.get("/api/groups/{name}/events", response_model=list[EventResponse])
def api_group_events(
    name: str,
    limit: int = Query(default=50, ge=1, le=500),
    minutes: Optional[int] = Query(default=None),
) -> list[EventResponse]:
    """Recent events for a specific group."""
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        cur = con.cursor()
        clauses = ["group_name = ?"]
        params: list = [name]
        if minutes:
            cutoff = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
            clauses.append("timestamp >= ?")
            params.append(cutoff)
        where = "WHERE " + " AND ".join(clauses)
        params.append(limit)
        cur.execute(
            f"SELECT * FROM events {where} ORDER BY timestamp DESC LIMIT ?",
            params,
        )
        rows = cur.fetchall()
    finally:
        con.close()
    return [_event_row_to_response(row) for row in rows]


@app.get("/api/stations/{callsign}/detail")
def api_station_detail(
    callsign: str,
    minutes: Optional[int] = Query(default=None),
) -> dict:
    """Full detail for a single station: events, connections, all grids."""
    callsign = callsign.upper()
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        cur = con.cursor()

        # Station record
        cur.execute("SELECT * FROM stations WHERE callsign = ?", (callsign,))
        row = cur.fetchone()
        if row is None:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail="Station not found")
        station = dict(row)
        station["active_groups"] = [g for g in (station.get("active_groups") or "").split(",") if g]

        # All known grids
        cur.execute("""
            SELECT grid, source, observed_at, confidence
            FROM station_grids WHERE callsign = ?
            ORDER BY observed_at DESC
        """, (callsign,))
        grids = [dict(r) for r in cur.fetchall()]

        # Recent events involving this station
        cutoff_clause = ""
        params_evt: list = [callsign, callsign]
        if minutes:
            cutoff = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
            cutoff_clause = "AND timestamp >= ?"
            params_evt.append(cutoff)
        cur.execute(f"""
            SELECT * FROM events
            WHERE (source_station = ? OR target_station = ?)
            {cutoff_clause}
            ORDER BY timestamp DESC
            LIMIT 100
        """, params_evt)
        events = [dict(r) for r in cur.fetchall()]

        # Connections involving this station
        cur.execute("""
            SELECT * FROM connections
            WHERE source = ? OR target = ?
            ORDER BY last_seen_at DESC
        """, (callsign, callsign))
        connections = [dict(r) for r in cur.fetchall()]

        # SNR history (last 50 SNR readings where this station is target)
        cur.execute("""
            SELECT timestamp, snr FROM events
            WHERE target_station = ? AND snr IS NOT NULL
            ORDER BY timestamp DESC
            LIMIT 50
        """, (callsign,))
        snr_history = [dict(r) for r in cur.fetchall()]

    finally:
        con.close()

    return {
        "station": station,
        "grids": grids,
        "events": events,
        "connections": connections,
        "snr_history": list(reversed(snr_history)),
    }


@app.get("/api/replay/buckets")
def api_replay_buckets(
    start: str = Query(...),   # ISO timestamp
    end: str   = Query(...),   # ISO timestamp
    bucket_seconds: int = Query(default=60, ge=10, le=3600),
) -> dict:
    """
    Return events and station states sliced into time buckets for replay.
    Each bucket contains events that occurred in that interval.
    The frontend drives playback by stepping through buckets.
    """
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        cur = con.cursor()

        # Get all events in range
        cur.execute("""
            SELECT id, timestamp, event_type, source_station, target_station,
                   group_name, snr, hearing_layer, confidence, raw_text,
                   dial_freq_hz, band, missing_parts
            FROM events
            WHERE timestamp >= ? AND timestamp <= ?
            ORDER BY timestamp ASC
        """, (start, end))
        events = [dict(r) for r in cur.fetchall()]

        # Get all stations active during range (last state before end)
        cur.execute("""
            SELECT callsign, best_grid, best_grid_source, last_heard_at,
                   last_snr, hearing_layer, confidence, active_groups,
                   last_band, last_dial_freq_hz
            FROM stations
            WHERE last_heard_at >= ? AND last_heard_at <= ?
        """, (start, end))
        stations = [dict(r) for r in cur.fetchall()]

    finally:
        con.close()

    # Slice events into buckets
    from datetime import datetime, timezone
    t_start = datetime.fromisoformat(start.replace('Z', '+00:00'))
    t_end   = datetime.fromisoformat(end.replace('Z', '+00:00'))
    total_secs = int((t_end - t_start).total_seconds())
    n_buckets  = max(1, total_secs // bucket_seconds)

    buckets: list[list] = [[] for _ in range(n_buckets)]
    for evt in events:
        t = datetime.fromisoformat(evt['timestamp'].replace('Z', '+00:00'))
        idx = int((t - t_start).total_seconds() // bucket_seconds)
        idx = max(0, min(n_buckets - 1, idx))
        buckets[idx].append(evt)

    return {
        "start": start,
        "end": end,
        "bucket_seconds": bucket_seconds,
        "n_buckets": n_buckets,
        "total_events": len(events),
        "stations": stations,
        "buckets": buckets,
    }


@app.get("/api/replay/range")
def api_replay_range() -> dict:
    """Return the available replay range (earliest and latest event timestamps)."""
    con = db.connect()
    try:
        row = con.execute(
            "SELECT MIN(timestamp), MAX(timestamp), COUNT(*) FROM events"
        ).fetchone()
        return {
            "earliest": row[0],
            "latest":   row[1],
            "total_events": row[2],
        }
    finally:
        con.close()


# ============================================================
# API routes — Tactical Phase 1 (Digest, Inbox, Reports, Nets)
# ============================================================

class NetConfigUpdate(BaseModel):
    pinned: Optional[bool] = None
    net_control: Optional[str] = None
    notes: Optional[str] = None


def _normalize_net_name(name: str) -> str:
    clean = name.strip().upper()
    if not clean:
        raise HTTPException(status_code=400, detail="Net name cannot be empty")
    return clean if clean.startswith("@") else f"@{clean}"


def _window_band_where(
    minutes: Optional[int],
    band: Optional[str],
    ts_col: str = "timestamp",
    band_col: str = "band",
) -> tuple[list[str], list]:
    clauses: list[str] = []
    params: list = []
    if minutes:
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
        clauses.append(f"{ts_col} >= ?")
        params.append(cutoff)
    if band:
        clauses.append(f"({band_col} = ? OR {band_col} IS NULL)")
        params.append(band)
    return clauses, params


def _report_row_to_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    try:
        d["fields"] = json.loads(d.pop("fields_json", "{}") or "{}")
    except Exception:
        d["fields"] = {}
    return d


def _mailbox_summary(cur: sqlite3.Cursor, clauses: list[str], params: list) -> list[dict]:
    c_clauses = list(clauses) + ["kind = 'msg_to'", "to_call IS NOT NULL"]
    where = "WHERE " + " AND ".join(c_clauses)
    cur.execute(f"""
        SELECT to_call,
               COUNT(*) AS total_count,
               SUM(CASE WHEN status = 'stored' THEN 1 ELSE 0 END) AS pending_count,
               MAX(timestamp) AS latest_at,
               GROUP_CONCAT(DISTINCT from_call) AS from_calls
        FROM tactical_messages
        {where}
        GROUP BY to_call
        ORDER BY pending_count DESC, latest_at DESC
    """, params)
    out = []
    for r in cur.fetchall():
        froms = [c for c in (r["from_calls"] or "").split(",") if c]
        out.append({
            "to_call": r["to_call"],
            "total_count": r["total_count"],
            "pending_count": r["pending_count"] or 0,
            "latest_at": r["latest_at"],
            "from_calls": froms,
        })
    return out


def _build_nets_payload(
    cur: sqlite3.Cursor,
    minutes: int,
    band: Optional[str],
) -> list[dict]:
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()

    cur.execute("SELECT * FROM net_configs")
    cfg_map = {r["group_name"]: dict(r) for r in cur.fetchall()}

    cur.execute("SELECT * FROM groups")
    grp_map = {r["name"]: dict(r) for r in cur.fetchall()}

    # Also include any groups seen in events within window
    e_clauses, e_params = _window_band_where(minutes, band)
    e_clauses.append("group_name IS NOT NULL")
    cur.execute(
        f"SELECT DISTINCT group_name FROM events WHERE {' AND '.join(e_clauses)}",
        e_params,
    )
    active_event_groups = {r["group_name"] for r in cur.fetchall()}

    all_names = set(cfg_map.keys()) | set(grp_map.keys()) | active_event_groups
    nets: list[dict] = []

    for name in all_names:
        cfg = cfg_map.get(name, {})
        grp = grp_map.get(name, {})

        # Events for this net within window/band
        nc_clauses, nc_params = _window_band_where(minutes, band)
        nc_clauses.append("group_name = ?")
        nc_params.append(name)
        where_net = "WHERE " + " AND ".join(nc_clauses)

        cur.execute(f"""
            SELECT * FROM events {where_net}
            ORDER BY timestamp DESC LIMIT 100
        """, nc_params)
        net_events = [dict(r) for r in cur.fetchall()]

        # Skip unpinned nets that have zero activity in the current window
        if not cfg.get("pinned") and not net_events:
            continue

        # Reports for this net
        rc_clauses, rc_params = _window_band_where(minutes, band)
        rc_clauses.append("group_name = ?")
        rc_params.append(name)
        cur.execute(f"""
            SELECT * FROM tactical_reports
            WHERE {' AND '.join(rc_clauses)}
            ORDER BY timestamp DESC LIMIT 50
        """, rc_params)
        net_reports = [_report_row_to_dict(r) for r in cur.fetchall()]

        latest_report_by_call: dict[str, dict] = {}
        checkin_calls: set[str] = set()
        for rep in net_reports:
            fc = rep.get("from_call")
            if not fc:
                continue
            if rep["report_type"] == "CHECK-IN":
                checkin_calls.add(fc)
            if fc not in latest_report_by_call:
                latest_report_by_call[fc] = rep

        member_calls: list[str] = []
        seen_m: set[str] = set()
        for ev in net_events:
            sc = ev.get("source_station")
            if sc and sc not in seen_m:
                seen_m.add(sc)
                member_calls.append(sc)
            if ev.get("tactical_type") == "CHECK-IN" and sc:
                checkin_calls.add(sc)

        roster: list[dict] = []
        for call in member_calls:
            cur.execute("SELECT * FROM stations WHERE callsign = ?", (call,))
            st_row = cur.fetchone()
            st = dict(st_row) if st_row else {}

            # Recent hearing/relay links involving this member within window
            cur.execute("""
                SELECT source, target, connection_type, last_snr, last_seen_at
                FROM connections
                WHERE (source = ? OR target = ?)
                  AND connection_type IN ('reported_heard', 'directed', 'heard')
                  AND last_seen_at >= ?
                ORDER BY last_seen_at DESC
                LIMIT 12
            """, (call, call, cutoff))
            hears = []
            heard_by = []
            for c_row in cur.fetchall():
                if c_row["source"] == call and c_row["target"] != call:
                    hears.append({"call": c_row["target"], "type": c_row["connection_type"], "snr": c_row["last_snr"]})
                elif c_row["target"] == call and c_row["source"] != call:
                    heard_by.append({"call": c_row["source"], "type": c_row["connection_type"], "snr": c_row["last_snr"]})

            rep = latest_report_by_call.get(call)
            roster.append({
                "callsign": call,
                "best_grid": st.get("best_grid"),
                "last_snr": st.get("last_snr"),
                "last_heard_at": st.get("last_heard_at"),
                "checked_in": call in checkin_calls,
                "is_ncs": bool(cfg.get("net_control") and cfg.get("net_control").upper() == call),
                "last_report_type": rep["report_type"] if rep else None,
                "last_report_summary": rep["summary"] if rep else None,
                "hears": hears[:5],
                "heard_by": heard_by[:5],
            })

        last_act = net_events[0]["timestamp"] if net_events else grp.get("last_activity_at")
        nets.append({
            "name": name,
            "pinned": bool(cfg.get("pinned", 0)),
            "net_control": cfg.get("net_control"),
            "notes": cfg.get("notes") or "",
            "last_activity_at": last_act,
            "event_count": len(net_events),
            "active_station_count": len(member_calls),
            "checkin_count": len(checkin_calls),
            "report_count": len(net_reports),
            "roster": roster,
            "recent_traffic": net_events[:15],
        })

    nets.sort(key=lambda n: (1 if n["pinned"] else 0, n["last_activity_at"] or ""), reverse=True)
    return nets


@app.get("/api/tactical/digest")
def api_tactical_digest(
    minutes: int = Query(default=360, ge=1, le=10080),
    band: Optional[str] = Query(default=None),
) -> dict:
    """'What did I miss?' tactical roll-up over the selected window and band."""
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        cur = con.cursor()
        clauses, params = _window_band_where(minutes, band)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""

        cur.execute(f"""
            SELECT COUNT(*) AS total_events,
                   COUNT(DISTINCT source_station) AS active_sources,
                   COUNT(DISTINCT group_name) AS active_nets,
                   SUM(CASE WHEN priority IN ('emergency', 'urgent') THEN 1 ELSE 0 END) AS emergency_count,
                   SUM(CASE WHEN event_type IN ('directed_hearing', 'directed_relay') THEN 1 ELSE 0 END) AS relay_hearing_count
            FROM events {where}
        """, params)
        ev_stats = dict(cur.fetchone())

        cur.execute(f"SELECT COUNT(*) FROM tactical_reports {where}", params)
        report_count = cur.fetchone()[0]

        msg_clauses = list(clauses) + ["kind IN ('msg_to', 'directed_msg', 'query_msgs', 'query_msg_id', 'yes_msg', 'no_msgs')"]
        cur.execute(f"SELECT COUNT(*) FROM tactical_messages WHERE {' AND '.join(msg_clauses)}", params)
        msg_count = cur.fetchone()[0]

        bul_clauses = list(clauses) + ["kind = 'bulletin'"]
        cur.execute(f"SELECT COUNT(*) FROM tactical_messages WHERE {' AND '.join(bul_clauses)}", params)
        bulletin_count = cur.fetchone()[0]

        # Emergencies / priority alerts
        em_clauses = list(clauses) + ["priority IN ('emergency', 'urgent')"]
        cur.execute(f"""
            SELECT * FROM events
            WHERE {' AND '.join(em_clauses)}
            ORDER BY timestamp DESC LIMIT 25
        """, params)
        emergencies = [dict(r) for r in cur.fetchall()]

        # Recent tactical reports
        cur.execute(f"""
            SELECT * FROM tactical_reports {where}
            ORDER BY timestamp DESC LIMIT 25
        """, params)
        reports = [_report_row_to_dict(r) for r in cur.fetchall()]

        # Recent store-and-forward / directed messages
        cur.execute(f"""
            SELECT * FROM tactical_messages
            WHERE {' AND '.join(msg_clauses)}
            ORDER BY timestamp DESC LIMIT 30
        """, params)
        messages = [dict(r) for r in cur.fetchall()]

        # Bulletins
        cur.execute(f"""
            SELECT * FROM tactical_messages
            WHERE {' AND '.join(bul_clauses)}
            ORDER BY timestamp DESC LIMIT 20
        """, params)
        bulletins = [dict(r) for r in cur.fetchall()]

        mailbox_summary = _mailbox_summary(cur, clauses, params)
        nets = _build_nets_payload(cur, minutes, band)

        # Monitoring / relay stations
        mon_clauses = list(clauses) + [
            "source_station IS NOT NULL",
            "event_type IN ('directed_hearing', 'directed_relay', 'heartbeat_direct', 'heartbeat_report', 'snr_report')",
        ]
        cur.execute(f"""
            SELECT e.source_station AS callsign,
                   COUNT(*) AS activity_count,
                   SUM(CASE WHEN e.event_type IN ('directed_hearing', 'directed_relay') THEN 1 ELSE 0 END) AS relay_hearing_count,
                   MAX(e.timestamp) AS last_seen_at,
                   s.best_grid,
                   s.last_snr
            FROM events e
            LEFT JOIN stations s ON s.callsign = e.source_station
            WHERE {' AND '.join(mon_clauses)}
            GROUP BY e.source_station
            ORDER BY relay_hearing_count DESC, activity_count DESC
            LIMIT 20
        """, params)
        monitoring = [dict(r) for r in cur.fetchall()]

    finally:
        con.close()

    return {
        "window_minutes": minutes,
        "band": band,
        "generated_at": utc_now(),
        "summary": {
            "total_events": ev_stats["total_events"] or 0,
            "active_stations": ev_stats["active_sources"] or 0,
            "active_nets": ev_stats["active_nets"] or 0,
            "emergency_count": ev_stats["emergency_count"] or 0,
            "report_count": report_count,
            "msg_count": msg_count,
            "bulletin_count": bulletin_count,
            "relay_hearing_count": ev_stats["relay_hearing_count"] or 0,
        },
        "emergencies": emergencies,
        "reports": reports,
        "messages": messages,
        "bulletins": bulletins,
        "mailbox_summary": mailbox_summary,
        "nets": [
            {
                "name": n["name"],
                "pinned": n["pinned"],
                "net_control": n["net_control"],
                "last_activity_at": n["last_activity_at"],
                "active_station_count": n["active_station_count"],
                "checkin_count": n["checkin_count"],
                "report_count": n["report_count"],
                "event_count": n["event_count"],
            }
            for n in nets
        ],
        "monitoring": monitoring,
    }


# ============================================================
# Team roster
# ============================================================

TEAM_NOW_MINUTES = 60


class TeamMemberIn(BaseModel):
    callsign: str
    name: str = ""
    notes: str = ""


def _minutes_ago(ts: Optional[str], now: datetime) -> Optional[int]:
    if not ts:
        return None
    try:
        return max(0, int((now - datetime.fromisoformat(ts)).total_seconds() // 60))
    except ValueError:
        return None


def _team_member_status(cur: sqlite3.Cursor, call: str, my_call: str, minutes: int, now: datetime) -> dict:
    """Last heard, latest check-in/SITREP and per-band reachability for one station."""
    cutoff = (now - timedelta(minutes=minutes)).isoformat()
    cur.execute("SELECT best_grid, best_grid_source, last_heard_at, last_band FROM stations WHERE callsign = ?",
                (call,))
    st = cur.fetchone()

    # I hear them: anything they sent that this station decoded.
    cur.execute("""
        SELECT COALESCE(band, '?') AS band, MAX(timestamp) AS last_at, COUNT(*) AS n
        FROM events WHERE source_station = ? AND timestamp >= ?
        GROUP BY COALESCE(band, '?')
    """, (call, cutoff))
    rx = {r["band"]: dict(r) for r in cur.fetchall()}
    for band, row in rx.items():
        cur.execute("""
            SELECT rx_snr FROM events
            WHERE source_station = ? AND COALESCE(band, '?') = ? AND rx_snr IS NOT NULL AND timestamp >= ?
            ORDER BY timestamp DESC LIMIT 1
        """, (call, band, cutoff))
        r = cur.fetchone()
        row["snr"] = r["rx_snr"] if r else None

    # They hear me: their SNR / heartbeat reports about my call.
    cur.execute("""
        SELECT COALESCE(band, '?') AS band, timestamp AS last_at, snr
        FROM events
        WHERE source_station = ? AND target_station = ? AND snr IS NOT NULL AND timestamp >= ?
        ORDER BY timestamp DESC
    """, (call, my_call, cutoff))
    tx: dict[str, dict] = {}
    for r in cur.fetchall():
        tx.setdefault(r["band"], {"last_at": r["last_at"], "snr": r["snr"]})

    bands = []
    for band in sorted(set(rx) | set(tx), key=lambda b: (b == "?", b)):
        hear, heard = rx.get(band), tx.get(band)
        latest = max(x["last_at"] for x in (hear, heard) if x)
        bands.append({
            "band": band,
            "i_hear": {"last_at": hear["last_at"], "snr": hear["snr"], "count": hear["n"]} if hear else None,
            "hears_me": heard,
            "path": "two-way" if hear and heard else ("i-hear" if hear else "hears-me"),
            "minutes_ago": _minutes_ago(latest, now),
        })

    # Events with no band come from the old 2237-only path; only show them
    # when there is nothing better.
    if any(b["band"] != "?" for b in bands):
        bands = [b for b in bands if b["band"] != "?"]

    fresh = [b for b in bands if b["minutes_ago"] is not None and b["minutes_ago"] <= TEAM_NOW_MINUTES]
    reach = "now" if fresh else ("recent" if bands else "none")
    best = None
    if bands:
        best = sorted(bands, key=lambda b: (b["path"] != "two-way", b["minutes_ago"] or 0))[0]["band"]

    def latest_report(types: tuple[str, ...]) -> Optional[dict]:
        cur.execute(f"""
            SELECT timestamp, report_type, summary, raw_text, grid FROM tactical_reports
            WHERE from_call = ? AND report_type IN ({','.join('?' * len(types))})
            ORDER BY timestamp DESC LIMIT 1
        """, (call, *types))
        r = cur.fetchone()
        return dict(r) if r else None

    cur.execute("SELECT timestamp, raw_text FROM events WHERE source_station = ? ORDER BY timestamp DESC LIMIT 1",
                (call,))
    last = cur.fetchone()
    return {
        "callsign": call,
        "grid": st["best_grid"] if st else None,
        "grid_source": st["best_grid_source"] if st else None,
        "last_heard_at": st["last_heard_at"] if st else None,
        "last_heard_minutes": _minutes_ago(st["last_heard_at"], now) if st else None,
        "last_text": last["raw_text"] if last else None,
        "last_text_at": last["timestamp"] if last else None,
        "checkin": latest_report(("CHECK-IN",)),
        "sitrep": latest_report(("SITREP",)),
        "reach": reach,
        "best_band": best,
        "bands": bands,
    }


# ============================================================
# Relay finder
# ============================================================

def load_hearing_graph(cur: sqlite3.Cursor, my_call: str, minutes: int) -> HearingGraph:
    """Who heard whom, per band, from traffic inside the window."""
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    records: list[Hear] = []
    cur.execute("""
        SELECT source_station, target_station, COALESCE(band, '?') AS band, timestamp,
               snr, rx_snr, event_type, parser_note
        FROM events
        WHERE source_station IS NOT NULL AND timestamp >= ?
    """, (cutoff,))
    for r in cur.fetchall():
        src, dst, band, ts = r["source_station"], r["target_station"], r["band"], r["timestamp"]
        # we decoded it, so we heard the sender
        records.append(Hear(my_call, src, band, ts, r["rx_snr"]))
        if not dst:
            continue
        et = r["event_type"]
        if et in ("heartbeat_report", "snr_report") and r["snr"] is not None:
            records.append(Hear(src, dst, band, ts, r["snr"]))       # "A: B SNR -10" (not "SNR?")
        elif et in ("directed_hearing", "directed_ack"):
            records.append(Hear(src, dst, band, ts, None))
            note = r["parser_note"] or ""
            if et == "directed_hearing" and note.startswith("also heard:"):
                for extra in note[len("also heard:"):].split():
                    records.append(Hear(src, extra, band, ts, None))
    return HearingGraph(records)


@app.get("/api/relays/{callsign}")
def api_relays(
    callsign: str,
    minutes: int = Query(default=360, ge=1, le=10080),
    band: Optional[str] = Query(default=None),
    limit: int = Query(default=10, ge=1, le=50),
) -> dict:
    """Direct path to a station and ranked relay candidates, per band."""
    target = canonical_call(callsign)
    if not target:
        raise HTTPException(status_code=422, detail=f"'{callsign}' does not look like a callsign")
    with STATUS_LOCK:
        my_call = STATUS.get("my_call") or MYCALL
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        graph = load_hearing_graph(con.cursor(), my_call, minutes)
    finally:
        con.close()
    result = find_relays(graph, my_call, target, band=band or None, limit=limit)
    result["window_minutes"] = minutes
    return result


@app.get("/api/team")
def api_team(minutes: int = Query(default=360, ge=1, le=10080)) -> list[dict]:
    """Team roster with last heard, latest check-in/SITREP and per-band reachability."""
    now = datetime.now(timezone.utc)
    with STATUS_LOCK:
        my_call = STATUS.get("my_call") or MYCALL
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        cur = con.cursor()
        members = [dict(r) for r in cur.execute("SELECT * FROM team_members ORDER BY callsign").fetchall()]
        graph = load_hearing_graph(cur, my_call, minutes) if members else None
        out = []
        for m in members:
            status = _team_member_status(cur, m["callsign"], my_call, minutes, now)
            status.update(name=m["name"], notes=m["notes"], added_at=m["added_at"])
            # Suggest relays for anyone without a two-way path inside the last hour.
            direct_now = any(b["path"] == "two-way" and (b["minutes_ago"] or 0) <= TEAM_NOW_MINUTES
                             for b in status["bands"])
            status["relays"] = [] if direct_now else [
                {"relay": r["relay"], "band": r["band"], "address": r["address"], "confirmed": r["confirmed"]}
                for r in find_relays(graph, my_call, m["callsign"], limit=3)["relays"]
            ]
            out.append(status)
    finally:
        con.close()
    order = {"now": 0, "recent": 1, "none": 2}
    out.sort(key=lambda m: (order[m["reach"]], m["last_heard_minutes"] if m["last_heard_minutes"] is not None else 10**9))
    return out


@app.post("/api/team")
def api_team_add(member: TeamMemberIn) -> dict:
    """Add a station to the team, or update its name and notes."""
    call = canonical_call(member.callsign)
    if not call:
        raise HTTPException(status_code=422, detail=f"'{member.callsign}' does not look like a callsign")
    con = db.connect()
    try:
        con.execute("""
            INSERT INTO team_members (callsign, name, notes, added_at) VALUES (?, ?, ?, ?)
            ON CONFLICT(callsign) DO UPDATE SET name = excluded.name, notes = excluded.notes
        """, (call, member.name.strip()[:60], member.notes.strip()[:500], utc_now()))
        con.commit()
    finally:
        con.close()
    return {"callsign": call, "name": member.name.strip()[:60], "notes": member.notes.strip()[:500]}


@app.delete("/api/team/{callsign}")
def api_team_remove(callsign: str) -> dict:
    con = db.connect()
    try:
        n = con.execute("DELETE FROM team_members WHERE callsign = ?", (callsign.upper(),)).rowcount
        con.commit()
    finally:
        con.close()
    if not n:
        raise HTTPException(status_code=404, detail=f"{callsign.upper()} is not on the team")
    return {"removed": callsign.upper()}


# ============================================================
# Held traffic (overheard store-and-forward, see holding.py)
# ============================================================

HELD_STATUSES = ("stored", "announced", "requested", "delivered", "cleared")


@app.get("/api/holding")
def api_holding(
    minutes: int = Query(default=10080, ge=1, le=20160),
    status: Literal["open", "all"] = Query(default="open"),
    call: Optional[str] = Query(default=None),
) -> dict:
    """Messages stations are holding for others, and who has been checking for mail."""
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    with STATUS_LOCK:
        my_call = STATUS.get("my_call") or MYCALL
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        cur = con.cursor()
        team = {r[0] for r in cur.execute("SELECT callsign FROM team_members").fetchall()}
        clauses, params = ["last_at >= ?"], [cutoff]
        if status == "open":
            clauses.append("status IN ('stored', 'announced', 'requested')")
        if call:
            c = call.strip().upper()
            clauses.append("(holder = ? OR recipient = ? OR originator = ?)")
            params += [c, c, c]
        rows = [dict(r) for r in cur.execute(
            f"SELECT * FROM held_messages WHERE {' AND '.join(clauses)} ORDER BY last_at DESC LIMIT 300",
            params).fetchall()]
        counts = {s: 0 for s in HELD_STATUSES}
        for r in cur.execute("SELECT status, COUNT(*) FROM held_messages WHERE last_at >= ? GROUP BY status",
                             (cutoff,)).fetchall():
            counts[r[0]] = r[1]
        queries = [dict(r) for r in cur.execute(
            "SELECT requester, holder, last_at, count, band FROM sf_queries WHERE last_at >= ? "
            "ORDER BY last_at DESC LIMIT 50", (cutoff,)).fetchall()]
    finally:
        con.close()
    for r in rows:
        r["acked"] = bool(r["acked"])
        r["for_me"] = r["recipient"] == my_call
        r["for_team"] = r["recipient"] in team
        r["by_me"] = my_call in (r["originator"], r["holder"])
    rows.sort(key=lambda r: (not r["for_me"], not r["for_team"]))   # stable: newest first within each
    return {"window_minutes": minutes, "my_call": my_call, "counts": counts, "messages": rows,
            "queries": queries}


EXPORT_MAX_EVENTS = 20000


@app.get("/api/tactical/digest/export", response_class=PlainTextResponse)
def api_tactical_digest_export(
    minutes: int = Query(default=360, ge=1, le=10080),
    band: Optional[str] = Query(default=None),
    scope: Literal["reports", "full"] = Query(default="reports"),
    anonymize: bool = Query(default=False),
) -> PlainTextResponse:
    """The digest as plain text, for saving or pasting into a message."""
    digest = api_tactical_digest(minutes=minutes, band=band)
    events: list[dict] = []
    if scope == "full":
        con = db.connect()
        con.row_factory = sqlite3.Row
        try:
            clauses, params = _window_band_where(minutes, band)
            where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
            rows = con.execute(
                f"SELECT timestamp, band, raw_text, missing_parts, source_station, target_station FROM events {where} "
                f"ORDER BY timestamp DESC LIMIT ?", params + [EXPORT_MAX_EVENTS],
            ).fetchall()
            events = [dict(r) for r in rows]
        finally:
            con.close()
    with STATUS_LOCK:
        my_call = STATUS.get("my_call") or MYCALL
    text = format_digest(digest, events, scope=scope, anonymize=anonymize, my_call=my_call)
    return PlainTextResponse(text)


@app.get("/api/tactical/inbox")
def api_tactical_inbox(
    minutes: int = Query(default=360, ge=1, le=10080),
    band: Optional[str] = Query(default=None),
    kind: Optional[str] = Query(default=None),
    call: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict:
    """Store-and-forward messages, queries, and bulletins."""
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        cur = con.cursor()
        base_clauses, base_params = _window_band_where(minutes, band)
        mailbox_summary = _mailbox_summary(cur, base_clauses, base_params)

        clauses = list(base_clauses)
        params = list(base_params)
        if kind and kind != "all":
            if kind == "mail":
                clauses.append("kind IN ('msg_to', 'directed_msg')")
            elif kind == "queries":
                clauses.append("kind IN ('query_msgs', 'query_msg_id', 'yes_msg', 'no_msgs')")
            else:
                clauses.append("kind = ?")
                params.append(kind)
        if call:
            c_upper = call.strip().upper()
            clauses.append("(from_call = ? OR to_call = ? OR relay_call = ?)")
            params.extend([c_upper, c_upper, c_upper])

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(limit)
        cur.execute(
            f"SELECT * FROM tactical_messages {where} ORDER BY timestamp DESC LIMIT ?",
            params,
        )
        items = [dict(r) for r in cur.fetchall()]
    finally:
        con.close()

    return {
        "items": items,
        "mailbox_summary": mailbox_summary,
    }


# ---- Transmit: report composer (every send confirmed by the operator) ----

tx_pending = tx.PendingStore()


class TxReportIn(BaseModel):
    to: str
    report_type: str
    values: dict = {}


class TxPrepareIn(BaseModel):
    to: Optional[str] = None
    report_type: Optional[str] = None
    values: dict = {}
    schedule_id: Optional[int] = None
    agn_event_id: Optional[str] = None     # ask the sender of this partial message to repeat
    snr: Optional[Literal["ask", "tell"]] = None   # with `to`: CALL SNR? / CALL SNR -12


class TxSendIn(BaseModel):
    token: str
    mode: Literal["send", "box"] = "send"


class TxScheduleIn(BaseModel):
    to: str
    report_type: str
    values: dict = {}
    first_at: str
    repeat_minutes: int = 0
    label: Optional[str] = None


def _tx_context() -> tuple[str, Optional[str], Optional[int], Optional[str]]:
    with STATUS_LOCK:
        return (STATUS.get("my_call") or MYCALL, STATUS.get("my_grid") or None,
                STATUS.get("current_speed"), STATUS.get("current_band"))


def _tx_preview(text: str) -> dict:
    my_call, _, speed, band = _tx_context()
    return {"text": text, "on_air": f"{my_call}: {text}", "estimate": tx.estimate(text, my_call, speed),
            "band": band, "link": js8call_link(), "parses_back": tx.round_trips(text)}


@app.post("/api/tx/link-test")
def api_tx_link_test() -> dict:
    """Ask JS8Call for its callsign (read-only, nothing is transmitted) and wait
    up to 3 s for the answer: proves JS8Call accepts our commands."""
    asked = time.time()
    try:
        send_js8call("STATION.GET_CALLSIGN", "")
    except tx.TxError as exc:
        return {"ok": False, "detail": str(exc)}
    while time.time() - asked < 3:
        with _js8_api_lock:
            reply = _js8_api_peer.get("probe_reply")
        if reply and reply[0] >= asked:
            return {"ok": True, "callsign": reply[1], "ms": round((reply[0] - asked) * 1000)}
        time.sleep(0.05)
    return {"ok": False, "detail": "JS8Call did not answer. In JS8Call: Settings > Reporting > API, "
                                   "tick 'Accept UDP requests'."}


@app.get("/api/tx/forms")
def api_tx_forms() -> dict:
    my_call, my_grid, speed, band = _tx_context()
    return {"forms": tx.FORMS, "my_call": my_call, "my_grid": my_grid, "band": band,
            "dtg": tx.dtg(datetime.now(timezone.utc)), "link": js8call_link()}


@app.post("/api/tx/encode")
def api_tx_encode(body: TxReportIn) -> dict:
    """Preview only: the text a report would go out as. Sends nothing."""
    try:
        text = tx.check_text(tx.encode_report(body.report_type, body.values, body.to, datetime.now(timezone.utc)))
    except tx.TxError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return _tx_preview(text)


@app.get("/api/tx/snr-recent")
def api_tx_snr_recent(minutes: int = Query(default=60, ge=5, le=1440)) -> dict:
    """Stations decoded lately with their latest SNR, newest first, for the SNR quick row."""
    since = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    con = db.connect()
    try:
        rows = con.execute("""
            SELECT e.source_station, e.rx_snr, e.timestamp FROM events e
            JOIN (SELECT source_station s, MAX(timestamp) t FROM events
                  WHERE rx_snr IS NOT NULL AND source_station IS NOT NULL AND timestamp >= ?
                  GROUP BY source_station) last ON e.source_station = last.s AND e.timestamp = last.t
            ORDER BY e.timestamp DESC LIMIT 40""", (since,)).fetchall()
    finally:
        con.close()
    me = _tx_context()[0]
    return {"items": [{"call": c, "snr": n, "at": t} for c, n, t in rows if c != me]}


@app.post("/api/tx/prepare")
def api_tx_prepare(body: TxPrepareIn) -> dict:
    """Final text plus a single-use confirm token (2 minutes). Sends nothing."""
    now = datetime.now(timezone.utc)
    source = "composer"
    extra: dict = {"warnings": []}
    try:
        if body.snr:
            con = db.connect()
            try:
                plan = tx.snr_plan(con.cursor(), body.to or "", body.snr, now, _tx_context()[0])
            finally:
                con.close()
            text = plan["text"]
            source = f"snr-{body.snr}:{text.split()[0]}"
            extra = plan
        elif body.agn_event_id:
            con = db.connect()
            try:
                plan = tx.agn_plan(con.cursor(), body.agn_event_id, _tx_context()[0])
            finally:
                con.close()
            text = plan["text"]
            source = f"agn:{body.agn_event_id}"
            extra = plan
        elif body.schedule_id is not None:
            con = db.connect()
            try:
                row = con.execute(
                    "SELECT to_dest, report_type, values_json FROM tx_schedule WHERE id = ? AND enabled = 1",
                    (body.schedule_id,)).fetchone()
            finally:
                con.close()
            if not row:
                raise HTTPException(status_code=404, detail="no such active schedule")
            text = tx.encode_report(row[1], json.loads(row[2]), row[0], now)
            source = f"schedule:{body.schedule_id}"
        else:
            text = tx.encode_report(body.report_type or "", body.values, body.to or "", now)
        text = tx.check_text(text)
    except tx.TxError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    token, exp = tx_pending.add(text, now, source)
    return {"token": token, "expires_at": exp.isoformat(), "source": source, **extra, **_tx_preview(text)}


@app.post("/api/tx/send")
def api_tx_send(body: TxSendIn) -> dict:
    """Redeem a confirm token: send exactly the prepared text to JS8Call."""
    now = datetime.now(timezone.utc)
    try:
        pending = tx_pending.take(body.token, now, kind="tx")
    except tx.TxError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    msg_type = "TX.SEND_MESSAGE" if body.mode == "send" else "TX.SET_TEXT"
    error = None
    try:
        send_js8call(msg_type, pending.text)
    except tx.TxError as exc:
        error = str(exc)
    con = db.connect()
    try:
        cur = con.cursor()
        log_id = tx.log_tx(cur, now, pending.text, body.mode, pending.source,
                           "sent" if error is None else f"error: {error}")
        if error is None and pending.source.startswith("schedule:"):
            tx.advance_schedule(cur, int(pending.source.split(":", 1)[1]), now, sent=True)
        if error is None and pending.source.startswith("net-hb:"):
            nets.note_heartbeat(cur, now)
        if error is None and pending.source in ("hb", "hb:repeat"):
            hb.note_sent(cur, now)
        con.commit()
    finally:
        con.close()
    if error:
        raise HTTPException(status_code=502, detail=error)
    print(f"[js8-tracker] TX {'sent' if body.mode == 'send' else 'put in JS8Call box'}: {pending.text}", flush=True)
    return {"ok": True, "log_id": log_id, "text": pending.text, "mode": body.mode}


@app.get("/api/tx/log")
def api_tx_log(limit: int = Query(default=20, ge=1, le=200)) -> list[dict]:
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM tx_log ORDER BY id DESC LIMIT ?", (limit,))]
    finally:
        con.close()


def _parse_when(s: str) -> datetime:
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=422, detail="first_at must be an ISO time")
    return (t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t).astimezone(timezone.utc)


@app.get("/api/tx/schedule")
def api_tx_schedule() -> dict:
    now = datetime.now(timezone.utc)
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in con.execute(
            "SELECT * FROM tx_schedule WHERE enabled = 1 ORDER BY next_due")]
    finally:
        con.close()
    for r in rows:
        r["values"] = json.loads(r.pop("values_json") or "{}")
        r["due"] = datetime.fromisoformat(r["next_due"]) <= now
    return {"items": rows, "due": [r for r in rows if r["due"]], "link": js8call_link()}


@app.post("/api/tx/schedule")
def api_tx_schedule_add(body: TxScheduleIn) -> dict:
    now = datetime.now(timezone.utc)
    try:
        tx.encode_report(body.report_type, body.values, body.to, now)   # validate now, encode at send time
    except tx.TxError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if not 0 <= body.repeat_minutes <= 7 * 24 * 60:
        raise HTTPException(status_code=422, detail="repeat must be 0 (once) to 10080 minutes")
    if 0 < body.repeat_minutes < 10:
        raise HTTPException(status_code=422, detail="repeat no more often than every 10 minutes")
    first = _parse_when(body.first_at)
    con = db.connect()
    try:
        cur = con.cursor()
        cur.execute("""INSERT INTO tx_schedule (label, to_dest, report_type, values_json, next_due,
                       repeat_minutes, enabled, created_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?)""",
                    (body.label, tx.check_destination(body.to), body.report_type.upper(),
                     json.dumps(body.values), first.isoformat(), body.repeat_minutes, now.isoformat()))
        sid = cur.lastrowid
        con.commit()
    finally:
        con.close()
    return {"id": sid, "next_due": first.isoformat()}


@app.post("/api/tx/schedule/{sid}/skip")
def api_tx_schedule_skip(sid: int) -> dict:
    con = db.connect()
    try:
        tx.advance_schedule(con.cursor(), sid, datetime.now(timezone.utc), sent=False)
        con.commit()
    finally:
        con.close()
    return {"ok": True}


@app.delete("/api/tx/schedule/{sid}")
def api_tx_schedule_delete(sid: int) -> dict:
    con = db.connect()
    try:
        n = con.execute("DELETE FROM tx_schedule WHERE id = ?", (sid,)).rowcount
        con.commit()
    finally:
        con.close()
    if not n:
        raise HTTPException(status_code=404, detail="no such schedule")
    return {"ok": True}


# ---- Mail: JS8Call's inbox (read-only), queries and posting for pickup ----

class MailQueryIn(BaseModel):
    holder: str
    msg_id: Optional[str] = None


class MailPostIn(BaseModel):
    to: str
    text: str


class MailApplyIn(BaseModel):
    token: str


@app.get("/api/mail")
def api_mail(view: Literal["for_me", "holding", "posted"] = "for_me",
             scope: Literal["me", "group", "all"] = "me",
             group: Optional[str] = None,
             limit: int = Query(default=200, ge=1, le=1000)) -> dict:
    my_call = _tx_context()[0]
    path = inbox.find_inbox()
    error = None
    views = {"for_me": [], "holding": [], "posted": []}
    if path is None:
        error = "JS8Call inbox not found (~/.local/share/JS8Call*/inbox.db3)"
    else:
        try:
            views = inbox.classify(inbox.read_inbox(path), my_call)
        except sqlite3.Error as exc:
            error = f"could not read {path}: {exc}"
    items = views[view]
    if view == "for_me":
        if scope != "all":
            items = [m for m in items if m["scope"] == scope]
        if group:
            items = [m for m in items if m["to"] == group.upper()]
    groups = sorted({m["to"] for m in views["for_me"] if m["scope"] == "group"})
    con = db.connect()
    try:
        offers = inbox.offers_for(con.cursor(), my_call)
    finally:
        con.close()
    return {
        "view": view, "items": items[:limit], "total": len(items), "groups": groups,
        "counts": {
            "for_me": sum(1 for m in views["for_me"] if m["scope"] == "me"),
            "for_me_unread": sum(1 for m in views["for_me"] if m["scope"] == "me" and m["type"] == "UNREAD"),
            "group": sum(1 for m in views["for_me"] if m["scope"] == "group"),
            "holding": len(views["holding"]),
            "holding_waiting": sum(1 for m in views["holding"] if not m["delivered"]),
            "posted": len(views["posted"]),
            "offers": len(offers),
        },
        "offers": offers, "inbox_path": str(path) if path else None, "error": error,
        "my_call": my_call, "link": js8call_link(),
    }


@app.post("/api/mail/prepare-query")
def api_mail_prepare_query(body: MailQueryIn) -> dict:
    """'HOLDER QUERY MSG n' (or QUERY MSGS) as a transmit confirmation. Sends nothing."""
    now = datetime.now(timezone.utc)
    try:
        holder = tx.check_destination(body.holder)
        msg_id = (body.msg_id or "").strip()
        if msg_id and not msg_id.isdigit():
            raise tx.TxError("message id must be a number")
        text = tx.check_text(f"{holder} QUERY MSG {msg_id}" if msg_id else f"{holder} QUERY MSGS")
    except tx.TxError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    source = f"query:{holder}"
    token, exp = tx_pending.add(text, now, source)
    warnings = [] if msg_id else [f"Asks {holder} whether it holds anything for you; JS8Call answers YES MSG ID n or NO MSGS."]
    return {"kind": "tx", "token": token, "expires_at": exp.isoformat(), "source": source,
            "warnings": warnings, **_tx_preview(text)}


@app.post("/api/mail/prepare-post")
def api_mail_prepare_post(body: MailPostIn) -> dict:
    """Store a message in JS8Call for a station or group to pick up. Confirm first."""
    now = datetime.now(timezone.utc)
    try:
        to = tx.check_destination(body.to)
        text = tx.check_text(body.text)
    except tx.TxError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    token, exp = tx_pending.add(text, now, "post", {"action": "post", "to": to, "text": text})
    return {"kind": "post", "token": token, "expires_at": exp.isoformat(), "to": to, "text": text,
            "title": f"Post for {to} to pick up?", "link": js8call_link(),
            "warnings": [f"JS8Call keeps it and transmits it when {to} asks (QUERY MSGS / QUERY MSG), "
                         "if auto-reply is on in JS8Call." +
                         (" Every station in the group can pick it up." if to.startswith("@") else "")]}


@app.post("/api/mail/apply-post")
def api_mail_apply_post(body: MailApplyIn) -> dict:
    now = datetime.now(timezone.utc)
    try:
        pending = tx_pending.take(body.token, now, kind="post")
    except tx.TxError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    pl = pending.payload or {}
    if pending.source != "post" or pl.get("action") != "post":
        raise HTTPException(status_code=409, detail="that confirmation is not for posting a message")
    error = None
    try:
        send_js8call("INBOX.STORE_MESSAGE", "", {"CALLSIGN": pl["to"], "TEXT": pl["text"]})
    except tx.TxError as exc:
        error = str(exc)
    con = db.connect()
    try:
        tx.log_tx(con.cursor(), now, f"{pl['to']} (posted) {pl['text']}", "post", "post",
                  "sent" if error is None else f"error: {error}")
        con.commit()
    finally:
        con.close()
    if error:
        raise HTTPException(status_code=502, detail=error)
    print(f"[js8-tracker] posted for {pl['to']}: {pl['text']}", flush=True)
    return {"ok": True}


# ---- Net switcher: QSY on a schedule (every change confirmed) ----

class NetPrepareIn(BaseModel):
    plan_id: int
    action: Literal["switch", "return", "heartbeat"] = "switch"
    occurrence: Optional[str] = None


class NetApplyIn(BaseModel):
    token: str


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


def _plan(cur, plan_id: int) -> dict:
    p = next((p for p in nets.plan_rows(cur) if p["id"] == plan_id), None)
    if not p:
        raise HTTPException(status_code=404, detail="no such net")
    return p


@app.get("/api/nets/plans")
def api_nets_plans() -> dict:
    now = datetime.now(timezone.utc)
    con = db.connect()
    try:
        cur = con.cursor()
        plans = nets.plan_rows(cur)
        due = nets.due_items(cur, plans, now)
        session = nets.get_session(cur)
    finally:
        con.close()
    if session:
        p = next((p for p in plans if p["id"] == session["plan_id"]), None)
        session["plan_name"] = p["name"] if p else None
        session["prev_mhz"] = nets.fmt_mhz(session["prev_dial_hz"]) if session["prev_dial_hz"] else None
    return {"plans": [nets.plan_summary(p, now) for p in plans], "due": due, "session": session,
            "rig": rig_state(), "link": js8call_link(), "speeds": list(nets.SPEEDS)}


@app.post("/api/nets/plans")
def api_nets_plan_save(body: dict) -> dict:
    try:
        p = nets.validate_plan(body)
    except (nets.NetError, ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    cols = list(p)
    con = db.connect()
    try:
        cur = con.cursor()
        if body.get("id"):
            cur.execute(f"UPDATE net_plans SET {', '.join(c + ' = ?' for c in cols)} WHERE id = ?",
                        [p[c] for c in cols] + [int(body["id"])])
            if not cur.rowcount:
                raise HTTPException(status_code=404, detail="no such net")
            pid = int(body["id"])
        else:
            cur.execute(f"INSERT INTO net_plans ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                        [p[c] for c in cols])
            pid = cur.lastrowid
        con.commit()
    finally:
        con.close()
    return {"id": pid}


@app.delete("/api/nets/plans/{plan_id}")
def api_nets_plan_delete(plan_id: int) -> dict:
    con = db.connect()
    try:
        cur = con.cursor()
        n = cur.execute("DELETE FROM net_plans WHERE id = ?", (plan_id,)).rowcount
        s = nets.get_session(cur)
        if s and s["plan_id"] == plan_id:
            nets.end_session(cur)
        con.commit()
    finally:
        con.close()
    if not n:
        raise HTTPException(status_code=404, detail="no such net")
    return {"ok": True}


@app.post("/api/nets/read-rig")
def api_nets_read_rig() -> dict:
    return {"rig": _read_rig(), "link": js8call_link()}


@app.post("/api/nets/prepare")
def api_nets_prepare(body: NetPrepareIn) -> dict:
    """What a switch / return would change, or a heartbeat's text, plus a
    single-use confirm token. Changes nothing."""
    now = datetime.now(timezone.utc)
    con = db.connect()
    try:
        cur = con.cursor()
        plan = _plan(cur, body.plan_id)
        session = nets.get_session(cur)
    finally:
        con.close()
    if body.action == "heartbeat":
        with STATUS_LOCK:
            grid = (STATUS.get("my_grid") or "")[:4].upper()
        text = tx.check_text(f"@HB HEARTBEAT {grid}".strip())
        token, exp = tx_pending.add(text, now, f"net-hb:{plan['id']}")
        return {"kind": "tx", "token": token, "expires_at": exp.isoformat(), "source": f"net-hb:{plan['id']}",
                "warnings": [f"Heartbeat while on {plan['name']} (every {plan['heartbeat_min']} min)."],
                **_tx_preview(text)}
    rig = _read_rig(1.5)
    if body.action == "switch":
        target = plan
        title = f"Switch to {plan['name']}?"
    else:
        if not session or session["plan_id"] != plan["id"] or not session.get("prev_dial_hz"):
            raise HTTPException(status_code=409, detail="no earlier frequency to return to")
        target = {"dial_hz": session["prev_dial_hz"], "offset_hz": session["prev_offset_hz"],
                  "speed": session["prev_speed"]}
        title = f"{plan['name']} is over. Return to {nets.fmt_mhz(session['prev_dial_hz'])}?"
    ch = nets.changes(target, rig)
    payload = {"action": body.action, "plan_id": plan["id"], "occurrence": body.occurrence,
               "dial_hz": target["dial_hz"], "offset_hz": target.get("offset_hz"), "speed": target.get("speed")}
    warnings = []
    qa = _quiet_for_net(plan, body.action, warnings)
    if qa:
        payload["quiet"] = qa
        ch = ch + [{"what": s["what"], "from": s["from"], "to": s["to"]} for s in qa["steps"]]
    token, exp = tx_pending.add(f"QSY {plan['name']}", now, f"net:{body.action}", payload)
    if js8call_link()["state"] != "ok":
        warnings.append("JS8Call link is not OK; the change may not arrive.")
    if not ch:
        warnings.append("Already there: nothing would change.")
    return {"kind": "net", "token": token, "expires_at": exp.isoformat(), "title": title, "changes": ch,
            "quiet": bool(qa),
            "rig": rig, "warnings": warnings, "group_name": plan.get("group_name"), "notes": plan.get("notes")}


def _quiet_for_net(plan: dict, action: str, warnings: list) -> Optional[dict]:
    """Quiet mode steps to add to a net switch (plan has the quiet box) or a Return (quiet is on).
    None when there is nothing to do; reasons go into warnings."""
    con = db.connect()
    try:
        q = quiet.state(con.cursor())
    finally:
        con.close()
    if action == "switch" and not plan.get("quiet"):
        return None
    if action == "return" and not q:
        return None
    try:
        cfg = _read_js8_config(1.5)
    except tx.TxError:
        cfg = None
    if cfg is None:
        warnings.append("JS8Call did not answer STATION.GET_CONFIG, so quiet mode is left out of this change"
                        + (" (Restore it from the Net log tab later)." if action == "return" else "."))
        return None
    if action == "switch":
        if q:
            warnings.append(f"Quiet mode is already on (since {q['since'][11:16]}Z).")
            return None
        steps = quiet.plan(cfg, "on")
        if not steps:
            warnings.append("Quiet mode: auto reply and HB networking are already off.")
            return None
        return {"action": "on", "steps": steps, "config": cfg}
    # Return: put back what was on (no steps still ends quiet mode)
    return {"action": "off", "steps": quiet.plan(cfg, "off", q["saved"]), "config": cfg}


def _apply_quiet(qp: dict, now: datetime, cur) -> tuple[Optional[str], list, Optional[dict], str]:
    """Send the quiet-mode steps, read back, save or clear the saved state, log it.
    Returns (error, missed, config after, description)."""
    error = None
    try:
        for st in qp["steps"]:
            send_js8call(st["command"], st["value"])
            time.sleep(0.15)
        after = _read_js8_config(2.0) if qp["steps"] else qp["config"]
    except tx.TxError as exc:
        error, after = str(exc), None
    missed = quiet.check(after, qp["steps"]) if after is not None else []
    if after is None and error is None:
        error = "JS8Call did not confirm the new settings"
    desc = ("Quiet mode on: " if qp["action"] == "on" else "Quiet mode off: ") + (
        ", ".join(f"{s['what']} {s['to']}" for s in qp["steps"]) or "nothing to change")
    tx.log_tx(cur, now, desc, "config", f"quiet:{qp['action']}",
              "sent" if error is None and not missed else f"error: {error or '; '.join(missed)}")
    if error is None:
        if qp["action"] == "on":
            quiet.enter(cur, qp["config"], now, qp.get("log_id"))
        elif not missed:
            quiet.leave(cur)
    print(f"[js8-tracker] {desc}", flush=True)
    return error, missed, after, desc


class QsyIn(BaseModel):
    freq: str


@app.post("/api/rig/prepare-qsy")
def api_rig_prepare_qsy(body: QsyIn) -> dict:
    """A by-hand frequency change (offset and speed stay as they are), as a
    confirm token for /api/nets/apply. Changes nothing."""
    now = datetime.now(timezone.utc)
    try:
        hz = nets.parse_freq(body.freq)
    except nets.NetError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    rig = _read_rig(1.5)
    con = db.connect()
    try:
        session = nets.get_session(con.cursor())
    finally:
        con.close()
    ch = nets.changes({"dial_hz": hz}, rig)
    token, exp = tx_pending.add(f"QSY {nets.fmt_mhz(hz)}", now, "net:manual", {"action": "manual", "dial_hz": hz})
    warnings = []
    if js8call_link()["state"] != "ok":
        warnings.append("JS8Call link is not OK; the change may not arrive.")
    if not ch:
        warnings.append("Already there: nothing would change.")
    if session and not session.get("return_handled"):
        warnings.append("A net switch is active; its Return will still go back to the frequency from before the net.")
    return {"kind": "net", "token": token, "expires_at": exp.isoformat(),
            "title": f"Change frequency to {nets.fmt_mhz(hz)} ({nets.ham_band(hz)})?",
            "changes": ch, "rig": rig, "warnings": warnings}


@app.get("/api/rig/recent")
def api_rig_recent() -> dict:
    con = db.connect()
    try:
        return {"items": nets.recent_freqs(con.cursor())}
    finally:
        con.close()


@app.delete("/api/rig/recent/{dial_hz}")
def api_rig_recent_delete(dial_hz: int) -> dict:
    con = db.connect()
    try:
        gone = nets.forget_freq(con.cursor(), dial_hz)
        con.commit()
    finally:
        con.close()
    if not gone:
        raise HTTPException(status_code=404, detail="not in the list")
    return {"ok": True}


@app.post("/api/nets/apply")
def api_nets_apply(body: NetApplyIn) -> dict:
    """Redeem a confirm token: send RIG.SET_FREQ / MODE.SET_SPEED, record the session."""
    now = datetime.now(timezone.utc)
    try:
        pending = tx_pending.take(body.token, now, kind="net")
    except tx.TxError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    pl = pending.payload or {}
    if not pending.source.startswith("net:") or not pl:
        raise HTTPException(status_code=409, detail="that confirmation is not for a frequency change")
    rig_before = rig_state()
    error = None
    try:
        params = {"DIAL": int(pl["dial_hz"])}
        if pl.get("offset_hz") is not None:
            params["OFFSET"] = int(pl["offset_hz"])
        send_js8call("RIG.SET_FREQ", "", params)
        if pl.get("speed") is not None:
            send_js8call("MODE.SET_SPEED", "", {"SPEED": int(pl["speed"])})
    except tx.TxError as exc:
        error = str(exc)
    desc = (f"{'Return' if pl['action'] == 'return' else 'QSY'} to {nets.fmt_mhz(pl['dial_hz'])}"
            + (f" offset {pl['offset_hz']}" if pl.get("offset_hz") is not None else "")
            + (f" {nets.SPEED_NAMES[pl['speed']]}" if pl.get("speed") is not None else ""))
    con = db.connect()
    try:
        cur = con.cursor()
        manual = pl["action"] == "manual"          # by hand: no net plan, no session
        plan = {"id": "manual", "name": "by hand"} if manual else _plan(cur, pl["plan_id"])
        tx.log_tx(cur, now, f"{desc} ({plan['name']})", "qsy", f"net:{plan['id']}",
                  "sent" if error is None else f"error: {error}")
        quiet_missed = []
        if error is None and pl.get("quiet"):
            qerr, quiet_missed, _, _ = _apply_quiet(pl["quiet"], now, cur)
            if qerr:
                quiet_missed = [qerr]
        if error is None and manual:
            nets.remember_freq(cur, pl["dial_hz"], now)
        elif error is None:
            if pl["action"] == "switch":
                nets.start_session(cur, plan, rig_before, now)
                nets.mark_handled(cur, plan["id"], pl.get("occurrence"), now)
            else:
                nets.end_session(cur)
        con.commit()
    finally:
        con.close()
    if error:
        raise HTTPException(status_code=502, detail=error)
    print(f"[js8-tracker] {desc} ({plan['name']})", flush=True)
    return {"ok": True, "rig": _read_rig(2.0), "quiet_missed": quiet_missed}


@app.post("/api/nets/skip")
def api_nets_skip(body: NetPrepareIn) -> dict:
    now = datetime.now(timezone.utc)
    con = db.connect()
    try:
        cur = con.cursor()
        _plan(cur, body.plan_id)
        if body.action == "switch":
            nets.mark_handled(cur, body.plan_id, body.occurrence, now)
        elif body.action == "return":
            nets.end_session(cur)                     # stay where we are
        else:
            nets.note_heartbeat(cur, now)
        con.commit()
    finally:
        con.close()
    return {"ok": True}


# ---- CoT output to ATAK / WinTAK / iTAK (off until switched on) ----

COT_CONFIG_PATH = Path(__file__).parent / "cot_config.json"
COT_TICK_SECONDS = 30
COT_STATION_MINUTES = 60
cot_bridge = cot.CotBridge(COT_CONFIG_PATH)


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


def _cot_worker() -> None:
    time.sleep(10)
    last_err = None
    while True:
        try:
            if cot_bridge.config["enabled"]:
                now = datetime.now(timezone.utc)
                cot_bridge.tick(_cot_points(now), now)
                if cot_bridge.last_error != last_err and cot_bridge.last_error:
                    print(f"[js8-tracker] CoT send failed: {cot_bridge.last_error}", flush=True)
                last_err = cot_bridge.last_error
        except Exception as exc:
            print(f"[js8-tracker] CoT worker: {exc}", flush=True)
        time.sleep(COT_TICK_SECONDS)


class CotConfigIn(BaseModel):
    enabled: Optional[bool] = None
    target: Optional[str] = None
    host: Optional[str] = None
    port: Optional[int] = None
    stations: Optional[bool] = None
    stale_hours: Optional[float] = None


@app.get("/api/cot")
def api_cot_status() -> dict:
    return cot_bridge.status()


@app.post("/api/cot")
def api_cot_config(body: CotConfigIn) -> dict:
    try:
        cot_bridge.set_config({k: v for k, v in body.model_dump().items() if v is not None})
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return cot_bridge.status()


@app.post("/api/cot/test")
def api_cot_test() -> dict:
    """Send one short-lived point at our grid, enabled or not, to check the link."""
    with STATUS_LOCK:
        grid = STATUS.get("my_grid") or ""
    ll = geo.grid_to_latlon(grid) if grid else None
    if not ll:
        raise HTTPException(status_code=409, detail="own grid unknown: set it in Settings first")
    now = datetime.now(timezone.utc)
    ok = cot_bridge.send_point(cot.test_point(ll[0], ll[1], now), now)
    return {"ok": ok, **cot_bridge.status()}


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


def _space_weather_worker() -> None:
    time.sleep(8)
    while True:
        try:
            refresh_space_weather()
        except Exception as exc:
            print(f"[js8-tracker] space weather worker: {exc}", flush=True)
        time.sleep(SPACE_WEATHER_REFRESH_MIN * 60)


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


def _coverage_worker() -> None:
    time.sleep(5)
    last_trim = 0.0
    while True:
        sync_coverage()
        sync_forms()
        if time.time() - last_trim > 3600:
            last_trim = time.time()
            try:
                n = tilecache.trim()
                if n:
                    print(f"[js8-tracker] tile cache: trimmed {n} least used tiles", flush=True)
            except Exception as exc:
                print(f"[js8-tracker] tile cache trim failed: {exc}", flush=True)
        time.sleep(COVERAGE_SYNC_S)


@app.get("/tiles/{z}/{x}/{y}.png")
def tile(z: int, x: int, y: int) -> Response:
    """OSM tile from the local cache, fetched once if missing (only tiles the map shows)."""
    data = tilecache.get(z, x, y)
    if data is None:
        return Response(status_code=404)
    return Response(content=data, media_type="image/png", headers={"Cache-Control": "max-age=86400"})


def _file_info(path) -> dict:
    p = Path(path)
    try:
        st = p.stat()
        return {"path": str(p), "exists": True, "size": st.st_size, "age": time.time() - st.st_mtime}
    except OSError:
        return {"path": str(p), "exists": False}


@app.get("/api/health")
def api_health() -> dict:
    """Everything the tracker depends on, checked now. Read only."""
    import shutil
    now = datetime.now(timezone.utc)
    snap: dict = {"link": js8call_link(), "rig": rig_state(), "build": BUILD_TAG}
    with STATUS_LOCK:
        snap["last_event_at"] = STATUS.get("last_event_at")
        rig_at = STATUS.get("rig_read_at")
        snap["lookup_hits"] = STATUS.get("lookup_hits", 0)
        snap["lookup_errors"] = STATUS.get("lookup_errors", 0)
    snap["rig_read_age"] = time.time() - rig_at if rig_at else None
    snap["lookup_queue"] = _lookup_queue.qsize()
    con = db.connect()
    try:
        cur = con.cursor()
        snap["decodes_10m"] = cur.execute("SELECT COUNT(*) FROM events WHERE timestamp >= ?",
                                          ((now - timedelta(minutes=10)).isoformat(),)).fetchone()[0]
        snap["decodes_60m"] = cur.execute("SELECT COUNT(*) FROM events WHERE timestamp >= ?",
                                          ((now - timedelta(minutes=60)).isoformat(),)).fetchone()[0]
        last = cur.execute("SELECT MAX(timestamp) FROM events").fetchone()[0]
        if last and (not snap["last_event_at"] or last > snap["last_event_at"]):
            snap["last_event_at"] = last           # survives a tracker restart
        sess = nets.get_session(cur)
        if sess:
            r = cur.execute("SELECT name, dial_hz FROM net_plans WHERE id = ?", (sess["plan_id"],)).fetchone()
            if r:
                snap["session"] = {"plan_name": r[0], "plan_dial_hz": r[1]}
        snap["space_weather"] = spaceweather.current(cur, now)
        snap["quiet"] = quiet.state(cur)
        act = netlog.active(cur)
        if act:
            snap["netlog"] = {"group": act["group"], "count": netlog.checkins(cur, act, _tx_context()[0], now)["count"]}
    finally:
        con.close()
    snap["alltxt"] = _file_info(alltxt.DEFAULT_PATH)
    snap["directed"] = _file_info(mcforms.DIRECTED_PATH)
    snap["coverage"] = _coverage_state.get("last") or {}
    snap["dt"] = health.decode_dt(Path(alltxt.DEFAULT_PATH), now)
    snap["ntp"] = health.ntp_synced()
    snap["tiles"] = {k: v for k, v in tilecache.stats().items() if k in ("tiles", "bytes", "online")}
    try:
        snap["db_bytes"] = Path(db.DB_PATH).stat().st_size
        snap["disk_free"] = shutil.disk_usage(Path(db.DB_PATH).resolve().parent).free
    except OSError:
        pass
    snap["uptime_s"] = (now - datetime.fromisoformat(STARTED_AT)).total_seconds()
    return health.evaluate(snap, now)


@app.get("/api/backups")
def api_backups() -> dict:
    return {"items": backup.listing(), "dir": str(backup.BACKUP_DIR), "keep": backup.KEEP}


@app.post("/api/backup")
def api_backup_create() -> dict:
    """Make a backup now (consistent copy; decodes keep arriving). Restore is command-line only."""
    try:
        p = backup.create(build=BUILD_TAG)
    except (backup.BackupError, OSError, sqlite3.Error) as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    print(f"[js8-tracker] backup made: {p.name}", flush=True)
    return {"ok": True, "name": p.name, "bytes": p.stat().st_size}


@app.get("/api/tiles")
def api_tiles() -> dict:
    return tilecache.stats()


@app.delete("/api/tiles")
def api_tiles_clear() -> dict:
    return {"ok": True, "deleted": tilecache.clear()}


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


class QuietPrepareIn(BaseModel):
    action: Literal["on", "off"]
    log_id: Optional[int] = None


class QuietApplyIn(BaseModel):
    token: str


@app.get("/api/quiet")
def api_quiet() -> dict:
    """Quiet mode state, and JS8Call's current settings if it answers."""
    con = db.connect()
    try:
        q = quiet.state(con.cursor())
    finally:
        con.close()
    try:
        cfg = _read_js8_config(1.5)
    except tx.TxError:
        cfg = None
    return {"quiet": q, "config": {k: cfg.get(k) for k, _, _ in quiet.SWITCHES} if cfg else None,
            "labels": {k: label for k, _, label in quiet.SWITCHES}}


@app.post("/api/quiet/prepare")
def api_quiet_prepare(body: QuietPrepareIn) -> dict:
    """What quiet mode on / restore would change, as a confirm token. Changes nothing."""
    now = datetime.now(timezone.utc)
    try:
        cfg = _read_js8_config(2.0)
    except tx.TxError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    if cfg is None:
        raise HTTPException(status_code=503, detail="JS8Call did not answer STATION.GET_CONFIG "
                            "(needs JS8Call 3.x with the API on): nothing can be changed from here")
    con = db.connect()
    try:
        q = quiet.state(con.cursor())
    finally:
        con.close()
    warnings = []
    if body.action == "off" and not q:
        raise HTTPException(status_code=409, detail="quiet mode is not on")
    steps = quiet.plan(cfg, body.action, q["saved"] if q else None)
    if body.action == "on" and q:
        warnings.append(f"Quiet mode is already on since {q['since'][11:16]}Z; Restore will still put back what was on before that.")
    if not steps:
        warnings.append("Nothing to change: " + ("all of these are already off." if body.action == "on"
                                                   else "nothing was on before quiet mode."))
    token, exp = tx_pending.add("quiet " + body.action, now, f"quiet:{body.action}",
                                {"action": body.action, "steps": steps, "log_id": body.log_id, "config": cfg})
    title = ("Quiet mode for the net: turn these off in JS8Call?" if body.action == "on"
             else "End quiet mode: put these back on in JS8Call?")
    return {"kind": "quiet", "token": token, "expires_at": exp.isoformat(), "title": title,
            "changes": [{"what": s["what"], "from": s["from"], "to": s["to"]} for s in steps],
            "warnings": warnings}


@app.post("/api/quiet/apply")
def api_quiet_apply(body: QuietApplyIn) -> dict:
    """Redeem a quiet-mode token: send the setters, read the state back, save or clear."""
    now = datetime.now(timezone.utc)
    try:
        pending = tx_pending.take(body.token, now, kind="quiet")
    except tx.TxError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    pl = pending.payload or {}
    con = db.connect()
    try:
        error, missed, after, _ = _apply_quiet(pl, now, con.cursor())
        con.commit()
    finally:
        con.close()
    if error:
        raise HTTPException(status_code=502, detail=error)
    return {"ok": not missed, "missed": missed,
            "config": {k: after.get(k) for k, _, _ in quiet.SWITCHES} if after else None}


class NetLogStartIn(BaseModel):
    group: str
    back_min: int = 0
    title: Optional[str] = None


class NetLogPatchIn(BaseModel):
    title: Optional[str] = None
    notes: Optional[str] = None


class NetLogMarkIn(BaseModel):
    call: str
    action: Literal["add", "strike", "clear"]
    note: Optional[str] = None


def _netlog_db(fn, commit: bool = False):
    con = db.connect()
    try:
        try:
            out = fn(con.cursor())
        except netlog.NetLogError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        if commit:
            con.commit()
        return out
    finally:
        con.close()


def _netlog_one(cur, log_id: int) -> dict:
    log = netlog.get(cur, log_id)
    if not log:
        raise HTTPException(status_code=404, detail="no such net log")
    return netlog.checkins(cur, log, _tx_context()[0], datetime.now(timezone.utc))


@app.get("/api/netlog")
def api_netlog() -> dict:
    def run(cur):
        act = netlog.active(cur)
        group = None
        sess = nets.get_session(cur)
        if sess:
            r = cur.execute("SELECT group_name FROM net_plans WHERE id = ?", (sess["plan_id"],)).fetchone()
            group = r[0] if r and r[0] else None
        return {"active": netlog.checkins(cur, act, _tx_context()[0], datetime.now(timezone.utc)) if act else None,
                "logs": netlog.listing(cur), "plan_group": group}
    return _netlog_db(run)


@app.get("/api/netlog/{log_id}")
def api_netlog_get(log_id: int) -> dict:
    return _netlog_db(lambda cur: _netlog_one(cur, log_id))


@app.post("/api/netlog/start")
def api_netlog_start(body: NetLogStartIn) -> dict:
    log_id = _netlog_db(lambda cur: netlog.start(cur, body.group, datetime.now(timezone.utc), body.back_min, body.title),
                        commit=True)
    return {"ok": True, "id": log_id}


@app.post("/api/netlog/{log_id}/stop")
def api_netlog_stop(log_id: int) -> dict:
    _netlog_db(lambda cur: netlog.stop(cur, log_id, datetime.now(timezone.utc)), commit=True)
    return {"ok": True}


@app.patch("/api/netlog/{log_id}")
def api_netlog_patch(log_id: int, body: NetLogPatchIn) -> dict:
    _netlog_db(lambda cur: netlog.update(cur, log_id, body.title, body.notes), commit=True)
    return {"ok": True}


@app.delete("/api/netlog/{log_id}")
def api_netlog_delete(log_id: int) -> dict:
    if not _netlog_db(lambda cur: netlog.delete(cur, log_id), commit=True):
        raise HTTPException(status_code=404, detail="no such net log")
    return {"ok": True}


@app.post("/api/netlog/{log_id}/mark")
def api_netlog_mark(log_id: int, body: NetLogMarkIn) -> dict:
    def run(cur):
        _netlog_one(cur, log_id)
        netlog.mark(cur, log_id, body.call, body.action, datetime.now(timezone.utc), body.note)
    _netlog_db(run, commit=True)
    return {"ok": True}


@app.get("/api/netlog/{log_id}/export", response_class=PlainTextResponse)
def api_netlog_export(log_id: int, anonymize: bool = Query(default=False)) -> PlainTextResponse:
    data = _netlog_db(lambda cur: _netlog_one(cur, log_id))
    return PlainTextResponse(netlog.format_log(data, _tx_context()[0], anonymize))


@app.get("/api/forms")
def api_forms(days: float = Query(default=30, gt=0, le=3650), form: Optional[str] = None,
              limit: int = Query(default=300, ge=1, le=2000)) -> dict:
    forms = mcforms.load_forms()
    con = db.connect()
    try:
        cur = con.cursor()
        rows = mcforms.listing(cur, forms, days=days, form_id=form, limit=limit)
        counts = cur.execute("""SELECT form_id, COUNT(*) FROM mc_forms WHERE last_heard >= ?
                                GROUP BY form_id ORDER BY COUNT(*) DESC""",
                             ((datetime.now(timezone.utc) - timedelta(days=days)).isoformat(),)).fetchall()
    finally:
        con.close()
    return {"forms": rows, "by_form": [{"id": f, "n": n, "title": (forms.get(f) or {}).get("title")} for f, n in counts],
            "folder": str(mcforms.FORMS_DIR), "folder_forms": len(forms)}


class WatchAddIn(BaseModel):
    kind: Literal["call", "group", "keyword"]
    value: str
    note: Optional[str] = None
    sound: bool = False


class WatchPatchIn(BaseModel):
    sound: Optional[bool] = None
    enabled: Optional[bool] = None
    note: Optional[str] = None


class WatchSeenIn(BaseModel):
    ids: Optional[list[int]] = None      # none: all


@app.get("/api/watch")
def api_watch(limit: int = Query(default=100, ge=1, le=500)) -> dict:
    con = db.connect()
    try:
        cur = con.cursor()
        h = watch.hits(cur, limit=limit)
        new = cur.execute("SELECT COUNT(*) FROM watch_hits WHERE seen = 0").fetchone()[0]
        return {"items": watch.items(cur), "hits": h, "new": new,
                "new_sound": [x["id"] for x in h if not x["seen"] and x["sound"]]}
    finally:
        con.close()


@app.post("/api/watch")
def api_watch_add(body: WatchAddIn) -> dict:
    con = db.connect()
    try:
        try:
            item_id = watch.add(con.cursor(), body.kind, body.value, datetime.now(timezone.utc), body.note, body.sound)
        except watch.WatchError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        con.commit()
    finally:
        con.close()
    return {"ok": True, "id": item_id}


@app.patch("/api/watch/{item_id}")
def api_watch_patch(item_id: int, body: WatchPatchIn) -> dict:
    con = db.connect()
    try:
        watch.update(con.cursor(), item_id, body.sound, body.enabled, body.note)
        con.commit()
    finally:
        con.close()
    return {"ok": True}


@app.delete("/api/watch/{item_id}")
def api_watch_delete(item_id: int) -> dict:
    con = db.connect()
    try:
        gone = watch.remove(con.cursor(), item_id)
        con.commit()
    finally:
        con.close()
    if not gone:
        raise HTTPException(status_code=404, detail="no such watch item")
    return {"ok": True}


@app.post("/api/watch/seen")
def api_watch_seen(body: WatchSeenIn) -> dict:
    con = db.connect()
    try:
        n = watch.mark_seen(con.cursor(), body.ids)
        con.commit()
    finally:
        con.close()
    return {"ok": True, "marked": n}


class HbSettingsIn(BaseModel):
    repeat_min: Optional[int] = None
    grid_chars: Optional[int] = None


class HbPrepareIn(BaseModel):
    repeat: bool = False          # opened by the repeat timer (the dialog offers Skip)


@app.get("/api/hb")
def api_hb() -> dict:
    my_call, my_grid = _tx_context()[:2]
    con = db.connect()
    try:
        out = hb.overview(con.cursor(), my_call, my_grid, datetime.now(timezone.utc))
        q = quiet.state(con.cursor())
    finally:
        con.close()
    if q:                                        # quiet mode: no heartbeat prompts during the net
        out["due"] = False
        out["quiet_since"] = q["since"]
    return out


@app.post("/api/hb/settings")
def api_hb_settings(body: HbSettingsIn) -> dict:
    con = db.connect()
    try:
        try:
            st = hb.save_settings(con.cursor(), body.repeat_min, body.grid_chars)
        except hb.HbError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        con.commit()
    finally:
        con.close()
    return st


@app.post("/api/hb/prepare")
def api_hb_prepare(body: HbPrepareIn) -> dict:
    """A heartbeat as a transmit confirmation. Sends nothing."""
    now = datetime.now(timezone.utc)
    my_call, my_grid = _tx_context()[:2]
    con = db.connect()
    try:
        cur = con.cursor()
        st = hb.settings(cur)
        last = hb.last_sent(cur, st)
    finally:
        con.close()
    try:
        text = tx.check_text(hb.text_for(my_grid, st["grid_chars"]))
    except (hb.HbError, tx.TxError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    source = "hb:repeat" if body.repeat else "hb"
    token, exp = tx_pending.add(text, now, source)
    warnings = []
    if last:
        mins = (now - datetime.fromisoformat(last)).total_seconds() / 60
        if mins < 10:
            warnings.append(f"Your last heartbeat went out {int(mins)} min ago (JS8Call's own HB timer counts too).")
    if body.repeat:
        warnings.append(f"Repeat every {st['repeat_min']} min. Skip waits for the next slot.")
    return {"kind": "tx", "token": token, "expires_at": exp.isoformat(), "source": source,
            "warnings": warnings, **_tx_preview(text)}


@app.post("/api/hb/skip")
def api_hb_skip() -> dict:
    con = db.connect()
    try:
        hb.skip(con.cursor(), datetime.now(timezone.utc))
        con.commit()
    finally:
        con.close()
    return {"ok": True}


@app.get("/api/replies")
def api_replies(limit: int = Query(default=30, ge=1, le=200), all: bool = False) -> dict:
    now = datetime.now(timezone.utc)
    con = db.connect()
    try:
        items = coverage.replies(con.cursor(), _tx_context()[0], now, limit=limit, include_all=all)
    finally:
        con.close()
    return {"items": items, "sync": _coverage_state}


@app.get("/api/coverage")
def api_coverage(days: float = Query(default=7, gt=0, le=3650), band: Optional[str] = None,
                 vs_usual: bool = False) -> dict:
    my_call, my_grid = _tx_context()[:2]
    con = db.connect()
    try:
        d = coverage.coverage(con.cursor(), my_call, my_grid, datetime.now(timezone.utc), days=days, band=band or None,
                              vs_usual=vs_usual)
    finally:
        con.close()
    d["sync"] = _coverage_state
    return d


class ManualSpaceWeather(BaseModel):
    sfi: Optional[float] = None
    k: Optional[float] = None


@app.get("/api/propagation")
def api_propagation(minutes: int = Query(default=60, ge=5, le=1440)) -> dict:
    with STATUS_LOCK:
        my_call = STATUS.get("my_call") or MYCALL
        my_grid = STATUS.get("my_grid") or None
    now = datetime.now(timezone.utc)
    con = db.connect()
    try:
        cur = con.cursor()
        sw = spaceweather.current(cur, now)
        ahead = spaceweather.outlook(cur, now)
        heard = spaceweather.heard_here(cur, my_call, my_grid, minutes, now)
    finally:
        con.close()
    me = geo.grid_to_latlon(my_grid) if my_grid else None
    sun = spaceweather.sun_times(me[0], me[1], now) if me else None
    return {
        "space_weather": sw,
        "outlook": ahead,
        "band_guide": spaceweather.band_guide(sw.get("sfi"), sw.get("k")),
        "sun": sun,
        "my_grid": my_grid,
        "heard": heard,
        "heard_minutes": minutes,
        "last_fetch": dict(_sw_last_fetch),
    }


@app.post("/api/propagation/manual")
def api_propagation_manual(body: ManualSpaceWeather) -> dict:
    if body.sfi is None and body.k is None:
        raise HTTPException(status_code=422, detail="give a solar flux, a K index, or both")
    con = db.connect()
    try:
        spaceweather.record(con.cursor(), body.sfi, body.k, None, "manual", datetime.now(timezone.utc))
        con.commit()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    finally:
        con.close()
    return {"ok": True}


@app.post("/api/propagation/refresh")
def api_propagation_refresh() -> dict:
    return refresh_space_weather()


@app.get("/api/map/reports")
def api_map_reports(
    minutes: int = Query(default=360, ge=1, le=43200),
    band: Optional[str] = Query(default=None),
    until: Optional[str] = Query(default=None, description="ISO time; window ends here (replay)"),
    limit: int = Query(default=500, ge=1, le=2000),
) -> dict:
    """Reports that carry a location (or JAM reports placed at the sender), for the map."""
    end = datetime.now(timezone.utc)
    if until:
        try:
            end = datetime.fromisoformat(until.replace("Z", "+00:00"))
            if end.tzinfo is None:
                end = end.replace(tzinfo=timezone.utc)
            end = end.astimezone(timezone.utc)   # stored timestamps are UTC strings
        except ValueError:
            raise HTTPException(status_code=400, detail="until must be an ISO time")
    start = end - timedelta(minutes=minutes)
    clauses = ["lat IS NOT NULL", "timestamp >= ?", "timestamp <= ?"]
    params: list = [start.isoformat(), end.isoformat()]
    if band:
        clauses.append("(band = ? OR band IS NULL)")
        params.append(band)
    params.append(limit)
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            f"SELECT * FROM tactical_reports WHERE {' AND '.join(clauses)} ORDER BY timestamp DESC LIMIT ?",
            params,
        ).fetchall()
        items = [_report_row_to_dict(r) for r in rows]
    finally:
        con.close()
    return {"items": items}


@app.get("/api/tactical/reports")
def api_tactical_reports(
    minutes: int = Query(default=360, ge=1, le=10080),
    band: Optional[str] = Query(default=None),
    report_type: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict:
    """Structured tactical reports (SITREP, SALUTE, POSREP, SPOT, CHECK-IN, WX)."""
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        cur = con.cursor()
        base_clauses, base_params = _window_band_where(minutes, band)
        base_where = ("WHERE " + " AND ".join(base_clauses)) if base_clauses else ""

        cur.execute(
            f"SELECT report_type, COUNT(*) AS cnt FROM tactical_reports {base_where} GROUP BY report_type",
            base_params,
        )
        counts_by_type = {r["report_type"]: r["cnt"] for r in cur.fetchall()}

        clauses = list(base_clauses)
        params = list(base_params)
        if report_type and report_type.upper() != "ALL":
            clauses.append("report_type = ?")
            params.append(report_type.upper())

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(limit)
        cur.execute(
            f"SELECT * FROM tactical_reports {where} ORDER BY timestamp DESC LIMIT ?",
            params,
        )
        items = [_report_row_to_dict(r) for r in cur.fetchall()]
    finally:
        con.close()

    return {
        "items": items,
        "counts_by_type": counts_by_type,
    }


@app.get("/api/tactical/nets")
def api_tactical_nets(
    minutes: int = Query(default=360, ge=1, le=10080),
    band: Optional[str] = Query(default=None),
) -> list[dict]:
    """Tactical net switcher & net control rosters."""
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        cur = con.cursor()
        return _build_nets_payload(cur, minutes, band)
    finally:
        con.close()


@app.post("/api/tactical/nets/{name}")
def api_tactical_net_update(name: str, body: NetConfigUpdate) -> dict:
    """Locally pin/unpin a net, designate Net Control Station, or save notes."""
    net_name = _normalize_net_name(name)
    now = utc_now()
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        cur = con.cursor()
        cur.execute("SELECT * FROM net_configs WHERE group_name = ?", (net_name,))
        existing = cur.fetchone()
        pinned = (
            (1 if body.pinned else 0)
            if body.pinned is not None
            else (existing["pinned"] if existing else 0)
        )
        net_control = (
            (body.net_control.strip().upper() or None)
            if body.net_control is not None
            else (existing["net_control"] if existing else None)
        )
        notes = (
            body.notes.strip()
            if body.notes is not None
            else (existing["notes"] if existing else "")
        )
        cur.execute("""
            INSERT INTO net_configs (group_name, pinned, net_control, notes, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(group_name) DO UPDATE SET
                pinned = excluded.pinned,
                net_control = excluded.net_control,
                notes = excluded.notes,
                updated_at = excluded.updated_at
        """, (net_name, pinned, net_control, notes, now))
        con.commit()
    finally:
        con.close()

    return {
        "name": net_name,
        "pinned": bool(pinned),
        "net_control": net_control,
        "notes": notes,
        "updated_at": now,
    }


class StationConfig(BaseModel):
    callsign: str
    grid: str = ""


@app.post("/api/config/station")
def api_config_station(cfg: StationConfig) -> dict:
    """Set our own callsign and (optionally) grid from the Settings panel."""
    return apply_station_config(cfg.callsign, cfg.grid)


@app.get("/api/config")
def api_config_get() -> dict:
    """Return current user-editable config."""
    return {
        "mycall": MYCALL,
        "grid_override": MY_GRID_OVERRIDE,
        "udp_port": UDP_PORT,
        "http_port": HTTP_PORT,
        "js8call_api_port": JS8CALL_API_PORT,
        "fcc_db_available": FCC_DB_PATH.exists(),
        "ca_db_available": CA_DB_PATH.exists(),
        "db_prune_events_days": DB_PRUNE_EVENTS_DAYS,
        "db_prune_stations_days": DB_PRUNE_STATIONS_DAYS,
        "db_prune_interval_hours": DB_PRUNE_INTERVAL_HOURS,
    }


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    """Browsers ask for /favicon.ico on their own; serve the tracker logo."""
    return FileResponse(str(Path(__file__).parent / "static" / "favicon.ico"), media_type="image/x-icon")


# Vendored Leaflet and D3 (no CDN needed, works offline)
app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")


@app.get("/")
def root():
    return FileResponse(str(Path(__file__).parent / "js8_tracker_ui.html"))


# ============================================================
# Self-check (Phase 1 cases + Phase 2 DB round-trip)
# ============================================================





# ============================================================
# Entry point
# ============================================================

if __name__ == "__main__":
    init_db()

    # Initialize HamQTH lookup
    hamqth_user, hamqth_pass = load_hamqth_credentials()
    if hamqth_user and hamqth_pass:
        _hamqth_client = HamQTHClient(hamqth_user, hamqth_pass)
        print(f"[js8-tracker] HamQTH credentials loaded for user: {hamqth_user}", flush=True)
    else:
        print(f"[js8-tracker] WARNING: HamQTH credentials not found.", flush=True)
        print(f"[js8-tracker]   Expected: {HAMQTH_CRED_FILE}", flush=True)
        print(f"[js8-tracker]   Or set env vars HAMQTH_USER / HAMQTH_PASS", flush=True)
        print(f"[js8-tracker]   Lookup disabled — grids from transmitted text only.", flush=True)

    lookup_thread = threading.Thread(target=_lookup_worker, daemon=True, name="lookup-worker")
    lookup_thread.start()

    prune_thread = threading.Thread(target=_prune_worker, daemon=True, name="prune-worker")
    prune_thread.start()

    # Register own station in DB and look up grid on startup
    with STATUS_LOCK:
        STATUS["my_call"] = MYCALL
    print(f"[js8-tracker] local callsign: {MYCALL}", flush=True)
    _register_local_station()
    threading.Thread(target=_own_grid_worker, daemon=True, name="own-grid").start()

    if FCC_DB_PATH.exists():
        print(f"[js8-tracker] FCC offline database: {FCC_DB_PATH}", flush=True)
        with STATUS_LOCK:
            STATUS["fcc_db_available"] = True
    else:
        print(f"[js8-tracker] FCC offline database not found. Run: python3 setup_fcc_db.py", flush=True)

    if CA_DB_PATH.exists():
        print(f"[js8-tracker] Canada offline database: {CA_DB_PATH}", flush=True)
        with STATUS_LOCK:
            STATUS["ca_db_available"] = True
    else:
        print(f"[js8-tracker] Canada offline database not found (optional). Run: python3 setup_canada_db.py", flush=True)

    print(f"[js8-tracker] build tag: {BUILD_TAG}", flush=True)
    print(f"[js8-tracker] starting HTTP on {HTTP_HOST}:{HTTP_PORT}", flush=True)
    print(f"[js8-tracker] UDP forward enabled: {FORWARD_UDP_ENABLED}", flush=True)

    threading.Thread(target=_assembler_expiry_worker, daemon=True, name="assembler-expiry").start()
    threading.Thread(target=_space_weather_worker, daemon=True, name="space-weather").start()
    threading.Thread(target=_coverage_worker, daemon=True, name="coverage").start()
    threading.Thread(target=_cot_worker, daemon=True, name="cot-out").start()
    api_thread = threading.Thread(target=js8call_api_listener, daemon=True, name="js8call-api")
    api_thread.start()

    listener_thread = threading.Thread(target=udp_listener, daemon=True)
    listener_thread.start()

    # Free the port if something is still holding it
    import socket as _socket
    _test = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    _test.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
    try:
        _test.bind((HTTP_HOST, HTTP_PORT))
        _test.close()
    except OSError:
        import sys
        if os.name == "nt":
            print(f"[js8-tracker] Port {HTTP_PORT} is already in use. Stop the existing process or change HTTP_PORT.", flush=True)
            sys.exit(1)
        print(f"[js8-tracker] Port {HTTP_PORT} in use — attempting to free it...", flush=True)
        import subprocess
        result = subprocess.run(["fuser", "-k", f"{HTTP_PORT}/tcp"],
                                capture_output=True, text=True)
        if result.returncode == 0:
            import time as _time; _time.sleep(0.5)
            print(f"[js8-tracker] Port {HTTP_PORT} freed.", flush=True)
        else:
            print(f"[js8-tracker] Could not free port {HTTP_PORT}. Try: fuser -k {HTTP_PORT}/tcp", flush=True)
            sys.exit(1)

    if os.name == "nt":
        uvicorn.run(app, host=HTTP_HOST, port=HTTP_PORT, timeout_graceful_shutdown=1)
    else:
        # Create HTTP socket with SO_REUSEADDR so the port is freed immediately on exit
        http_sock = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
        http_sock.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
        http_sock.bind((HTTP_HOST, HTTP_PORT))
        http_sock.set_inheritable(True)
        uvicorn.run(app, fd=http_sock.fileno(), timeout_graceful_shutdown=1)
