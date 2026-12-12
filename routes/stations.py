"""Status, events, stations, connections, groups, replay, relays, team, map reports."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone, timedelta
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

import db
import commstat
from models import utc_now
from relay_finder import Hear, HearingGraph, find_relays
import tx
import nets
from parsing import canonical_call
from lookups import CA_DB_PATH, FCC_DB_PATH

import core

router = APIRouter()


# ============================================================
# API routes — Phase 1 (unchanged)
# ============================================================
@router.get("/api/status", response_model=core.StatusResponse)
def api_status() -> core.StatusResponse:
    with core.STATUS_LOCK:
        snapshot = dict(core.STATUS)
    snapshot["lookup_queue_depth"] = core._lookup_queue.qsize()
    return core.StatusResponse(
        app_name="JS8-tracker",
        build_tag=core.BUILD_TAG,
        udp_host=core.UDP_HOST,
        udp_port=core.UDP_PORT,
        http_host=core.HTTP_HOST,
        http_port=core.HTTP_PORT,
        started_at=core.STARTED_AT,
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
        hamqth_configured=(core._hamqth_client is not None),
        my_call=snapshot["my_call"] or core.MYCALL,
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


def _event_row_to_response(row: sqlite3.Row) -> core.EventResponse:
    d = dict(row)
    d["priority"] = d.get("priority") or "normal"
    return core.EventResponse(**d)


@router.get("/api/events", response_model=list[core.EventResponse])
def api_events(
    limit: int = Query(default=100, ge=1, le=1000),
    confidence: Optional[str] = Query(default=None),
    minutes: Optional[int] = Query(default=None),
    types: Optional[str] = Query(default=None),
    band: Optional[str] = Query(default=None),
) -> list[core.EventResponse]:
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
@router.get("/api/stations", response_model=list[core.StationResponse])
def api_stations(
    confidence: Optional[str] = Query(default=None),
    hearing: Optional[str] = Query(default=None),
    active_only: bool = Query(default=False),
    minutes: Optional[int] = Query(default=None),
    band: Optional[str] = Query(default=None),
) -> list[core.StationResponse]:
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
        result.append(core.StationResponse(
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


@router.get("/api/connections", response_model=list[core.ConnectionResponse])
def api_connections(
    confidence: Optional[str] = Query(default=None),
    types: Optional[str] = Query(default=None),
    minutes: Optional[int] = Query(default=None),
    min_weight: Optional[float] = Query(default=None),
) -> list[core.ConnectionResponse]:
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

    return [core.ConnectionResponse(**dict(row)) for row in rows]


@router.get("/api/groups", response_model=list[core.GroupResponse])
def api_groups(
    minutes: Optional[int] = Query(default=None),
) -> list[core.GroupResponse]:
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
            result.append(core.GroupResponse(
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


@router.get("/api/groups/{name}/events", response_model=list[core.EventResponse])
def api_group_events(
    name: str,
    limit: int = Query(default=50, ge=1, le=500),
    minutes: Optional[int] = Query(default=None),
) -> list[core.EventResponse]:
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


@router.get("/api/stations/{callsign}/detail")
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


@router.get("/api/replay/buckets")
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


@router.get("/api/replay/range")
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
            "speed": nets.speed_advice([hear["snr"] if hear else None, heard["snr"] if heard else None]),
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


@router.get("/api/relays/{callsign}")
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
    with core.STATUS_LOCK:
        my_call = core.STATUS.get("my_call") or core.MYCALL
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        graph = load_hearing_graph(con.cursor(), my_call, minutes)
    finally:
        con.close()
    result = find_relays(graph, my_call, target, band=band or None, limit=limit)
    result["window_minutes"] = minutes
    return result


@router.get("/api/team")
def api_team(minutes: int = Query(default=360, ge=1, le=10080)) -> list[dict]:
    """Team roster with last heard, latest check-in/SITREP and per-band reachability."""
    now = datetime.now(timezone.utc)
    with core.STATUS_LOCK:
        my_call = core.STATUS.get("my_call") or core.MYCALL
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


@router.post("/api/team")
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


@router.delete("/api/team/{callsign}")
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


@router.get("/api/map/reports")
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
        items = [core._report_row_to_dict(r) for r in rows]
        con.row_factory = None
        items += commstat.map_items(con.cursor(), start, end, band, limit)
    finally:
        con.close()
    items.sort(key=lambda r: r.get("timestamp") or "", reverse=True)
    return {"items": items[:limit]}
