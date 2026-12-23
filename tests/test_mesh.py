"""Meshtastic in: the real library against a pretend board (tests/fake_meshtastic.py)."""
import json
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent))

import core
import db
import health
import mesh
from fake_meshtastic import ANNA, BEN, ME, FakeBoard, node_info
from meshtastic.protobuf import mesh_pb2

NOW = datetime(2026, 12, 23, 17, 0, tzinfo=timezone.utc)


def until(check, seconds=8):
    end = time.time() + seconds
    while time.time() < end:
        got = check()
        if got:
            return got
        time.sleep(0.05)
    raise AssertionError("timed out waiting")


@pytest.fixture
def start(temp_db, tmp_path, monkeypatch):
    """start(board): a running link to that board; also puts it behind the API."""
    links = []
    monkeypatch.setattr(mesh, "RETRY_SECONDS", (0.2,))

    def go(board):
        link = mesh.MeshLink(tmp_path / "mesh_config.json")
        monkeypatch.setattr(core, "mesh_link", link)
        link.set_config({"enabled": True, "port": board.port})
        threading.Thread(target=link.run, daemon=True).start()
        links.append(link)
        until(lambda: link.state == "connected")
        return link
    yield go
    for link in links:
        link.set_config({"enabled": False})
        until(lambda: link.state == "off")


@pytest.fixture
def client(temp_db, backend_module):
    return TestClient(backend_module.app)


def test_positions_and_texts_arrive_and_only_the_handshake_is_written(start, client):
    hour_ago = int(time.time()) - 3600
    board = FakeBoard(nodes=[node_info(ME, "Milton base", "MB"),
                             node_info(ANNA, "Anna", "ANNA", 42.33, -83.05, hour_ago, snr=6.5, hops_away=1)])
    start(board)
    until(lambda: len(client.get("/api/mesh").json()["nodes"]) == 2)
    board.user(BEN, "Ben", "BEN")
    board.position(BEN, 42.28, -83.74, bits=13, hop_start=3, hop_limit=3, rx_snr=9.0)
    board.text(BEN, "At the trailhead <b>", hop_start=3, hop_limit=1)
    board.text(ANNA, "for you", to=ME)
    board.text(BEN, "on friends", channel=1)
    data = until(lambda: (d := client.get("/api/mesh").json()) and len(d["messages"]) == 3 and d)

    nodes = {n["long_name"]: n for n in data["nodes"]}
    assert nodes["Milton base"]["is_self"] == 1 and nodes["Milton base"]["lat"] is None
    assert (nodes["Anna"]["lat"], nodes["Anna"]["lon"]) == (42.33, -83.05)
    assert nodes["Ben"]["lat"] == pytest.approx(42.28) and nodes["Ben"]["precision_m"] == 2918
    by_text = {m["text"]: m for m in data["messages"]}
    assert by_text["At the trailhead <b>"]["from_name"] == "Ben"
    assert by_text["At the trailhead <b>"]["hops"] == 2
    assert by_text["At the trailhead <b>"]["channel_name"] == "Primary"
    assert by_text["for you"]["to_name"] == "Milton base"
    assert by_text["on friends"]["channel_name"] == "Friends"
    assert data["status"]["state"] == "connected"

    kinds = {m.WhichOneof("payload_variant") for m in board.written}
    assert "want_config_id" in kinds and kinds <= {"want_config_id", "heartbeat", "disconnect"}
    assert client.get("/api/stations").json() == []          # stays out of the JS8 side


def test_nothing_can_be_sent_through_the_board(start):
    board = FakeBoard(nodes=[node_info(ME, "Me", "ME")])
    link = start(board)
    until(lambda: link._iface)
    link._iface.sendText("must not go out")
    link._iface.localNode.setOwner("Changed", "CH")
    link._iface.sendHeartbeat()                              # allowed: marks the end of the writes
    beats = lambda: [m for m in board.written if m.WhichOneof("payload_variant") == "heartbeat"]
    until(lambda: len(beats()) >= 2)
    assert not any(m.HasField("packet") for m in board.written)


@pytest.mark.parametrize("field", [f.name for f in mesh_pb2.ToRadio.DESCRIPTOR.oneofs[0].fields])
def test_allowed_to_radio(field):
    msg = mesh_pb2.ToRadio()
    if field in ("want_config_id", "disconnect"):
        setattr(msg, field, 1)
    else:
        getattr(msg, field).SetInParent()
    assert mesh.allowed_to_radio(msg) == (field in ("want_config_id", "heartbeat", "disconnect"))


def test_unplugged_board_is_reported_and_comes_back(start, client):
    board = FakeBoard(nodes=[node_info(ME, "Me", "ME")])
    link = start(board)
    board.unplug()
    until(lambda: link.state == "waiting")
    assert link.detail
    again = FakeBoard(nodes=[node_info(ME, "Me", "ME")])
    client.post("/api/mesh", json={"port": again.port})
    until(lambda: link.state == "connected" and link.port == again.port)


def test_board_that_does_not_speak_meshtastic(monkeypatch):
    """What a Reticulum (RNode) board looks like: right USB vendor, no answer."""
    from meshtastic.mesh_interface import MeshInterface
    wait = MeshInterface._waitConnected
    monkeypatch.setattr(MeshInterface, "_waitConnected", lambda self, timeout=30.0: wait(self, 0.5))
    with pytest.raises(Exception) as e:
        mesh.open_board(FakeBoard(silent=True).port)
    assert "Is Meshtastic flashed" in mesh.explain(e.value, "x")


