"""Tile cache: serve from disk, fetch once, refresh old, keep old when offline, trim LRU. No network."""

import os
import time

import pytest

import tilecache

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 100


def counter(result=PNG):
    calls = []

    def fetch(z, x, y):
        calls.append((z, x, y))
        return result
    fetch.calls = calls
    return fetch


def test_fetch_once_then_cache(tmp_path):
    f = counter()
    assert tilecache.get(5, 8, 11, tmp_path, f) == PNG
    assert tilecache.get(5, 8, 11, tmp_path, f) == PNG
    assert f.calls == [(5, 8, 11)] and (tmp_path / "5/8/11.png").read_bytes() == PNG


def test_invalid_and_offline_missing(tmp_path):
    assert tilecache.get(5, 40, 1, tmp_path, counter()) is None       # x out of range at zoom 5
    assert tilecache.get(19, 0, 0, tmp_path, counter()) is None
    assert tilecache.get(5, 8, 11, tmp_path, counter(None)) is None   # offline, not cached


def test_old_tile_refreshed_or_kept(tmp_path):
    p = tmp_path / "5/8/11.png"
    p.parent.mkdir(parents=True)
    p.write_bytes(b"\x89PNGold")
    old = time.time() - (tilecache.REFRESH_DAYS + 1) * 86400
    os.utime(p, (old, old))
    assert tilecache.get(5, 8, 11, tmp_path, counter(None)) == b"\x89PNGold"   # offline: old copy
    assert tilecache.get(5, 8, 11, tmp_path, counter()) == PNG                # online: refreshed
    assert p.read_bytes() == PNG


def test_trim_least_recently_used(tmp_path):
    for i in range(10):
        p = tmp_path / f"6/1/{i}.png"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"\x89PNG" + b"y" * 996)                # 1000 bytes each
        t = time.time() - (100 - i) * 60                      # 0 oldest
        os.utime(p, (t, t))
    assert tilecache.trim(tmp_path, max_bytes=5000) == 6      # down to 90%: 4 left
    left = sorted(int(p.stem) for p in tmp_path.rglob("*.png"))
    assert left == [6, 7, 8, 9]
    st = tilecache.stats(tmp_path)
    assert st["tiles"] == 4 and st["bytes"] == 4000 and st["by_zoom"] == {6: 4}
    assert tilecache.clear(tmp_path) == 4 and tilecache.stats(tmp_path)["tiles"] == 0


def test_endpoint(backend_module, monkeypatch, tmp_path):
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    monkeypatch.setattr(tilecache, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(tilecache, "_fetch", lambda z, x, y: PNG if (z, x, y) == (3, 2, 2) else None)
    c = TestClient(backend_module.app)
    r = c.get("/tiles/3/2/2.png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content == PNG
    assert c.get("/tiles/3/2/3.png").status_code == 404
    assert c.get("/api/tiles").json()["tiles"] == 1
    assert c.delete("/api/tiles").json()["deleted"] == 1
