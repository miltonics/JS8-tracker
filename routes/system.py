"""CoT output, propagation, coverage and replies, health, backups, tiles,
station config, and serving the UI."""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

import db
from db import DB_PRUNE_EVENTS_DAYS, DB_PRUNE_INTERVAL_HOURS, DB_PRUNE_STATIONS_DAYS
import cot
import nets
import coverage
import mcforms
import netlog
import quiet
import tilecache
import health
import backup
import alltxt
import geo
import spaceweather
from lookups import CA_DB_PATH, FCC_DB_PATH

import core

router = APIRouter()


class CotConfigIn(BaseModel):
    enabled: Optional[bool] = None
    target: Optional[str] = None
    host: Optional[str] = None
    port: Optional[int] = None
    stations: Optional[bool] = None
    stale_hours: Optional[float] = None


@router.get("/api/cot")
def api_cot_status() -> dict:
    return core.cot_bridge.status()


@router.post("/api/cot")
def api_cot_config(body: CotConfigIn) -> dict:
    try:
        core.cot_bridge.set_config({k: v for k, v in body.model_dump().items() if v is not None})
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return core.cot_bridge.status()


@router.post("/api/cot/test")
def api_cot_test() -> dict:
    """Send one short-lived point at our grid, enabled or not, to check the link."""
    with core.STATUS_LOCK:
        grid = core.STATUS.get("my_grid") or ""
    ll = geo.grid_to_latlon(grid) if grid else None
    if not ll:
        raise HTTPException(status_code=409, detail="own grid unknown: set it in Settings first")
    now = datetime.now(timezone.utc)
    ok = core.cot_bridge.send_point(cot.test_point(ll[0], ll[1], now), now)
    return {"ok": ok, **core.cot_bridge.status()}


@router.get("/tiles/{z}/{x}/{y}.png")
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


@router.get("/api/health")
def api_health() -> dict:
    """Everything the tracker depends on, checked now. Read only."""
    import shutil
    now = datetime.now(timezone.utc)
    snap: dict = {"link": core.js8call_link(), "rig": core.rig_state(), "build": core.BUILD_TAG}
    with core.STATUS_LOCK:
        snap["last_event_at"] = core.STATUS.get("last_event_at")
        rig_at = core.STATUS.get("rig_read_at")
        snap["lookup_hits"] = core.STATUS.get("lookup_hits", 0)
        snap["lookup_errors"] = core.STATUS.get("lookup_errors", 0)
    snap["rig_read_age"] = time.time() - rig_at if rig_at else None
    snap["lookup_queue"] = core._lookup_queue.qsize()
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
            snap["netlog"] = {"group": act["group"], "count": netlog.checkins(cur, act, core._tx_context()[0], now)["count"]}
    finally:
        con.close()
    snap["alltxt"] = _file_info(alltxt.DEFAULT_PATH)
    snap["directed"] = _file_info(mcforms.DIRECTED_PATH)
    snap["coverage"] = core._coverage_state.get("last") or {}
    snap["dt"] = health.decode_dt(Path(alltxt.DEFAULT_PATH), now)
    snap["ntp"] = health.ntp_synced()
    snap["tiles"] = {k: v for k, v in tilecache.stats().items() if k in ("tiles", "bytes", "online")}
    try:
        snap["db_bytes"] = Path(db.DB_PATH).stat().st_size
        snap["disk_free"] = shutil.disk_usage(Path(db.DB_PATH).resolve().parent).free
    except OSError:
        pass
    snap["mesh"] = core.mesh_link.status()
    snap["sdr"] = core.sdr_link.status()
    snap["uptime_s"] = (now - datetime.fromisoformat(core.STARTED_AT)).total_seconds()
    return health.evaluate(snap, now)


@router.get("/api/backups")
def api_backups() -> dict:
    return {"items": backup.listing(), "dir": str(backup.BACKUP_DIR), "keep": backup.KEEP}


@router.post("/api/backup")
def api_backup_create() -> dict:
    """Make a backup now (consistent copy; decodes keep arriving). Restore is command-line only."""
    try:
        p = backup.create(build=core.BUILD_TAG)
    except (backup.BackupError, OSError, sqlite3.Error) as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    print(f"[js8-tracker] backup made: {p.name}", flush=True)
    return {"ok": True, "name": p.name, "bytes": p.stat().st_size}


@router.get("/api/tiles")
def api_tiles() -> dict:
    return tilecache.stats()


@router.delete("/api/tiles")
def api_tiles_clear() -> dict:
    return {"ok": True, "deleted": tilecache.clear()}


@router.get("/api/replies")
def api_replies(limit: int = Query(default=30, ge=1, le=200), all: bool = False) -> dict:
    now = datetime.now(timezone.utc)
    con = db.connect()
    try:
        items = coverage.replies(con.cursor(), core._tx_context()[0], now, limit=limit, include_all=all)
    finally:
        con.close()
    return {"items": items, "sync": core._coverage_state}


@router.get("/api/coverage")
def api_coverage(days: float = Query(default=7, gt=0, le=3650), band: Optional[str] = None,
                 vs_usual: bool = False) -> dict:
    my_call, my_grid = core._tx_context()[:2]
    con = db.connect()
    try:
        d = coverage.coverage(con.cursor(), my_call, my_grid, datetime.now(timezone.utc), days=days, band=band or None,
                              vs_usual=vs_usual)
    finally:
        con.close()
    d["sync"] = core._coverage_state
    return d


class ManualSpaceWeather(BaseModel):
    sfi: Optional[float] = None
    k: Optional[float] = None


@router.get("/api/propagation")
def api_propagation(minutes: int = Query(default=60, ge=5, le=1440)) -> dict:
    with core.STATUS_LOCK:
        my_call = core.STATUS.get("my_call") or core.MYCALL
        my_grid = core.STATUS.get("my_grid") or None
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
        "last_fetch": dict(core._sw_last_fetch),
    }


@router.post("/api/propagation/manual")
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


@router.post("/api/propagation/refresh")
def api_propagation_refresh() -> dict:
    return core.refresh_space_weather()


class StationConfig(BaseModel):
    callsign: str
    grid: str = ""


@router.post("/api/config/station")
def api_config_station(cfg: StationConfig) -> dict:
    """Set our own callsign and (optionally) grid from the Settings panel."""
    return core.apply_station_config(cfg.callsign, cfg.grid)


@router.get("/api/config")
def api_config_get() -> dict:
    """Return current user-editable config."""
    return {
        "mycall": core.MYCALL,
        "grid_override": core.MY_GRID_OVERRIDE,
        "udp_port": core.UDP_PORT,
        "http_port": core.HTTP_PORT,
        "js8call_api_port": core.JS8CALL_API_PORT,
        "fcc_db_available": FCC_DB_PATH.exists(),
        "ca_db_available": CA_DB_PATH.exists(),
        "db_prune_events_days": DB_PRUNE_EVENTS_DAYS,
        "db_prune_stations_days": DB_PRUNE_STATIONS_DAYS,
        "db_prune_interval_hours": DB_PRUNE_INTERVAL_HOURS,
    }


@router.get("/favicon.ico", include_in_schema=False)
def favicon():
    """Browsers ask for /favicon.ico on their own; serve the tracker logo."""
    return FileResponse(str(core.HERE / "static" / "favicon.ico"), media_type="image/x-icon")


@router.get("/")
def root():
    return FileResponse(str(core.HERE / "js8_tracker_ui.html"))
