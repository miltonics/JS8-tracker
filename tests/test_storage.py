"""Events written through store_event land in the right tables."""
import core
import parsing

SAMPLES = [
    "KM4JRD: KC1WDO HEARTBEAT SNR +10",
    "KN4YAV: KF0DCV SNR +05",
    "NC4BD: K4KUS MSG",
    "K4FMM: @HB HEARTBEAT EM96",
    "N3CHX/P1 HEARTBEAT SNR -07",
    "KC7OU: NC4BD SNR -02",
]


def _store_all(backend, lines):
    for line in lines:
        ev = parsing.classify_line(line)
        if ev:
            core.store_event(ev)


def test_stations_and_connections_created(backend_module, temp_db, db_rows):
    _store_all(backend_module, SAMPLES)
    assert db_rows("SELECT COUNT(*) AS n FROM stations")[0]["n"] > 0
    assert db_rows("SELECT COUNT(*) AS n FROM connections")[0]["n"] > 0
    row = db_rows("SELECT * FROM stations WHERE callsign = 'KM4JRD'")[0]
    assert row["event_count"] >= 1


def test_group_and_transmitted_grid_stored(backend_module, temp_db, db_rows):
    _store_all(backend_module, SAMPLES)
    assert db_rows("SELECT * FROM groups WHERE name = '@HB'")
    assert db_rows("SELECT * FROM station_grids WHERE callsign='K4FMM' AND grid='EM96'")


def test_repeated_event_raises_connection_weight(backend_module, temp_db, db_rows):
    line = "KM4JRD: KC1WDO HEARTBEAT SNR +10"
    _store_all(backend_module, [line])
    first = db_rows("SELECT weight FROM connections WHERE source='KM4JRD' AND target='KC1WDO'")[0]["weight"]
    _store_all(backend_module, [line])
    second = db_rows("SELECT weight FROM connections WHERE source='KM4JRD' AND target='KC1WDO'")[0]["weight"]
    assert second > first
