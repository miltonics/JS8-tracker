"""Local cache of OpenStreetMap tiles already viewed, so the real map works offline.

The page asks /tiles/z/x/y.png. A cached tile is served straight from disk.
Otherwise the tile is fetched from tile.openstreetmap.org once, saved and
served. Only tiles the map actually shows are fetched (no bulk download,
as the OSM tile policy asks); tiles are refreshed after REFRESH_DAYS when
online, and the cache is trimmed to MAX_BYTES, least recently used first.

When the network is down a missing tile is a 404 at once (no waiting on
each one): the page then shows the bundled vector map under it.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Optional

import requests

CACHE_DIR = Path(os.environ.get("JS8T_TILE_CACHE", str(Path(__file__).parent / "tile_cache")))
UPSTREAM = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
USER_AGENT = "js8-tracker-tilecache/1.0 (ham radio station map, caches viewed tiles only)"
MAX_ZOOM = 18
REFRESH_DAYS = 30
MAX_BYTES = 1024 * 1024 * 1024          # 1 GB
OFFLINE_BACKOFF_S = 60                  # after a network failure, don't try upstream for this long
TIMEOUT = (3, 8)

_session = requests.Session()
_session.headers["User-Agent"] = USER_AGENT
_state = {"down_until": 0.0, "fetched": 0, "served_cache": 0, "failed": 0, "last_error": None}
_lock = threading.Lock()


def path_for(z: int, x: int, y: int, root: Path = None) -> Path:
    return Path(root or CACHE_DIR) / str(z) / str(x) / f"{y}.png"


def valid(z: int, x: int, y: int) -> bool:
    return 0 <= z <= MAX_ZOOM and 0 <= x < 2 ** z and 0 <= y < 2 ** z


def _fetch(z: int, x: int, y: int) -> Optional[bytes]:
    with _lock:
        if time.time() < _state["down_until"]:
            return None
    try:
        r = _session.get(UPSTREAM.format(z=z, x=x, y=y), timeout=TIMEOUT)
    except requests.RequestException as exc:
        with _lock:
            _state["down_until"] = time.time() + OFFLINE_BACKOFF_S
            _state["failed"] += 1
            _state["last_error"] = str(exc)[:200]
        return None
    if r.status_code != 200 or not r.content.startswith(b"\x89PNG"):
        with _lock:
            _state["failed"] += 1
            _state["last_error"] = f"HTTP {r.status_code}"
        return None
    with _lock:
        _state["fetched"] += 1
        _state["down_until"] = 0.0
    return r.content


def get(z: int, x: int, y: int, root: Path = None, fetch=None) -> Optional[bytes]:
    """The tile's PNG bytes, from the cache or fetched (and saved); None if neither."""
    if not valid(z, x, y):
        return None
    p = path_for(z, x, y, root)
    fetch = fetch or _fetch
    cached = None
    if p.exists():
        cached = p.read_bytes()
        age_days = (time.time() - p.stat().st_mtime) / 86400
        if age_days < REFRESH_DAYS:
            os.utime(p, (time.time(), p.stat().st_mtime))      # atime = last used, for trimming
            with _lock:
                _state["served_cache"] += 1
            return cached
    data = fetch(z, x, y)
    if data is None:
        if cached is not None:
            with _lock:
                _state["served_cache"] += 1
        return cached                                          # old copy beats nothing
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(p)
    return data


def stats(root: Path = None) -> dict:
    root = Path(root or CACHE_DIR)
    n = size = 0
    zooms: dict[int, int] = {}
    if root.exists():
        for f in root.rglob("*.png"):
            try:
                size += f.stat().st_size
            except OSError:
                continue
            n += 1
            try:
                z = int(f.relative_to(root).parts[0])
                zooms[z] = zooms.get(z, 0) + 1
            except (ValueError, IndexError):
                pass
    with _lock:
        st = dict(_state)
    return {"tiles": n, "bytes": size, "max_bytes": MAX_BYTES, "by_zoom": dict(sorted(zooms.items())),
            "dir": str(root), "online": time.time() >= st.pop("down_until"), **st}


def trim(root: Path = None, max_bytes: int = None) -> int:
    """Delete least recently used tiles until under max_bytes. Returns how many were deleted."""
    root = Path(root or CACHE_DIR)
    max_bytes = MAX_BYTES if max_bytes is None else max_bytes
    if not root.exists():
        return 0
    files = []
    total = 0
    for f in root.rglob("*.png"):
        try:
            s = f.stat()
        except OSError:
            continue
        files.append((max(s.st_atime, s.st_mtime), s.st_size, f))
        total += s.st_size
    if total <= max_bytes:
        return 0
    files.sort()
    gone = 0
    for _, size, f in files:
        if total <= max_bytes * 0.9:
            break
        try:
            f.unlink()
            total -= size
            gone += 1
        except OSError:
            pass
    return gone


def clear(root: Path = None) -> int:
    root = Path(root or CACHE_DIR)
    n = 0
    if root.exists():
        for f in root.rglob("*.png"):
            try:
                f.unlink()
                n += 1
            except OSError:
                pass
    return n
