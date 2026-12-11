"""HF predictions (voacapl): the map layer, the station card's path chart and the Prop tab table.

Nothing here transmits or changes JS8Call; these are tracker settings and
calculations only.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

import db
import geo
import spaceweather
import voacap

import core

router = APIRouter()
_queue = voacap.AreaQueue()


class VoacapConfigIn(BaseModel):
    power_w: Optional[float] = None
    noise: Optional[str] = None
    mode: Optional[str] = None


def _my_location() -> tuple[Optional[str], Optional[tuple]]:
    with core.STATUS_LOCK:
        grid = core.STATUS.get("my_grid")
    grid = (core.MY_GRID_OVERRIDE or grid or "").strip()
    return (grid or None), (geo.grid_to_latlon(grid) if grid else None)


def _params(now: datetime) -> dict:
    con = db.connect()
    try:
        est = spaceweather.current(con.cursor(), now).get("ssn_est")
    finally:
        con.close()
    with core.STATUS_LOCK:
        speed = core.STATUS.get("current_speed")
    return voacap.params(voacap.load_config(), speed, now, est)


def _public(p: dict) -> dict:
    return {k: p[k] for k in ("year", "month", "ssn", "ssn_source", "power_w", "noise_name", "mode", "snr")}


def _ready_or_raise() -> tuple[str, tuple]:
    ok, why = voacap.availability()
    if not ok:
        raise HTTPException(503, why)
    grid, tx = _my_location()
    if not tx:
        raise HTTPException(409, "your grid is not known yet: set it in Settings")
    return grid, tx


@router.get("/api/voacap")
def api_voacap() -> dict:
    ok, why = voacap.availability()
    grid, tx = _my_location()
    now = datetime.now(timezone.utc)
    p = _params(now)
    return {
        "available": ok, "reason": why, "config": voacap.load_config(), "params": _public(p),
        "my_grid": grid, "bands": [b for b, _ in voacap.BANDS], "utc_hour": now.hour,
        "noise_options": list(voacap.NOISE), "mode_options": ["auto", *voacap.REQ_SNR],
        "queue": {"waiting": _queue.waiting(), "running": _queue.running,
                  "last_error": _queue.last_error, "last_run_s": _queue.last_run_s},
    }


@router.post("/api/voacap/config")
def api_voacap_config(body: VoacapConfigIn) -> dict:
    cfg = voacap.load_config()
    cfg.update({k: v for k, v in body.model_dump().items() if v is not None})
    try:
        return {"ok": True, "config": voacap.save_config(cfg)}
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/voacap/area")
def api_voacap_area(band: str = Query(...), hour: int = Query(..., ge=0, le=23)) -> dict:
    if band not in voacap.BAND_MHZ:
        raise HTTPException(400, f"band must be one of {', '.join(voacap.BAND_MHZ)}")
    grid, tx = _ready_or_raise()
    p = _params(datetime.now(timezone.utc))
    if p["ssn"] is None:
        raise HTTPException(503, "no sunspot number: run et-voacap's fetch-ssn.sh once, or let the tracker fetch solar data")
    key = voacap.area_key(tx, p, band, hour)
    rel = voacap.cached_area(key)
    base = {"band": band, "hour": hour, "my_grid": grid, "tx": tx, "params": _public(p)}
    if rel is not None:
        return {**base, "ready": True, "grid": voacap.grid_meta(), "rel": rel}
    job = lambda h: {"tx": tx, "label": grid, "p": p, "band": band, "hour": h}
    _queue.request(key, job(hour), urgent=True)
    for k in range(1, 24):                       # then the rest of the day on this band
        h = (hour + k) % 24
        _queue.request(voacap.area_key(tx, p, band, h), job(h), urgent=False)
    return {**base, "ready": False, "running": _queue.running, "waiting": _queue.waiting(),
            "last_error": _queue.last_error}


@router.get("/api/voacap/path/{callsign}")
def api_voacap_path(callsign: str) -> dict:
    grid, tx = _ready_or_raise()
    call = callsign.strip().upper()
    con = db.connect()
    try:
        row = con.execute("SELECT best_grid FROM stations WHERE callsign = ?", (call,)).fetchone()
    finally:
        con.close()
    their = row[0] if row and row[0] else None
    rx = geo.grid_to_latlon(their) if their else None
    if not rx:
        raise HTTPException(404, f"no grid known for {call}")
    p = _params(datetime.now(timezone.utc))
    if p["ssn"] is None:
        raise HTTPException(503, "no sunspot number available")
    if abs(rx[0] - tx[0]) < 0.05 and abs(rx[1] - tx[1]) < 0.05:
        raise HTTPException(409, "same grid as yours: too close to predict")
    try:
        res = voacap.run_path(tx, rx, p)
    except Exception as exc:                     # noqa: BLE001
        raise HTTPException(500, str(exc))
    return {"call": call, "grid": their, "my_grid": grid, "params": _public(p),
            "bands": [b for b, _ in voacap.BANDS], "rel": res["rel"], "muf": res["muf"],
            "utc_hour": datetime.now(timezone.utc).hour}


@router.get("/api/voacap/paths")
def api_voacap_paths(source: str = Query("auto", pattern="^(auto|team|heard)$"),
                     hours: int = Query(6, ge=1, le=168), limit: int = Query(20, ge=1, le=50)) -> dict:
    """The Prop tab table: best band now and the next good window, per station.

    source=team uses the team roster; heard uses stations heard in the last
    `hours`; auto is team when the roster has anyone, else heard.
    """
    grid, tx = _ready_or_raise()
    now = datetime.now(timezone.utc)
    p = _params(now)
    if p["ssn"] is None:
        raise HTTPException(503, "no sunspot number available")
    with core.STATUS_LOCK:
        my_call = (core.STATUS.get("my_call") or core.MYCALL or "").upper()
    con = db.connect()
    try:
        team = con.execute("""SELECT t.callsign, s.best_grid, s.last_heard_at FROM team_members t
                              LEFT JOIN stations s ON s.callsign = t.callsign ORDER BY t.callsign""").fetchall()
        used = source if source != "auto" else ("team" if team else "heard")
        if used == "team":
            rows = team
        else:
            cutoff = (now - timedelta(hours=hours)).isoformat()
            rows = con.execute("""SELECT callsign, best_grid, last_heard_at FROM stations
                                  WHERE last_heard_at >= ? AND best_grid IS NOT NULL AND best_grid != ''
                                  AND callsign != ? ORDER BY last_heard_at DESC LIMIT ?""",
                               (cutoff, my_call, limit)).fetchall()
    finally:
        con.close()
    out = []
    for call, their, last in rows:
        row = {"call": call, "grid": their or None, "last_heard_at": last, "km": None}
        rx = geo.grid_to_latlon(their) if their else None
        if not rx:
            row["error"] = "no grid known"
        elif abs(rx[0] - tx[0]) < 0.05 and abs(rx[1] - tx[1]) < 0.05:
            row["error"] = "same grid as yours"
        else:
            row["km"] = round(spaceweather._km(tx, rx))
            try:
                row.update(voacap.summarize(voacap.run_path(tx, rx, p)["rel"], now.hour))
            except Exception as exc:              # noqa: BLE001
                row["error"] = str(exc)
        out.append(row)
    return {"source": used, "team_size": len(team), "hours": hours, "my_grid": grid, "utc_hour": now.hour,
            "good_rel": voacap.GOOD_REL, "params": _public(p), "rows": out}