def port(dev, likely):
    return {"port": dev, "device": dev, "name": dev, "likely": likely}


def test_auto_never_opens_a_port_that_may_be_a_radio():
    rig, a, b = port("/dev/ttyUSB0", False), port("/dev/ttyACM0", True), port("/dev/ttyACM1", True)
    assert mesh.pick_port("auto", [rig, a]) == ("/dev/ttyACM0", None)
    assert mesh.pick_port("auto", [rig])[0] is None
    got, why = mesh.pick_port("auto", [a, b])
    assert got is None and "More than one" in why
    assert mesh.pick_port("/dev/ttyUSB0", [])[0] == "/dev/ttyUSB0"


def test_list_ports_marks_known_boards(monkeypatch):
    from types import SimpleNamespace as P
    from serial.tools import list_ports
    monkeypatch.setattr(list_ports, "comports", lambda: [
        P(device="/dev/ttyS0", vid=None, product=None, description="n/a"),
        P(device="/dev/ttyUSB0", vid=0x10C4, product="CP2102N", description=""),
        P(device="/dev/ttyACM0", vid=0x239A, product="HT-n5262", description="")])
    assert [(p["device"], p["likely"]) for p in mesh.list_ports()] == [("/dev/ttyACM0", True), ("/dev/ttyUSB0", False)]


def test_explain_permission_and_missing():
    assert "dialout" in mesh.explain(PermissionError(13, "Permission denied"), "x")
    assert "not plugged in" in mesh.explain(FileNotFoundError(2, "no"), "x")


def cur_rows(sql):
    import sqlite3
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql)]
    finally:
        con.close()


def store(fn):
    con = db.connect()
    try:
        out = fn(con.cursor())
        con.commit()
        return out
    finally:
        con.close()


def text_packet(**kw):
    return {"from": ANNA, "to": mesh.BROADCAST, "id": 7, "decoded": {"portnum": "TEXT_MESSAGE_APP", "text": "hi"}, **kw}


def test_same_message_is_kept_once_and_clockless_boards_use_our_clock(temp_db):
    assert store(lambda c: mesh.store_message(c, text_packet(), "Primary", NOW)) is True
    assert store(lambda c: mesh.store_message(c, text_packet(), "Primary", NOW + timedelta(minutes=1))) is False
    old = int((NOW - timedelta(minutes=30)).timestamp())
    store(lambda c: mesh.store_message(c, text_packet(id=8, rxTime=old), "Primary", NOW))
    store(lambda c: mesh.store_message(c, text_packet(id=9, rxTime=86400), "Primary", NOW))      # 1970
    assert [r["timestamp"][11:16] for r in cur_rows("SELECT timestamp FROM mesh_messages ORDER BY id")] == \
        ["17:00", "16:30", "17:00"]


def test_missing_facts_keep_the_last_known_value(temp_db):
    named = {"num": ANNA, "user": {"longName": "Anna", "shortName": "AN", "hwModel": "HELTEC_MESH_NODE_T114"},
             "position": {"latitude": 42.0, "longitude": -83.0, "precisionBits": 13}}
    made_up = {"num": ANNA, "user": {"longName": "Meshtastic 0002", "shortName": "0002", "hwModel": "UNSET"},
               "position": {"latitude": 0, "longitude": 0}}
    t1, t2 = NOW.isoformat(), (NOW - timedelta(hours=1)).isoformat()
    store(lambda c: mesh.store_node(c, named, t1, ME, NOW))
    store(lambda c: mesh.store_node(c, made_up, t2, ME, NOW))
    store(lambda c: mesh.store_node(c, made_up, None, ME, NOW))
    (n,) = cur_rows("SELECT * FROM mesh_nodes")
    assert (n["long_name"], n["lat"], n["precision_bits"], n["last_heard_at"]) == ("Anna", 42.0, 13, t1)


def test_prune(temp_db):
    store(lambda c: mesh.store_message(c, text_packet(), "Primary", NOW))
    store(lambda c: mesh.store_node(c, {"num": ANNA}, NOW.isoformat(), ME, NOW))
    assert store(lambda c: mesh.prune(c, NOW + timedelta(days=6))) == 0
    assert store(lambda c: mesh.prune(c, NOW + timedelta(days=31))) == 2


def test_config_is_validated_saved_and_off_by_default(temp_db, tmp_path, client, monkeypatch):
    path = tmp_path / "mesh_config.json"
    monkeypatch.setattr(core, "mesh_link", mesh.MeshLink(path))
    assert client.get("/api/mesh").json()["status"]["enabled"] is False
    assert client.post("/api/mesh", json={"port": "/etc/passwd"}).status_code == 422
    assert client.post("/api/mesh", json={"port": "/dev/../etc/passwd"}).status_code == 422
    assert client.post("/api/mesh", json={"enabled": True, "port": "/dev/ttyACM0"}).status_code == 200
    assert json.loads(path.read_text()) == {"enabled": True, "port": "/dev/ttyACM0"}
    assert mesh.MeshLink(path).config["enabled"] is True


def test_health_only_mentions_the_board_when_on():
    def row(m):
        return [c for c in health.evaluate({"mesh": m}, NOW)["checks"] if c["id"] == "mesh"]
    assert row({"enabled": False, "state": "off"}) == []
    assert row({"enabled": True, "state": "connected"})[0]["state"] == "ok"
    assert row({"enabled": True, "state": "waiting", "detail": "no board"})[0]["fix"] == "no board"
