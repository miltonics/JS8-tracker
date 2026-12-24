"""SQLite storage layer for JS8-tracker.

Everything that writes the tracker tables lives here: schema creation,
pruning, and the station / connection / group / tactical upserts that run
for every stored event. Nothing in this module starts threads or touches
the lookup queue or the status counters; the backend wraps store_event()
for that.
"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from models import (
    CONF_HIGH,
    CONF_LOW,
    CONF_MED,
    EventType,
    ParsedEvent,
)
import geo
import holding
import spaceweather
import tx
import nets
import coverage
import hb
import watch
import mcforms
import commstat
import netlog
import quiet
import autoquiet
import mesh
import sdr
from parsing import canonical_call
from tactical_parser import extract_tactical

DB_PATH = "js8_tracker_phase2.db"


DB_PRUNE_EVENTS_DAYS      = 7   # keep events for this many days


DB_PRUNE_CONNECTIONS_DAYS = 7   # prune connections not seen for this long


DB_PRUNE_STATIONS_DAYS    = 30  # prune stations not heard for this long


DB_PRUNE_INTERVAL_HOURS   = 1   # how often to run pruning
DB_PRUNE_HELD_DAYS        = 14  # held-message tracking outlives the events behind it

# JS8Call's decode log, read once to backfill held-message tracking
from alltxt import DEFAULT_PATH as ALLTXT_PATH  # noqa: E402


GRID_SOURCE_PRIORITY = ["transmitted", "reported", "lookup", "inferred", "unknown"]


CONNECTION_BASE_WEIGHTS: dict[str, float] = {
    "heartbeat_direct":  1.0,
    "activity_direct":   1.0,
    "directed_message":  0.9,
    "directed_ack":      0.9,
    "directed_query":    0.9,
    "directed_info":     0.9,
    "directed_grid":     0.9,
    "directed_status":   0.9,
    "directed_relay":    0.9,
    "directed_hearing":        0.9,  # explicit confirmed hearing
    "directed_hearing_query":  0.7,
    "directed_call":     0.8,
    "heartbeat_report":  0.8,
    "snr_report":        0.8,
    "broadcast_group":   0.7,
    "activity_inferred": 0.3,
    "broadcast_cq":      0.5,
    "unknown":           0.2,
}


WEIGHT_INCREMENT = 0.05   # per repeat


WEIGHT_CAP = 1.0


def connect() -> sqlite3.Connection:
    """Open the tracker database. Reads DB_PATH at call time so tests can redirect it."""
    return sqlite3.connect(DB_PATH, timeout=15)   # long ALL.TXT reads commit in batches; wait, don't fail


def init_db() -> None:
    con = connect()
    try:
        cur = con.cursor()
        # WAL: readers and writers stop blocking each other (the decode feed, lookups,
        # space weather and the ALL.TXT reader all write). Persistent; a no-op once set.
        cur.execute("PRAGMA journal_mode=WAL")

        # ---- Phase 1 table (unchanged) ----
        cur.execute("""
            CREATE TABLE IF NOT EXISTS events (
                id TEXT PRIMARY KEY,
                timestamp TEXT NOT NULL,
                raw_text TEXT NOT NULL,
                event_type TEXT NOT NULL,
                source_station TEXT,
                target_station TEXT,
                group_name TEXT,
                snr INTEGER,
                hearing_layer TEXT NOT NULL,
                confidence TEXT NOT NULL,
                grid_in_text TEXT,
                parser_note TEXT,
                dial_freq_hz INTEGER,
                band TEXT,
                tactical_type TEXT,
                priority TEXT NOT NULL DEFAULT 'normal',
                missing_parts TEXT,
                rx_snr INTEGER,
                offset_hz INTEGER
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_events_timestamp ON events(timestamp DESC)")
        # Migration for existing DBs — must run before creating index on band
        for col in [
            ("dial_freq_hz", "INTEGER"),
            ("band", "TEXT"),
            ("tactical_type", "TEXT"),
            ("priority", "TEXT DEFAULT 'normal'"),
            ("missing_parts", "TEXT"),
            ("rx_snr", "INTEGER"),
            ("offset_hz", "INTEGER"),
        ]:
            try:
                cur.execute(f"ALTER TABLE events ADD COLUMN {col[0]} {col[1]}")
            except Exception:
                pass
        try:
            cur.execute("CREATE INDEX IF NOT EXISTS idx_events_band ON events(band)")
        except Exception:
            pass

        # ---- Team roster: stations the operator chose to follow ----
        cur.execute("""
            CREATE TABLE IF NOT EXISTS team_members (
                callsign TEXT PRIMARY KEY,
                name TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                added_at TEXT NOT NULL
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_events_source ON events(source_station, timestamp)")

        # ---- Phase 2: stations ----
        cur.execute("""
            CREATE TABLE IF NOT EXISTS stations (
                callsign TEXT PRIMARY KEY,
                best_grid TEXT,
                best_grid_source TEXT NOT NULL DEFAULT 'unknown',
                last_heard_at TEXT,
                last_snr INTEGER,
                snr_min INTEGER,
                snr_max INTEGER,
                hearing_layer TEXT NOT NULL DEFAULT 'inferred',
                confidence TEXT NOT NULL DEFAULT 'low',
                event_count INTEGER NOT NULL DEFAULT 0,
                active_groups TEXT NOT NULL DEFAULT '',
                is_local INTEGER NOT NULL DEFAULT 0,
                grid_status TEXT NOT NULL DEFAULT 'pending',
                last_band TEXT,
                last_dial_freq_hz INTEGER
            )
        """)
        # Migration: add grid_status if upgrading from older schema
        try:
            cur.execute("ALTER TABLE stations ADD COLUMN grid_status TEXT NOT NULL DEFAULT 'pending'")
        except Exception:
            pass  # column already exists
        for col in [("last_band", "TEXT"), ("last_dial_freq_hz", "INTEGER")]:
            try:
                cur.execute(f"ALTER TABLE stations ADD COLUMN {col[0]} {col[1]}")
            except Exception:
                pass

        # ---- Phase 2: station_grids ----
        cur.execute("""
            CREATE TABLE IF NOT EXISTS station_grids (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                callsign TEXT NOT NULL,
                grid TEXT NOT NULL,
                source TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                confidence TEXT NOT NULL,
                UNIQUE(callsign, grid, source)
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_grids_callsign ON station_grids(callsign)")

        # ---- Phase 2: connections ----
        cur.execute("""
            CREATE TABLE IF NOT EXISTS connections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL,
                target TEXT NOT NULL,
                target_type TEXT NOT NULL DEFAULT 'station',
                connection_type TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                count INTEGER NOT NULL DEFAULT 1,
                last_snr INTEGER,
                weight REAL NOT NULL DEFAULT 0.5,
                hearing_layer TEXT NOT NULL DEFAULT 'inferred',
                confidence TEXT NOT NULL DEFAULT 'low',
                UNIQUE(source, target, connection_type)
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_conn_source ON connections(source)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_conn_target ON connections(target)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_conn_last_seen ON connections(last_seen_at DESC)")

        # ---- Phase 2: groups ----
        cur.execute("""
            CREATE TABLE IF NOT EXISTS groups (
                name TEXT PRIMARY KEY,
                last_activity_at TEXT,
                active_station_count INTEGER NOT NULL DEFAULT 0,
                event_count INTEGER NOT NULL DEFAULT 0,
                confidence TEXT NOT NULL DEFAULT 'low'
            )
        """)

        # ---- Tactical Phase 1: reports, store-and-forward inbox, net configs ----
        cur.execute("""
            CREATE TABLE IF NOT EXISTS tactical_reports (
                id TEXT PRIMARY KEY,
                event_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                report_type TEXT NOT NULL,
                from_call TEXT,
                to_call TEXT,
                group_name TEXT,
                priority TEXT NOT NULL DEFAULT 'normal',
                grid TEXT,
                summary TEXT,
                fields_json TEXT NOT NULL DEFAULT '{}',
                raw_text TEXT NOT NULL,
                band TEXT
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tac_reports_ts ON tactical_reports(timestamp DESC)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tac_reports_type ON tactical_reports(report_type)")
        # Where a report puts itself on the map (v0.6.2)
        report_cols = {r[1] for r in cur.execute("PRAGMA table_info(tactical_reports)")}
        added_location = False
        for col, typ in (("lat", "REAL"), ("lon", "REAL"), ("loc_source", "TEXT"), ("loc_text", "TEXT")):
            if col not in report_cols:
                cur.execute(f"ALTER TABLE tactical_reports ADD COLUMN {col} {typ}")
                added_location = col == "lat" or added_location

        cur.execute("""
            CREATE TABLE IF NOT EXISTS tactical_messages (
                id TEXT PRIMARY KEY,
                event_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                kind TEXT NOT NULL,
                from_call TEXT,
                to_call TEXT,
                relay_call TEXT,
                group_name TEXT,
                msg_ref TEXT,
                body TEXT,
                priority TEXT NOT NULL DEFAULT 'normal',
                status TEXT NOT NULL DEFAULT 'observed',
                band TEXT
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tac_msgs_ts ON tactical_messages(timestamp DESC)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tac_msgs_to ON tactical_messages(to_call)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tac_msgs_kind ON tactical_messages(kind)")

        cur.execute("""
            CREATE TABLE IF NOT EXISTS net_configs (
                group_name TEXT PRIMARY KEY,
                pinned INTEGER NOT NULL DEFAULT 0,
                net_control TEXT,
                notes TEXT,
                updated_at TEXT NOT NULL
            )
        """)

        # ---- Overheard store-and-forward (see holding.py) ----
        if holding.init_schema(cur):
            _backfill_holding(cur)

        if added_location:
            _backfill_reports(cur)

        spaceweather.init_schema(cur)
        tx.init_schema(cur)
        nets.init_schema(cur)
        coverage.init_schema(cur)
        hb.init_schema(cur)
        watch.init_schema(cur)
        mcforms.init_schema(cur)
        commstat.init_schema(cur)
        netlog.init_schema(cur)
        quiet.init_schema(cur)
        autoquiet.init_schema(cur)
        mesh.init_schema(cur)
        sdr.init_schema(cur)

        con.commit()
    finally:
        con.close()


def _backfill_holding(cur: sqlite3.Cursor) -> None:
    """First run on an existing database: fill held-message tracking from
    JS8Call's ALL.TXT (whole frames), else from stored events. A brand-new
    database has nothing to backfill."""
    cur.execute("SELECT 1 FROM events LIMIT 1")
    if cur.fetchone() is None:
        return
    path = ALLTXT_PATH
    try:
        if path and path.exists():
            n = holding.rebuild_from_log(cur, path, days=DB_PRUNE_HELD_DAYS)
            print(f"[js8-tracker] held messages: backfilled {n} store-and-forward steps from {path}",
                  flush=True)
            return
    except Exception as exc:
        print(f"[js8-tracker] held messages: ALL.TXT backfill failed ({exc}); using stored events", flush=True)
    holding.rebuild(cur)


def prune_db() -> int:
    """Delete rows older than the configured retention windows.

    Returns the total number of rows deleted across all tables.
    """
    now = datetime.now(timezone.utc)
    event_cutoff      = (now - timedelta(days=DB_PRUNE_EVENTS_DAYS)).isoformat()
    conn_cutoff       = (now - timedelta(days=DB_PRUNE_CONNECTIONS_DAYS)).isoformat()
    station_cutoff    = (now - timedelta(days=DB_PRUNE_STATIONS_DAYS)).isoformat()

    total_deleted = 0
    con = connect()
    try:
        cur = con.cursor()

        cur.execute("DELETE FROM events WHERE timestamp < ?", (event_cutoff,))
        total_deleted += cur.rowcount

        cur.execute("DELETE FROM tactical_reports WHERE timestamp < ?", (event_cutoff,))
        total_deleted += cur.rowcount

        cur.execute("DELETE FROM tactical_messages WHERE timestamp < ?", (event_cutoff,))
        total_deleted += cur.rowcount

        cur.execute("DELETE FROM connections WHERE last_seen_at < ?", (conn_cutoff,))
        total_deleted += cur.rowcount

        cur.execute(
            "DELETE FROM groups WHERE last_activity_at < ?",
            (conn_cutoff,),
        )
        total_deleted += cur.rowcount

        # Prune stations that haven't been heard recently (never prune own station)
        cur.execute(
            "DELETE FROM stations WHERE last_heard_at < ? AND is_local = 0",
            (station_cutoff,),
        )
        total_deleted += cur.rowcount

        held_cutoff = (now - timedelta(days=DB_PRUNE_HELD_DAYS)).isoformat()
        total_deleted += holding.prune(cur, held_cutoff)
        spaceweather.prune(cur)
        watch.prune(cur, now)
        total_deleted += mesh.prune(cur, now)
        total_deleted += sdr.prune(cur, now)

        # Cascade: remove grids for stations that no longer exist
        cur.execute(
            "DELETE FROM station_grids WHERE callsign NOT IN (SELECT callsign FROM stations)"
        )
        total_deleted += cur.rowcount

        con.commit()
    finally:
        con.close()

    return total_deleted


def grid_source_rank(source: str) -> int:
    """Lower rank = higher priority. Unknown/missing = worst."""
    try:
        return GRID_SOURCE_PRIORITY.index(source)
    except ValueError:
        return len(GRID_SOURCE_PRIORITY)


def grid_source_beats(new_source: str, current_source: str) -> bool:
    """Return True if new_source is strictly better than current_source."""
    return grid_source_rank(new_source) < grid_source_rank(current_source)


EVENT_TO_CONNECTION_TYPE: dict[str, str] = {
    "heartbeat_direct":  "heard",
    "heartbeat_report":  "reported_heard",
    "snr_report":        "reported_heard",
    "directed_message":  "directed",
    "directed_ack":      "ack",
    "directed_query":    "query",
    "directed_info":     "info",
    "directed_grid":     "grid",
    "directed_status":   "status",
    "directed_relay":    "directed",
    "directed_hearing":        "reported_heard",
    "directed_hearing_query":  "query",
    "directed_call":     "directed",
    "broadcast_group":   "broadcast",
    "broadcast_cq":      "broadcast",
    "activity_direct":   "heard",
    "activity_inferred": "inferred",
    "unknown":           "inferred",
}


def upsert_station(con: sqlite3.Connection, callsign: str, event: ParsedEvent, role: str) -> None:
    """
    role: "source" | "target" — determines which hearing_layer/confidence applies.
    For the source station the hearing is always 'direct' for A:B messages
    (A is the one transmitting); for the target it matches event.hearing_layer.
    """
    if canonical_call(callsign) != callsign:
        return  # not a clean callsign; never create a station for it
    now = event.timestamp
    snr = event.snr if role == "target" else None

    # Determine hearing layer for this station in this event
    station_layer = "direct" if role == "source" else event.hearing_layer

    cur = con.cursor()
    cur.execute("SELECT * FROM stations WHERE callsign = ?", (callsign,))
    row = cur.fetchone()

    if row is None:
        # New station
        active_groups = event.group_name if (event.group_name and role == "source") else ""
        initial_grid_status = "found" if event.grid_in_text else "pending"
        cur.execute("""
            INSERT INTO stations
                (callsign, best_grid, best_grid_source, last_heard_at,
                 last_snr, snr_min, snr_max, hearing_layer, confidence,
                 event_count, active_groups, is_local, grid_status,
                 last_band, last_dial_freq_hz)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, 0, ?, ?, ?)
        """, (
            callsign,
            event.grid_in_text,
            "transmitted" if event.grid_in_text else "unknown",
            now,
            snr, snr, snr,
            station_layer,
            event.confidence,
            active_groups,
            initial_grid_status,
            event.band, event.dial_freq_hz,
        ))
    else:
        # Existing station — selective update
        cols = ["callsign", "best_grid", "best_grid_source", "last_heard_at",
                "last_snr", "snr_min", "snr_max", "hearing_layer", "confidence",
                "event_count", "active_groups", "is_local"]
        r = dict(zip(cols, row))

        new_best_grid = r["best_grid"]
        new_best_grid_source = r["best_grid_source"] or "unknown"

        # Upgrade best_grid if we have a better source
        if event.grid_in_text:
            incoming_source = "transmitted"  # grid found in the decoded text = transmitted
            if new_best_grid is None or grid_source_beats(incoming_source, new_best_grid_source):
                new_best_grid = event.grid_in_text
                new_best_grid_source = incoming_source

        # SNR tracking (only meaningful for the target station)
        new_last_snr = r["last_snr"]
        new_snr_min = r["snr_min"]
        new_snr_max = r["snr_max"]
        if snr is not None:
            new_last_snr = snr
            new_snr_min = min(snr, r["snr_min"]) if r["snr_min"] is not None else snr
            new_snr_max = max(snr, r["snr_max"]) if r["snr_max"] is not None else snr

        # Hearing layer: upgrade toward more direct
        existing_rank = grid_source_rank(r["hearing_layer"])  # reuse priority for layers
        # Actually define layer priority inline
        layer_priority = {"direct": 0, "reported": 1, "inferred": 2}
        new_layer = r["hearing_layer"]
        if layer_priority.get(station_layer, 99) < layer_priority.get(r["hearing_layer"], 99):
            new_layer = station_layer

        # Confidence: keep best seen
        conf_priority = {"high": 0, "medium": 1, "low": 2, "none": 3}
        new_conf = r["confidence"]
        if conf_priority.get(event.confidence, 99) < conf_priority.get(r["confidence"], 99):
            new_conf = event.confidence

        # active_groups: accumulate
        existing_groups = set(g for g in r["active_groups"].split(",") if g)
        if event.group_name and role == "source":
            existing_groups.add(event.group_name)
        new_groups = ",".join(sorted(existing_groups))

        new_grid_status = "found" if new_best_grid else r.get("grid_status", "pending")
        cur.execute("""
            UPDATE stations SET
                best_grid = ?,
                best_grid_source = ?,
                last_heard_at = ?,
                last_snr = ?,
                snr_min = ?,
                snr_max = ?,
                hearing_layer = ?,
                confidence = ?,
                event_count = event_count + 1,
                active_groups = ?,
                grid_status = ?,
                last_band = COALESCE(?, last_band),
                last_dial_freq_hz = COALESCE(?, last_dial_freq_hz)
            WHERE callsign = ?
        """, (
            new_best_grid, new_best_grid_source, now,
            new_last_snr, new_snr_min, new_snr_max,
            new_layer, new_conf, new_groups, new_grid_status,
            event.band, event.dial_freq_hz, callsign,
        ))

    # Always record the grid in station_grids if present
    if event.grid_in_text:
        cur.execute("""
            INSERT INTO station_grids (callsign, grid, source, observed_at, confidence)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(callsign, grid, source) DO UPDATE SET
                observed_at = excluded.observed_at,
                confidence = excluded.confidence
        """, (callsign, event.grid_in_text, "transmitted", now, event.confidence))


def upsert_connection(con: sqlite3.Connection, event: ParsedEvent) -> None:
    """
    Create or update the aggregated connection for this event.
    Only called when both source and target are known, or source + group.
    """
    source = event.source_station
    target = event.target_station or event.group_name
    if not source or not target:
        return

    target_type = "group" if event.group_name and target == event.group_name else "station"
    connection_type = EVENT_TO_CONNECTION_TYPE.get(event.event_type, "inferred")
    base_weight = CONNECTION_BASE_WEIGHTS.get(event.event_type, 0.3)
    now = event.timestamp

    cur = con.cursor()
    cur.execute("""
        SELECT id, count, weight FROM connections
        WHERE source = ? AND target = ? AND connection_type = ?
    """, (source, target, connection_type))
    row = cur.fetchone()

    if row is None:
        cur.execute("""
            INSERT INTO connections
                (source, target, target_type, connection_type,
                 first_seen_at, last_seen_at, count, last_snr, weight,
                 hearing_layer, confidence)
            VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)
        """, (
            source, target, target_type, connection_type,
            now, now, event.snr, base_weight,
            event.hearing_layer, event.confidence,
        ))
    else:
        row_id, count, current_weight = row
        new_count = count + 1
        new_weight = min(WEIGHT_CAP, current_weight + WEIGHT_INCREMENT)
        # Low confidence caps weight below medium-confidence baseline
        if event.confidence == "low":
            new_weight = min(new_weight, 0.5)
        cur.execute("""
            UPDATE connections SET
                last_seen_at = ?,
                count = ?,
                last_snr = COALESCE(?, last_snr),
                weight = ?,
                hearing_layer = ?,
                confidence = ?
            WHERE id = ?
        """, (now, new_count, event.snr, new_weight,
              event.hearing_layer, event.confidence, row_id))


def upsert_group(con: sqlite3.Connection, event: ParsedEvent) -> None:
    """Update the groups table when a broadcast_group event is seen."""
    if not event.group_name:
        return
    name = event.group_name
    now = event.timestamp
    cur = con.cursor()
    cur.execute("SELECT event_count FROM groups WHERE name = ?", (name,))
    row = cur.fetchone()
    if row is None:
        cur.execute("""
            INSERT INTO groups (name, last_activity_at, active_station_count, event_count, confidence)
            VALUES (?, ?, 1, 1, ?)
        """, (name, now, event.confidence))
    else:
        cur.execute("""
            UPDATE groups SET
                last_activity_at = ?,
                event_count = event_count + 1,
                confidence = ?
            WHERE name = ?
        """, (now, event.confidence, name))
        # Recount distinct active stations seen in last 90 min for this group
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=90)).isoformat()
        cur.execute("""
            SELECT COUNT(DISTINCT source_station) FROM events
            WHERE group_name = ? AND timestamp >= ?
        """, (name, cutoff))
        cnt_row = cur.fetchone()
        if cnt_row:
            cur.execute("UPDATE groups SET active_station_count = ? WHERE name = ?",
                        (cnt_row[0], name))


def report_location(
    cur: sqlite3.Cursor,
    report_type: str,
    fields: dict,
    grid_in_text: Optional[str],
    from_call: Optional[str],
) -> tuple[Optional[geo.Location], Optional[str], Optional[str]]:
    """(location, loc_source, loc_text) for a report.

    loc_source is 'report' when the text gives the place (a location field,
    a grid, or lat/lon), or 'sender' for a JAM report with no place, which
    is put at the sender's grid (where the interference was heard).
    """
    for key in ("LOC", "LOCATION", "GRID", "LATLON"):
        text = fields.get(key)
        loc = geo.parse_location(text)
        if loc:
            return loc, "report", text
    loc = geo.parse_location(grid_in_text)
    if loc:
        return loc, "report", grid_in_text
    if report_type == "JAM" and from_call:
        row = cur.execute("SELECT best_grid FROM stations WHERE callsign = ?", (from_call,)).fetchone()
        loc = geo.parse_location(row[0]) if row else None
        if loc:
            return loc, "sender", row[0]
    return None, None, None


def _insert_report(cur, tac, event_id, timestamp, from_call, to_call, group_name,
                   raw_text, grid_in_text, band) -> None:
    loc, loc_source, loc_text = report_location(
        cur, tac.report_type, tac.report_fields, grid_in_text, from_call)
    cur.execute("""
        INSERT INTO tactical_reports (
            id, event_id, timestamp, report_type, from_call, to_call,
            group_name, priority, grid, summary, fields_json, raw_text, band,
            lat, lon, loc_source, loc_text
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        str(uuid.uuid4()), event_id, timestamp, tac.report_type, from_call, to_call,
        group_name, tac.priority, loc.grid if loc else None, tac.report_summary,
        json.dumps(tac.report_fields), raw_text, band,
        loc.lat if loc else None, loc.lon if loc else None, loc_source, loc_text,
    ))


def _backfill_reports(cur: sqlite3.Cursor) -> None:
    """One-time pass when report locations arrive: parse stored events that
    have no report row yet (some predate the report parser), then place
    every report that has a location."""
    added = 0
    rows = cur.execute("""
        SELECT e.id, e.timestamp, e.raw_text, e.source_station, e.target_station,
               e.group_name, e.grid_in_text, e.band
        FROM events e
        WHERE NOT EXISTS (SELECT 1 FROM tactical_reports r WHERE r.event_id = e.id)
    """).fetchall()
    for eid, ts, raw, src, dst, grp, grid_in_text, band in rows:
        tac = extract_tactical(raw, source_station=src, target_station=dst, group_name=grp)
        if tac.report_type:
            _insert_report(cur, tac, eid, ts, src, dst, grp, raw, grid_in_text, band)
            added += 1
    placed = 0
    for rid, rtype, fields_json, src in cur.execute(
        "SELECT id, report_type, fields_json, from_call FROM tactical_reports WHERE lat IS NULL"
    ).fetchall():
        try:
            fields = json.loads(fields_json or "{}")
        except ValueError:
            fields = {}
        loc, loc_source, loc_text = report_location(cur, rtype, fields, None, src)
        if loc:
            cur.execute(
                "UPDATE tactical_reports SET lat = ?, lon = ?, grid = ?, loc_source = ?, loc_text = ? WHERE id = ?",
                (loc.lat, loc.lon, loc.grid, loc_source, loc_text, rid),
            )
            placed += 1
    if added or placed:
        print(f"[js8-tracker] reports: {added} parsed from stored events, {placed} older reports placed",
              flush=True)


def _store_tactical_artifacts(con: sqlite3.Connection, event: ParsedEvent) -> None:
    """Extract and store tactical reports and store-and-forward inbox items."""
    tac = extract_tactical(
        event.raw_text,
        source_station=event.source_station,
        target_station=event.target_station,
        group_name=event.group_name,
    )
    cur = con.cursor()
    if tac.report_type:
        _insert_report(cur, tac, event.id, event.timestamp, event.source_station,
                       event.target_station, event.group_name, event.raw_text,
                       event.grid_in_text, event.band)

    if tac.sf_kind:
        to_call = tac.sf_to_call or event.target_station
        relay_call = (
            event.target_station
            if (tac.sf_kind == "msg_to" and event.target_station and tac.sf_to_call and event.target_station != tac.sf_to_call)
            else None
        )
        status = (
            "stored" if tac.sf_kind == "msg_to"
            else ("bulletin" if tac.sf_kind == "bulletin" else "observed")
        )
        cur.execute("""
            INSERT INTO tactical_messages (
                id, event_id, timestamp, kind, from_call, to_call, relay_call,
                group_name, msg_ref, body, priority, status, band
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            str(uuid.uuid4()),
            event.id,
            event.timestamp,
            tac.sf_kind,
            event.source_station,
            to_call,
            relay_call,
            event.group_name,
            tac.sf_msg_ref,
            tac.sf_body,
            tac.priority,
            status,
            event.band,
        ))
        if tac.sf_kind == "query_msgs" and event.source_station:
            cur.execute("""
                UPDATE tactical_messages
                SET status = 'queried'
                WHERE kind = 'msg_to' AND to_call = ? AND status = 'stored'
            """, (event.source_station,))


def store_event(event: ParsedEvent) -> None:
    """Write one event and its station, connection, group and tactical rows."""
    con = connect()
    try:
        cur = con.cursor()
        cur.execute("""
            INSERT INTO events (
                id, timestamp, raw_text, event_type, source_station, target_station,
                group_name, snr, hearing_layer, confidence, grid_in_text, parser_note,
                dial_freq_hz, band, tactical_type, priority, missing_parts, rx_snr, offset_hz
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            event.id, event.timestamp, event.raw_text, event.event_type,
            event.source_station, event.target_station, event.group_name,
            event.snr, event.hearing_layer, event.confidence,
            event.grid_in_text, event.parser_note,
            event.dial_freq_hz, event.band,
            event.tactical_type, event.priority, event.missing_parts, event.rx_snr, event.offset_hz,
        ))

        # Phase 2: upsert station records
        if event.source_station:
            upsert_station(con, event.source_station, event, "source")
        if event.target_station:
            upsert_station(con, event.target_station, event, "target")

        # Phase 2: upsert connection
        if (event.source_station and
                (event.target_station or event.group_name) and
                event.event_type != EventType.UNKNOWN.value):
            upsert_connection(con, event)

        # HEARING extras: create reported_heard connections for each extra station
        if (event.event_type == EventType.DIRECTED_HEARING.value and
                event.parser_note and event.parser_note.startswith("also heard:")):
            extras = event.parser_note.replace("also heard:", "").strip().split()
            for extra_call in extras:
                extra_call = extra_call.upper()
                # Upsert the extra station as reported
                upsert_station(con, extra_call, event, "target")
                # Create a synthetic connection: source heard extra_call
                from dataclasses import replace as dc_replace
                extra_event = ParsedEvent(
                    id=event.id + f"_extra_{extra_call}",
                    timestamp=event.timestamp,
                    raw_text=event.raw_text,
                    event_type=EventType.DIRECTED_HEARING.value,
                    source_station=event.source_station,
                    target_station=extra_call,
                    group_name=None,
                    snr=None,
                    hearing_layer="reported",
                    confidence="medium",
                    grid_in_text=None,
                    parser_note=None,
                )
                upsert_connection(con, extra_event)

        # Phase 2: upsert group
        if event.group_name:
            upsert_group(con, event)

        # Tactical Phase 1: store reports and store-and-forward items
        _store_tactical_artifacts(con, event)
        holding.record_event(con.cursor(), event.raw_text, event.source_station, event.target_station,
                             event.group_name, event.timestamp, event.band)

        con.commit()
    finally:
        con.close()
