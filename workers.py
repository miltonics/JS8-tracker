"""Background threads started by js8_tracker_backend.main()."""
from __future__ import annotations

import time
from datetime import datetime, timezone

import db
from db import DB_PRUNE_INTERVAL_HOURS, prune_db
from models import utc_now
import tilecache
import voacap
from lookups import resolve_grid

import core
import ingest


def _lookup_worker() -> None:
    """Background thread: drains the lookup queue, calls HamQTH then callook fallback."""
    while True:
        callsign = core._lookup_queue.get()
        try:
            # Check cache first — may already be resolved by a prior event
            found, grid = core._grid_cache.get(callsign)
            if found:
                if grid:
                    core._apply_lookup_grid(callsign, grid, utc_now())
                continue

            # HamQTH, callook, FCC offline, Canada offline (see lookups.py)
            grid, source = resolve_grid(callsign, core._hamqth_client)
            if grid:
                print(f"[js8-tracker] lookup {callsign} -> {grid} ({source})", flush=True)

            # Store result and update DB
            core._grid_cache.put(callsign, grid)
            if grid:
                core._apply_lookup_grid(callsign, grid, utc_now())
            else:
                print(f"[js8-tracker] lookup {callsign} -> not found", flush=True)
                with core.STATUS_LOCK:
                    core.STATUS["lookup_misses"] += 1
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
            core._lookup_queue.task_done()

        time.sleep(0.1)


def _prune_worker() -> None:
    """Background thread: run prune_db() at startup and then every DB_PRUNE_INTERVAL_HOURS."""
    # Brief delay so startup messages print first
    time.sleep(5)
    while True:
        try:
            deleted = prune_db()
            ts = utc_now()
            with core.STATUS_LOCK:
                core.STATUS["last_prune_at"] = ts
                core.STATUS["last_prune_deleted"] = deleted
            if deleted:
                print(f"[js8-tracker] prune: removed {deleted} old rows", flush=True)
        except Exception as exc:
            print(f"[js8-tracker] prune error: {exc}", flush=True)
        time.sleep(DB_PRUNE_INTERVAL_HOURS * 3600)


def _assembler_expiry_worker() -> None:
    """Flush messages whose next frame never arrived."""
    while True:
        time.sleep(2)
        try:
            for msg in ingest._frame_assembler.expire():
                with core.STATUS_LOCK:
                    dial = core.STATUS.get("current_dial_freq_hz")
                ingest._store_assembled(msg, dial)
        except Exception as exc:
            print(f"[js8-tracker] assembler expiry error: {exc}", flush=True)


def _cot_worker() -> None:
    time.sleep(10)
    last_err = None
    while True:
        try:
            if core.cot_bridge.config["enabled"]:
                now = datetime.now(timezone.utc)
                core.cot_bridge.tick(core._cot_points(now), now)
                if core.cot_bridge.last_error != last_err and core.cot_bridge.last_error:
                    print(f"[js8-tracker] CoT send failed: {core.cot_bridge.last_error}", flush=True)
                last_err = core.cot_bridge.last_error
        except Exception as exc:
            print(f"[js8-tracker] CoT worker: {exc}", flush=True)
        time.sleep(core.COT_TICK_SECONDS)


def _space_weather_worker() -> None:
    time.sleep(8)
    while True:
        try:
            core.refresh_space_weather()
        except Exception as exc:
            print(f"[js8-tracker] space weather worker: {exc}", flush=True)
        time.sleep(core.SPACE_WEATHER_REFRESH_MIN * 60)


def _coverage_worker() -> None:
    time.sleep(5)
    last_trim = 0.0
    while True:
        core.sync_coverage()
        core.sync_forms()
        if time.time() - last_trim > 3600:
            last_trim = time.time()
            try:
                n = tilecache.trim()
                if n:
                    print(f"[js8-tracker] tile cache: trimmed {n} least used tiles", flush=True)
                voacap.prune_cache()
            except Exception as exc:
                print(f"[js8-tracker] tile cache trim failed: {exc}", flush=True)
        time.sleep(core.COVERAGE_SYNC_S)


def _auto_quiet_worker() -> None:
    """Net plans with automatic quiet: auto reply / HB off at the start time, back at the end."""
    import autoquiet
    time.sleep(15)
    while True:
        try:
            autoquiet.tick(datetime.now(timezone.utc))
        except Exception as exc:
            print(f"[js8-tracker] auto quiet worker: {exc}", flush=True)
        time.sleep(20)
