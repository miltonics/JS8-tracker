"""JS8-tracker backend: entry point.

Run it with `python3 js8_tracker_backend.py`. It builds the FastAPI app from
the routers in routes/, starts the background threads and serves the UI on
http://127.0.0.1:5000.

Where things live:
  core.py      station config (MYCALL near the top), status, shared services
  ingest.py    JS8Call API (port 2239) and decode stream (port 2237) listeners
  workers.py   background threads (lookups, pruning, coverage, CoT, solar)
  routes/      the HTTP API, one module per area
  static/ui/   the browser UI's CSS and JavaScript

Versioning: 0.phase.feature.patch, 1.0.0 = first stable release
"""
from __future__ import annotations

import os
import threading
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

import core
import localguard
import ingest
import workers
from db import init_db
from lookups import CA_DB_PATH, FCC_DB_PATH, HAMQTH_CRED_FILE, HamQTHClient, load_hamqth_credentials
from routes import mesh as mesh_routes, predict, rig, sdr as sdr_routes, stations, system, tactical, transmit

@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    core.sdr_link.close()                    # hang up on the online SDRs


app = FastAPI(title="JS8-tracker", lifespan=lifespan)

# Only the tracker's own page may use the API: no CORS, Host must be this
# machine, no changes from other web sites (see localguard.py).
localguard.add_hosts([core.HTTP_HOST])
app.add_middleware(localguard.LocalOnlyMiddleware)

for _r in (stations, tactical, transmit, rig, predict, system, mesh_routes, sdr_routes):
    app.include_router(_r.router)

# Vendored Leaflet and D3 plus the UI's own CSS/JS (no CDN, works offline)
app.mount("/static", StaticFiles(directory=str(core.HERE / "static")), name="static")


def main() -> None:
    init_db()

    # Initialize HamQTH lookup
    hamqth_user, hamqth_pass = load_hamqth_credentials()
    if hamqth_user and hamqth_pass:
        core._hamqth_client = HamQTHClient(hamqth_user, hamqth_pass)
        print(f"[js8-tracker] HamQTH credentials loaded for user: {hamqth_user}", flush=True)
    else:
        print(f"[js8-tracker] WARNING: HamQTH credentials not found.", flush=True)
        print(f"[js8-tracker]   Expected: {HAMQTH_CRED_FILE}", flush=True)
        print(f"[js8-tracker]   Or set env vars HAMQTH_USER / HAMQTH_PASS", flush=True)
        print(f"[js8-tracker]   Lookup disabled — grids from transmitted text only.", flush=True)

    lookup_thread = threading.Thread(target=workers._lookup_worker, daemon=True, name="lookup-worker")
    lookup_thread.start()

    prune_thread = threading.Thread(target=workers._prune_worker, daemon=True, name="prune-worker")
    prune_thread.start()

    # Register own station in DB and look up grid on startup
    with core.STATUS_LOCK:
        core.STATUS["my_call"] = core.MYCALL
    print(f"[js8-tracker] local callsign: {core.MYCALL}", flush=True)
    core._register_local_station()
    threading.Thread(target=core._own_grid_worker, daemon=True, name="own-grid").start()

    if FCC_DB_PATH.exists():
        print(f"[js8-tracker] FCC offline database: {FCC_DB_PATH}", flush=True)
        with core.STATUS_LOCK:
            core.STATUS["fcc_db_available"] = True
    else:
        print(f"[js8-tracker] FCC offline database not found. Run: python3 setup_fcc_db.py", flush=True)

    if CA_DB_PATH.exists():
        print(f"[js8-tracker] Canada offline database: {CA_DB_PATH}", flush=True)
        with core.STATUS_LOCK:
            core.STATUS["ca_db_available"] = True
    else:
        print(f"[js8-tracker] Canada offline database not found (optional). Run: python3 setup_canada_db.py", flush=True)

    print(f"[js8-tracker] build tag: {core.BUILD_TAG}", flush=True)
    print(f"[js8-tracker] starting HTTP on {core.HTTP_HOST}:{core.HTTP_PORT}", flush=True)
    print(f"[js8-tracker] UDP forward enabled: {core.FORWARD_UDP_ENABLED}", flush=True)

    threading.Thread(target=workers._assembler_expiry_worker, daemon=True, name="assembler-expiry").start()
    threading.Thread(target=workers._space_weather_worker, daemon=True, name="space-weather").start()
    threading.Thread(target=workers._coverage_worker, daemon=True, name="coverage").start()
    threading.Thread(target=workers._cot_worker, daemon=True, name="cot-out").start()
    threading.Thread(target=workers._auto_quiet_worker, daemon=True, name="auto-quiet").start()
    threading.Thread(target=core.mesh_link.run, daemon=True, name="mesh-in").start()
    threading.Thread(target=core.sdr_link.run, daemon=True, name="sdr-in").start()
    api_thread = threading.Thread(target=ingest.js8call_api_listener, daemon=True, name="js8call-api")
    api_thread.start()

    listener_thread = threading.Thread(target=ingest.udp_listener, daemon=True)
    listener_thread.start()

    # Free the port if something is still holding it
    import socket as _socket
    _test = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    _test.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
    try:
        _test.bind((core.HTTP_HOST, core.HTTP_PORT))
        _test.close()
    except OSError:
        import sys
        if os.name == "nt":
            print(f"[js8-tracker] Port {core.HTTP_PORT} is already in use. Stop the existing process or change core.HTTP_PORT.", flush=True)
            sys.exit(1)
        print(f"[js8-tracker] Port {core.HTTP_PORT} in use — attempting to free it...", flush=True)
        import subprocess
        result = subprocess.run(["fuser", "-k", f"{core.HTTP_PORT}/tcp"],
                                capture_output=True, text=True)
        if result.returncode == 0:
            import time as _time; _time.sleep(0.5)
            print(f"[js8-tracker] Port {core.HTTP_PORT} freed.", flush=True)
        else:
            print(f"[js8-tracker] Could not free port {core.HTTP_PORT}. Try: fuser -k {core.HTTP_PORT}/tcp", flush=True)
            sys.exit(1)

    if os.name == "nt":
        uvicorn.run(app, host=core.HTTP_HOST, port=core.HTTP_PORT, timeout_graceful_shutdown=1)
    else:
        # Create HTTP socket with SO_REUSEADDR so the port is freed immediately on exit
        http_sock = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
        http_sock.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
        http_sock.bind((core.HTTP_HOST, core.HTTP_PORT))
        http_sock.set_inheritable(True)
        uvicorn.run(app, fd=http_sock.fileno(), timeout_graceful_shutdown=1)


if __name__ == "__main__":
    main()
