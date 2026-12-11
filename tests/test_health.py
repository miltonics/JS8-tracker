"""Health checks: evaluate() on plain snapshots, DT from ALL.TXT lines, the endpoint."""

from datetime import datetime, timedelta, timezone

import pytest

import health

NOW = datetime(2026, 12, 11, 2, 30, tzinfo=timezone.utc)
GOOD = {
    "link": {"state": "ok", "age_seconds": 4}, "decodes_10m": 30, "decodes_60m": 200,
    "last_event_at": (NOW - timedelta(seconds=20)).isoformat(),
    "rig": {"dial_hz": 7107000, "band": "40m", "speed_name": "Normal"}, "rig_read_age": 60,
    "ntp": True, "dt": {"median": 0.2, "n": 40},
    "alltxt": {"exists": True, "age": 30, "size": 3e7}, "directed": {"exists": True, "age": 300, "size": 1e7},
    "space_weather": {"source": "noaa", "sfi": 119, "k": 3, "age_minutes": 20, "stale": False},
    "lookup_queue": 0, "tiles": {"tiles": 10, "bytes": 1e6, "online": True},
    "disk_free": 80e9, "db_bytes": 156e6,
}


def by_id(r):
    return {c["id"]: c for c in r["checks"]}


def test_all_good():
    r = health.evaluate(GOOD, NOW)
    assert r["overall"] == "ok" and all(c["state"] == "ok" for c in r["checks"])


def test_problems_are_named_with_a_fix():
    s = {**GOOD, "link": {"state": "stale", "age_seconds": 600}, "decodes_10m": 0, "decodes_60m": 0,
         "dt": {"median": -2.1, "n": 30}, "disk_free": 1e9}
    c = by_id(health.evaluate(s, NOW))
    assert c["js8call"]["state"] == "err" and c["js8call"]["fix"]
    assert c["decodes"]["state"] == "err" and c["clock"]["state"] == "err" and "-2.1" in c["clock"]["detail"]
    assert c["disk"]["state"] == "warn"
    assert health.evaluate(s, NOW)["overall"] == "err"


def test_rig_against_net_plan():
    s = {**GOOD, "session": {"plan_name": "GhostNet", "plan_dial_hz": 7107000}}
    assert by_id(health.evaluate(s, NOW))["rig"]["state"] == "ok"
    s["rig"] = {**GOOD["rig"], "dial_hz": 7078000}
    c = by_id(health.evaluate(s, NOW))["rig"]
    assert c["state"] == "err" and "7.078" in c["detail"] and "7.107" in c["detail"]


def test_quiet_band_and_ntp_off_are_warnings():
    s = {**GOOD, "decodes_10m": 0, "decodes_60m": 12, "ntp": False, "dt": None}
    c = by_id(health.evaluate(s, NOW))
    assert c["decodes"]["state"] == "warn" and c["clock"]["state"] == "warn"


def test_info_items():
    s = {**GOOD, "quiet": {"since": "2026-12-11T01:00:00+00:00"}, "netlog": {"group": "@GHOSTNET", "count": 12}}
    c = by_id(health.evaluate(s, NOW))
    assert c["quiet"]["state"] == "info" and c["netlog"]["detail"].startswith("@GHOSTNET")
    assert health.evaluate(s, NOW)["overall"] == "info"


def test_decode_dt(tmp_path):
    p = tmp_path / "ALL.TXT"
    lines = ["2026-12-11 02:29:26  7.107 MHz  JS8"]
    for i, dt in enumerate([1.2, 1.3, 1.2, 1.1, 1.4, -0.5, 1.2]):
        lines.append(f"2026-12-11 02:2{i}:00-15  {dt:.1f} 1207 A  SK8a3nMX29y0         1    K1ABC: HI ")
    lines.append("2026-12-11 01:00:00-15  9.9 1207 A  SK8a3nMX29y0         1    OLD ")      # too old
    lines.append("2026-12-11 02:29:30 -8  1.2 1206 A  to2nd9oml65V         0    POSITIVE SNR ")
    p.write_text("\n".join(lines) + "\n")
    assert health.decode_dt(p, NOW) == {"median": 1.2, "n": 8}
    assert health.decode_dt(tmp_path / "nope", NOW) is None


def test_endpoint(backend_module, temp_db):
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    r = TestClient(backend_module.app).get("/api/health").json()
    assert r["overall"] in health.ORDER and {"js8call", "decodes", "rig", "clock", "disk"} <= {c["id"] for c in r["checks"]}
