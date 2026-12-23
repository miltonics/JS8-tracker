"""Receive side: the JS8Call UDP JSON API (port 2239) and the WSJT-X decode
stream (port 2237), fragment and frame assembly, and turning packets into events.
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Optional

import db
from models import CONF_LOW, EventType, ParsedEvent, utc_now
import tx
from parsing import (
    freq_to_band,
    AssembledMessage,
    FragmentBuffer,
    FrameAssembler,
    GRID_RE,
    classify_line,
    parse_wsjtx_packet,
)

import core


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
    if not core.FORWARD_UDP_ENABLED:
        return
    import socket
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.sendto(packet, (core.FORWARD_UDP_HOST, core.FORWARD_UDP_PORT))
    finally:
        sock.close()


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
        core.note_drop()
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
    core.store_event(event)
    print(f"[js8-tracker] assembled: {format_cli_event(event)}", flush=True)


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
        core._grid_cache.put(callsign, grid)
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
            core._grid_cache.put(call, grid.upper())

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

        core.store_event(event)
        print(f"[js8-tracker] api {ptype}: {format_cli_event(event)}", flush=True)

    elif ptype == "RIG.FREQ":
        # Answer to RIG.GET_FREQ (also sent by JS8Call when the dial changes)
        with core.STATUS_LOCK:
            if params.get("DIAL"):
                core.STATUS["current_dial_freq_hz"] = params["DIAL"]
                core.STATUS["current_band"] = freq_to_band(params["DIAL"])
            if params.get("OFFSET") is not None:
                core.STATUS["current_offset"] = params["OFFSET"]
            core.STATUS["rig_read_dial"] = params.get("DIAL")      # 0: JS8Call has no dial (dialcheck.py)
            core.STATUS["rig_read_at"] = time.time()

    elif ptype == "MODE.SPEED":
        if params.get("SPEED") is not None:
            with core.STATUS_LOCK:
                core.STATUS["current_speed"] = params["SPEED"]
                core.STATUS["speed_read_at"] = time.time()

    elif ptype in ("STATION.CONFIG", "STATION.SET_AUTO_REPLY", "STATION.SET_JS8HB", "STATION.SET_HBACK",
                   "STATION.SET_HB_TIMER"):
        # GET_CONFIG answer, or a setter echoing the new state (quiet mode)
        with core._js8_api_lock:
            cfg = dict(core._js8_api_peer.get("config") or {})
            cfg.update({k: v for k, v in params.items() if k != "_ID"})
            core._js8_api_peer["config"] = cfg
            if ptype == "STATION.CONFIG":
                core._js8_api_peer["config_at"] = time.time()

    elif ptype == "STATION.CALLSIGN":
        # Answer to our STATION.GET_CALLSIGN link probe
        with core._js8_api_lock:
            core._js8_api_peer["probe_reply"] = (time.time(), value)

    elif ptype == "STATION.STATUS":
        # Track selected station and current frequency
        selected = params.get("SELECTED", "").strip()
        dial = params.get("DIAL")
        if params.get("SPEED") is not None:
            with core.STATUS_LOCK:
                core.STATUS["current_speed"] = params.get("SPEED")
        if params.get("OFFSET") is not None:
            with core.STATUS_LOCK:
                core.STATUS["current_offset"] = params.get("OFFSET")
        if selected:
            with core.STATUS_LOCK:
                core.STATUS["_selected_station"] = selected
        if dial:
            band = freq_to_band(dial)
            with core.STATUS_LOCK:
                core.STATUS["current_dial_freq_hz"] = dial
                core.STATUS["current_band"] = band

    elif ptype == "TX.TEXT":
        # Box text: the answer to a key-up probe (which of our sends went out), or a read
        core.note_box_text(value, params.get("_ID"))
        core.ptt_probe_answer(value, params.get("_ID"))

    elif ptype == "TX.QUEUE_DEPTH":
        core.note_queue_depth(params.get("DEPTH"))

    elif ptype == "RIG.PTT_STATUS":
        core.note_ptt_status(params.get("PTT"))

    elif ptype == "RX.FREE_OFFSETS":
        core.note_free_offsets(params)

    elif ptype == "RIG.TX_HALT":
        core.note_halt()

    elif ptype == "RIG.PTT":
        ptt_on = params.get("PTT", False)
        if ptt_on:
            core.on_ptt(time.time())
            with core.STATUS_LOCK:
                selected = core.STATUS.get("_selected_station", "")
            if selected and selected != core.MYCALL:
                # We're transmitting to `selected` — create outbound connection
                now = utc_now()
                synthetic = ParsedEvent(
                    id=str(uuid.uuid4()),
                    timestamp=now,
                    raw_text=f"{core.MYCALL}: {selected} TX",
                    event_type=EventType.DIRECTED_CALL.value,
                    source_station=core.MYCALL,
                    target_station=selected if not selected.startswith("@") else None,
                    group_name=selected if selected.startswith("@") else None,
                    snr=None,
                    hearing_layer="direct",
                    confidence="medium",
                    grid_in_text=None,
                    parser_note="outbound TX via JS8Call API",
                )
                core.store_event(synthetic)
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


def js8call_api_listener() -> None:
    """Listen on JS8Call UDP JSON API (port 2239)."""
    import socket as _socket
    sock = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
    sock.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
    try:
        sock.bind((core.JS8CALL_API_HOST, core.JS8CALL_API_PORT))
        print(f"[js8-tracker] JS8Call API listening on {core.JS8CALL_API_HOST}:{core.JS8CALL_API_PORT}", flush=True)
        with core.STATUS_LOCK:
            core.STATUS["js8call_api_connected"] = True
    except OSError as e:
        print(f"[js8-tracker] WARNING: could not bind JS8Call API port {core.JS8CALL_API_PORT}: {e}", flush=True)
        print(f"[js8-tracker]   Grid lookups and TX detection disabled from API.", flush=True)
        return

    core._js8_api_sock = sock     # send_js8call() replies through this socket
    while True:
        try:
            data, addr = sock.recvfrom(65535)
            with core._js8_api_lock:
                core._js8_api_peer.update(addr=addr, at=time.time())
            with core.STATUS_LOCK:
                core.STATUS["js8call_api_packets"] += 1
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
    sock.bind((core.UDP_HOST, core.UDP_PORT))
    print(f"[js8-tracker] UDP listening on {core.UDP_HOST}:{core.UDP_PORT}", flush=True)

    while True:
        packet, _addr = sock.recvfrom(65535)
        maybe_forward_udp(packet)

        parse_result = parse_wsjtx_packet(packet)
        core.note_packet(parse_result)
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
            core.note_drop()
            continue

        core.store_event(event)
        print(format_cli_event(event), flush=True)
