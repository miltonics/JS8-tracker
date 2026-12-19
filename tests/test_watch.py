"""Watchlist: matching rules (same cases as the page), live-only hits, API."""

import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import watch

pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402
import core

NOW = datetime(2026, 12, 10, 23, 0, tzinfo=timezone.utc)
ITEMS = [("call", "KJ4MZ"), ("group", "@GHOSTNET"), ("keyword", "EMERGENCY"), ("keyword", "NO POWER"), ("keyword", "C++")]
CASES = [   # same as the browser-side check
    ("KJ4MZ/P: @HB HEARTBEAT EM73", {}, {"KJ4MZ"}),
    ("W1AW: KJ4MZ SNR -05", {"target_station": "KJ4MZ"}, {"KJ4MZ"}),
    ("KJ4MZX: hello", {}, set()),
    ("K9DGY: @GHOSTNET SNR?", {"group_name": "@GHOSTNET"}, {"@GHOSTNET"}),
    ("K9DGY: @GHOSTNETFLOCK HI", {"group_name": "@GHOSTNETFLOCK"}, set()),
    ("K9DGY: @@GHOSTNET X", {}, set()),
    ("N0X: @TEAM #CHECKIN S:EMERG N:EMERGENCY WATER", {}, {"EMERGENCY"}),
    ("N0X: EMERGENCYS", {}, set()),
    ("N0X: @TEAM NO POWER HERE", {}, {"NO POWER"}),
    ("N0X: I LIKE C++ A LOT", {}, {"C++"}),
]


@pytest.fixture
def cur():
    c = sqlite3.connect(":memory:").cursor()
    watch.init_schema(c)
    for k, v in ITEMS:
        watch.add(c, k, v, NOW)
    return c


def ev(raw, **kw):
    return {"id": str(uuid.uuid4()), "timestamp": (NOW - timedelta(minutes=1)).isoformat(), "raw_text": raw,
            "source_station": raw.split(":")[0].split("/")[0] if ":" in raw else None, "band": "40m", **kw}


@pytest.mark.parametrize("raw,extra,want", CASES)
def test_matching(cur, raw, extra, want):
    assert {i["value"] for i in watch.items(cur) if watch.matches(i, ev(raw, **extra))} == want


def test_clean_value():
    assert watch.clean_value("call", "kj4mz/p") == "KJ4MZ"
    assert watch.clean_value("group", "ghostnet") == "@GHOSTNET"
    assert watch.clean_value("keyword", "  no   power ") == "NO POWER"
    for k, v in (("call", "HELLO"), ("group", "@"), ("keyword", "x"), ("kind", "X")):
        with pytest.raises(watch.WatchError):
            watch.clean_value(k, v)


def test_hits_live_only_not_own_and_once(cur):
    e = ev("K9DGY: @GHOSTNET EMERGENCY AT THE BRIDGE", group_name="@GHOSTNET")
    assert {h["value"] for h in watch.check(cur, e, "KE8SWO", NOW)} == {"@GHOSTNET", "EMERGENCY"}
    watch.check(cur, e, "KE8SWO", NOW)                                   # same event again: no duplicate
    assert len(watch.hits(cur)) == 2
    old = ev("K9DGY: EMERGENCY", timestamp=(NOW - timedelta(hours=2)).isoformat())
    assert watch.check(cur, old, "KE8SWO", NOW) == []                    # backfill / replay: no alert
    mine = ev("KE8SWO: @GHOSTNET EMERGENCY DRILL", group_name="@GHOSTNET")
    assert watch.check(cur, mine, "KE8SWO", NOW) == []                   # own transmission
    item = next(i for i in watch.items(cur) if i["value"] == "EMERGENCY")
    watch.update(cur, item["id"], enabled=False)
    assert watch.check(cur, ev("N0X: EMERGENCY"), "KE8SWO", NOW) == []   # paused
    assert watch.mark_seen(cur) == 2 and all(h["seen"] for h in watch.hits(cur))


def test_duplicate_and_remove(cur):
    with pytest.raises(watch.WatchError):
        watch.add(cur, "call", "kj4mz", NOW)
    item = next(i for i in watch.items(cur) if i["value"] == "KJ4MZ")
    watch.check(cur, ev("KJ4MZ: @HB HEARTBEAT EM73"), "KE8SWO", NOW)
    assert watch.remove(cur, item["id"]) and watch.hits(cur) == []


# ---- through the backend: a decode stored live raises a hit ----

@pytest.fixture
def client(backend_module, temp_db, monkeypatch):
    monkeypatch.setattr(core, "enqueue_lookup", lambda call: None)
    with core.STATUS_LOCK:
        core.STATUS.update(my_call="KE8SWO")
    return TestClient(backend_module.app)


def test_api_and_ingest_hook(client, backend_module):
    from models import ParsedEvent
    assert client.post("/api/watch", json={"kind": "call", "value": "kj4mz", "sound": True}).status_code == 200
    assert client.post("/api/watch", json={"kind": "call", "value": "KJ4MZ"}).status_code == 422
    core.store_event(ParsedEvent(
        id="w1", timestamp=datetime.now(timezone.utc).isoformat(), raw_text="KJ4MZ: KE8SWO HELLO",
        event_type="directed_message", source_station="KJ4MZ", target_station="KE8SWO", group_name=None, snr=None,
        hearing_layer="direct", confidence="high", grid_in_text=None, parser_note=None, band="40m"))
    d = client.get("/api/watch").json()
    assert d["new"] == 1 and d["hits"][0]["event_id"] == "w1" and d["new_sound"] == [d["hits"][0]["id"]]
    assert d["items"][0]["new"] == 1
    item_id = d["items"][0]["id"]
    client.patch(f"/api/watch/{item_id}", json={"sound": False})
    assert client.get("/api/watch").json()["new_sound"] == []
    assert client.post("/api/watch/seen", json={}).json()["marked"] == 1
    assert client.get("/api/watch").json()["new"] == 0
    assert client.delete(f"/api/watch/{item_id}").status_code == 200
    assert client.delete(f"/api/watch/{item_id}").status_code == 404


def test_own_portable_station_is_not_own(cur):
    # your /P station heard at home is someone else, so it can raise a hit
    p = ev("KE8SWO/P: @GHOSTNET EMERGENCY DRILL", group_name="@GHOSTNET")
    assert {h["value"] for h in watch.check(cur, p, "KE8SWO", NOW)} == {"@GHOSTNET", "EMERGENCY"}
    # operating as /P, your own /P transmissions are yours
    q = ev("KE8SWO/P: @GHOSTNET EMERGENCY AGAIN", group_name="@GHOSTNET")
    assert watch.check(cur, q, "KE8SWO/P", NOW) == []
