"""Digest, inbox, reports, net config, held traffic, MCForms and the watchlist."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone, timedelta
from typing import Optional, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

import db
from models import utc_now
from parsing import is_me, same_station
from digest_export import format_digest
import nets
import watch
import mcforms
import commstat

import core

router = APIRouter()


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
        net_reports = [core._report_row_to_dict(r) for r in cur.fetchall()]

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


@router.get("/api/tactical/digest")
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
        reports = [core._report_row_to_dict(r) for r in cur.fetchall()]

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
# Held traffic (overheard store-and-forward, see holding.py)
# ============================================================
HELD_STATUSES = ("stored", "announced", "requested", "delivered", "cleared")


@router.get("/api/holding")
def api_holding(
    minutes: int = Query(default=10080, ge=1, le=20160),
    status: Literal["open", "all"] = Query(default="open"),
    call: Optional[str] = Query(default=None),
) -> dict:
    """Messages stations are holding for others, and who has been checking for mail."""
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    with core.STATUS_LOCK:
        my_call = core.STATUS.get("my_call") or core.MYCALL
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
        r["for_me"] = is_me(r["recipient"], my_call)
        r["for_team"] = r["recipient"] in team
        r["by_me"] = same_station(r["originator"], my_call) or same_station(r["holder"], my_call)
    rows.sort(key=lambda r: (not r["for_me"], not r["for_team"]))   # stable: newest first within each
    return {"window_minutes": minutes, "my_call": my_call, "counts": counts, "messages": rows,
            "queries": queries}


EXPORT_MAX_EVENTS = 20000


@router.get("/api/tactical/digest/export", response_class=PlainTextResponse)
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
    with core.STATUS_LOCK:
        my_call = core.STATUS.get("my_call") or core.MYCALL
    text = format_digest(digest, events, scope=scope, anonymize=anonymize, my_call=my_call)
    return PlainTextResponse(text)


@router.get("/api/tactical/inbox")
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


@router.get("/api/forms")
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
            "folder": str(mcforms.forms_dir()), "folder_forms": len(forms)}


@router.get("/api/statreps")
def api_statreps(days: float = Query(default=7, gt=0, le=3650), group: Optional[str] = None,
                 limit: int = Query(default=500, ge=1, le=2000)) -> dict:
    """CommStat StatReps and alerts heard (receive only), with the RRSR acks for each report."""
    con = db.connect()
    try:
        return commstat.listing(con.cursor(), days=days, group=group, limit=limit)
    finally:
        con.close()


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


@router.get("/api/watch")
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


@router.post("/api/watch")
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


@router.patch("/api/watch/{item_id}")
def api_watch_patch(item_id: int, body: WatchPatchIn) -> dict:
    con = db.connect()
    try:
        watch.update(con.cursor(), item_id, body.sound, body.enabled, body.note)
        con.commit()
    finally:
        con.close()
    return {"ok": True}


@router.delete("/api/watch/{item_id}")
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


@router.post("/api/watch/seen")
def api_watch_seen(body: WatchSeenIn) -> dict:
    con = db.connect()
    try:
        n = watch.mark_seen(con.cursor(), body.ids)
        con.commit()
    finally:
        con.close()
    return {"ok": True, "marked": n}


@router.get("/api/tactical/reports")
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
        items = [core._report_row_to_dict(r) for r in cur.fetchall()]
    finally:
        con.close()

    return {
        "items": items,
        "counts_by_type": counts_by_type,
    }


@router.get("/api/tactical/nets")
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


@router.post("/api/tactical/nets/{name}")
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
