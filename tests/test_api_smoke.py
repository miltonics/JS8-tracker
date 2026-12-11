"""Every read-only API route answers (200) against a fresh database."""
import re

import pytest

pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402
import core
import db
import parsing
from conftest import ROOT  # noqa: E402

SAMPLES = [
    "KM4JRD: KC1WDO HEARTBEAT SNR +10",
    "K4FMM: @HB HEARTBEAT EM96",
    "W4CAT: KE8SWO HEARING K9BTR",
    "K4ABC: @GHOSTNET CHECK-IN LOC:EM84 STAT:QRV TFC:NONE",
    "NC4BD: K4KUS MSG TO:KE8SWO HELLO",
]

GET_ROUTES = [
    "/api/status",
    "/api/config",
    "/api/stations?minutes=360",
    "/api/events?limit=50",
    "/api/connections?min_weight=0.3&minutes=360",
    "/api/groups?minutes=360",
    "/api/tactical/digest?minutes=360",
    "/api/tactical/inbox",
    "/api/tactical/reports",
    "/api/tactical/nets",
]


@pytest.fixture
def client(backend_module, temp_db, monkeypatch):
    # Never touch the network from a test
    monkeypatch.setattr(core, "enqueue_lookup", lambda c: None)
    for line in SAMPLES:
        ev = parsing.classify_line(line)
        if ev:
            core.store_event(ev)
    return TestClient(backend_module.app)


@pytest.mark.parametrize("route", GET_ROUTES)
def test_get_routes_ok(client, route):
    assert client.get(route).status_code == 200, route


def test_status_counts_stored_events(client):
    assert client.get("/api/status").json()["total_events"] >= len(SAMPLES) - 1


def test_prune_runs_on_fresh_database(backend_module, temp_db):
    assert db.prune_db() == 0


STATIC_FILES = [
    "/static/vendor/leaflet/leaflet.js",
    "/static/vendor/leaflet/leaflet.css",
    "/static/vendor/leaflet/images/marker-icon.png",
    "/static/vendor/d3/d3.min.js",
]


@pytest.mark.parametrize("path", STATIC_FILES)
def test_vendored_assets_are_served(client, path):
    assert client.get(path).status_code == 200, path


def test_ui_has_no_cdn_dependencies(client):
    html = client.get("/").text
    assert "cdnjs.cloudflare.com" not in html
    assert "/static/vendor/leaflet/leaflet.js" in html
    assert "/static/vendor/d3/d3.min.js" in html


def test_offline_basemap_is_valid_geojson(client):
    r = client.get("/static/data/basemap.json")
    assert r.status_code == 200
    names = {f["properties"]["name"] for f in r.json()["features"]}
    assert {"land", "borders", "states"} <= names


UI_ASSET_RE = re.compile(r'(?:src|href)="(/static/ui/[^"?]+)(?:\?v=([^"]+))?"')


def ui_source(client) -> str:
    """The page plus every UI CSS/JS file it links, as the browser loads them."""
    html = client.get("/").text
    parts = [html]
    for path, _v in UI_ASSET_RE.findall(html):
        r = client.get(path)
        assert r.status_code == 200, path
        parts.append(r.text)
    return "\n".join(parts)


def test_ui_assets_are_linked_with_current_version(client):
    html = client.get("/").text
    assert html.startswith("<!DOCTYPE html>")          # standards mode, not quirks
    assets = UI_ASSET_RE.findall(html)
    paths = [p for p, _ in assets]
    assert "/static/ui/app.css" in paths
    js = [p for p in paths if p.endswith(".js")]
    assert js == sorted(js) and len(js) >= 2           # classic scripts, number order
    on_disk = sorted("/static/ui/js/" + f.name for f in (ROOT / "static" / "ui" / "js").glob("*.js"))
    assert js == on_disk                                # every file is linked, none missing
    version = re.search(r'const UI_VERSION = "([^"]+)"', ui_source(client)).group(1)
    assert {v for _, v in assets} == {version}         # ?v= cache-buster matches UI_VERSION


def test_ui_has_offline_map_and_grid_code(client):
    html = ui_source(client)
    assert "/static/data/basemap.json" in html
    assert "function mhEncode" in html
    assert 'id="s-grid"' in html


def test_ui_served_from_any_working_directory(client, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert client.get("/").status_code == 200


def test_favicon_is_served_for_browsers(client):
    r = client.get("/favicon.ico")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/")
    assert r.content[:4] == b"\x00\x00\x01\x00"   # ICO file signature


def test_ui_links_the_favicon(client):
    html = client.get("/").text
    assert 'rel="icon"' in html
    assert "/favicon.ico" in html
