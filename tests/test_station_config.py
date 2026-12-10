"""Entering your own callsign and grid in the Settings panel."""

import json

import pytest

pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture
def client(backend_module, temp_db, tmp_path, monkeypatch):
    monkeypatch.setattr(backend_module, "STATION_CONFIG_PATH", tmp_path / "station_config.json")
    monkeypatch.setattr(backend_module, "MYCALL", "KE8SWO")
    monkeypatch.setattr(backend_module, "MY_GRID_OVERRIDE", "")
    # never touch the network from a test
    monkeypatch.setattr(backend_module, "resolve_grid", lambda call, client: ("EN82", "test"))
    return TestClient(backend_module.app)


def test_save_callsign_and_grid(client, backend_module, tmp_path):
    r = client.post("/api/config/station", json={"callsign": "ke8swo", "grid": "EN82pi"})
    assert r.status_code == 200
    assert r.json() == {"callsign": "KE8SWO", "grid": "EN82pi"}
    saved = json.loads((tmp_path / "station_config.json").read_text())
    assert saved == {"callsign": "KE8SWO", "grid": "EN82pi"}
    assert client.get("/api/status").json()["my_grid"] == "EN82pi"
    assert client.get("/api/config").json()["grid_override"] == "EN82pi"


def test_bad_callsign_and_grid_rejected(client):
    assert client.post("/api/config/station", json={"callsign": "hello world", "grid": ""}).status_code == 422
    assert client.post("/api/config/station", json={"callsign": "KE8SWO", "grid": "ZZ99"}).status_code == 422


def test_callsign_change_moves_local_flag(client, db_rows):
    client.post("/api/config/station", json={"callsign": "KE8SWO", "grid": "EN82"})
    client.post("/api/config/station", json={"callsign": "W8ABC", "grid": "EN82"})
    local = {r["callsign"] for r in db_rows("select callsign from stations where is_local = 1")}
    assert local == {"W8ABC"}


def test_saved_file_is_loaded_at_startup(backend_module, tmp_path, monkeypatch):
    path = tmp_path / "station_config.json"
    path.write_text(json.dumps({"callsign": "N8XYZ", "grid": "EN83"}))
    monkeypatch.setattr(backend_module, "STATION_CONFIG_PATH", path)
    monkeypatch.setattr(backend_module, "MYCALL", "KE8SWO")
    monkeypatch.setattr(backend_module, "MY_GRID_OVERRIDE", "")
    backend_module.load_station_config()
    assert backend_module.MYCALL == "N8XYZ"
    assert backend_module.MY_GRID_OVERRIDE == "EN83"
