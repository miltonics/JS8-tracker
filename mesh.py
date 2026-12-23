"""Meshtastic in, receive only: positions and texts from one board on USB.

A Meshtastic board (for example a Heltec T114) plugged into this computer hears
the mesh; this module reads what it heard and keeps it in two tables of its own,
mesh_nodes and mesh_messages. Mesh traffic never enters the JS8 tables, the CoT
output or anything that transmits.

Receive only is enforced in one place: everything the Meshtastic library writes
to the board goes through allowed_to_radio(), which lets through the request for
the board's node list, the keep-alive and the goodbye, and drops the rest (mesh
packets and settings changes included). The board itself still does what every
Meshtastic board does on its own: it announces itself and relays for others.

Off until switched on in Settings. Opening a serial port can disturb what is on
it (some radios key up), so "auto" only opens a port whose USB vendor is one
Meshtastic boards use, and only when there is exactly one of those.
"""
from __future__ import annotations

import errno
import json
import os
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

import db

BOARD_VIDS = {0x239A, 0x303A}        # nRF52 boards (T114, RAK4631, T-Echo) and Espressif USB
BROADCAST = 0xFFFFFFFF
RETRY_SECONDS = (5, 10, 30, 60)      # waits between attempts; the last one repeats
CONFIG_TIMEOUT = 20
DEFAULT_CONFIG = {"enabled": False, "port": "auto"}
PORT_RE = re.compile(r"/dev/[A-Za-z0-9_./:+\-]{1,200}|COM\d{1,3}")
KEEP_MESSAGES_DAYS = 7
KEEP_NODES_DAYS = 30


# ---- storage ----------------------------------------------------------------

def init_schema(cur: sqlite3.Cursor) -> None:
    cur.execute("""
        CREATE TABLE IF NOT EXISTS mesh_nodes (
            node_id TEXT PRIMARY KEY,
            long_name TEXT,
            short_name TEXT,
            hw_model TEXT,
            lat REAL,
            lon REAL,
            alt INTEGER,
            precision_bits INTEGER,
            position_at TEXT,
            last_heard_at TEXT,
            snr REAL,
            hops INTEGER,
            via_mqtt INTEGER NOT NULL DEFAULT 0,
            is_self INTEGER NOT NULL DEFAULT 0
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS mesh_messages (
            id TEXT PRIMARY KEY,
            timestamp TEXT NOT NULL,
            from_id TEXT NOT NULL,
            to_id TEXT,
            channel INTEGER NOT NULL DEFAULT 0,
            channel_name TEXT,
            text TEXT NOT NULL,
            is_reaction INTEGER NOT NULL DEFAULT 0,
            snr REAL,
            hops INTEGER,
            via_mqtt INTEGER NOT NULL DEFAULT 0
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_mesh_messages_ts ON mesh_messages(timestamp DESC)")


def prune(cur: sqlite3.Cursor, now: datetime) -> int:
    n = cur.execute("DELETE FROM mesh_messages WHERE timestamp < ?",
                    ((now - timedelta(days=KEEP_MESSAGES_DAYS)).isoformat(),)).rowcount
    n += cur.execute("DELETE FROM mesh_nodes WHERE last_heard_at IS NULL OR last_heard_at < ?",
                     ((now - timedelta(days=KEEP_NODES_DAYS)).isoformat(),)).rowcount
    return n


# ---- decoding (plain dicts from the Meshtastic library) ----------------------

def node_id(num: int) -> str:
    return f"!{num:08x}"


def when(epoch: Optional[int], now: datetime, days: int) -> Optional[str]:
    """A board's clock time as ISO, or None when it can't be right: a board with no
    GPS and no phone starts at 0, and nothing was heard in the future."""
    if not epoch:
        return None
    t = datetime.fromtimestamp(epoch, timezone.utc)
    if t < now - timedelta(days=days) or t > now + timedelta(minutes=2):
        return None
    return min(t, now).isoformat()


def position_of(pos: Optional[dict]) -> Optional[dict]:
    pos = pos or {}
    lat, lon = pos.get("latitude"), pos.get("longitude")
    if lat is None or lon is None or (lat == 0 and lon == 0) or abs(lat) > 90 or abs(lon) > 180:
        return None
    return {"lat": lat, "lon": lon, "alt": pos.get("altitude"), "precision_bits": pos.get("precisionBits") or None}


def precision_m(bits: Optional[int]) -> Optional[int]:
    """Half the size, in metres, of the square a node's position was rounded to.
    Channels share 32 bits when exact, fewer when the sender blurs its position."""
    if not bits or bits >= 32:
        return None
    return round(2 ** (32 - bits) * 1e-7 * 111_320 / 2)


def hops_of(pkt: dict) -> Optional[int]:
    if not pkt.get("hopStart"):
        return None
    return max(0, pkt["hopStart"] - pkt.get("hopLimit", 0))


def store_node(cur: sqlite3.Cursor, node: dict, heard_at: Optional[str], my_num: Optional[int], now: datetime,
               snr: Optional[float] = None, hops: Optional[int] = None, via_mqtt: bool = False) -> None:
    """Insert or update one node. Facts that are missing now keep their last known value."""
    num = node.get("num")
    if num is None or num == BROADCAST:
        return
    user = node.get("user") or {}
    # Until a node has introduced itself the library makes up "Meshtastic 1a2b"
    known = bool(user) and not (user.get("hwModel", "UNSET") == "UNSET"
                                and str(user.get("longName", "")).startswith("Meshtastic "))
    pos = position_of(node.get("position"))
    pos_at = None
    if pos:
        pos_at = when((node.get("position") or {}).get("time"), now, KEEP_NODES_DAYS) or heard_at
    p = pos or {}
    cur.execute("""
        INSERT INTO mesh_nodes (node_id, long_name, short_name, hw_model, lat, lon, alt, precision_bits,
                                position_at, last_heard_at, snr, hops, via_mqtt, is_self)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(node_id) DO UPDATE SET
            long_name = COALESCE(excluded.long_name, long_name),
            short_name = COALESCE(excluded.short_name, short_name),
            hw_model = COALESCE(excluded.hw_model, hw_model),
            lat = COALESCE(excluded.lat, lat),
            lon = COALESCE(excluded.lon, lon),
            alt = CASE WHEN excluded.lat IS NULL THEN alt ELSE excluded.alt END,
            precision_bits = COALESCE(excluded.precision_bits, precision_bits),
            position_at = COALESCE(excluded.position_at, position_at),
            last_heard_at = MAX(COALESCE(excluded.last_heard_at, last_heard_at),
                                COALESCE(last_heard_at, excluded.last_heard_at)),
            snr = COALESCE(excluded.snr, snr),
            hops = COALESCE(excluded.hops, hops),
            via_mqtt = excluded.via_mqtt,
            is_self = excluded.is_self
    """, (node_id(num), user.get("longName") if known else None, user.get("shortName") if known else None,
          user.get("hwModel") if known else None, p.get("lat"), p.get("lon"), p.get("alt"), p.get("precision_bits"),
          pos_at, heard_at, snr, hops, int(via_mqtt), int(num == my_num)))


def store_message(cur: sqlite3.Cursor, pkt: dict, channel_name: Optional[str], now: datetime) -> bool:
    """Keep one text. False when it is not a text, or was stored already."""
    d = pkt.get("decoded") or {}
    text = d.get("text")
    if d.get("portnum") != "TEXT_MESSAGE_APP" or not text:
        return False
    to = pkt.get("to", BROADCAST)
    direct = to != BROADCAST
    ts = when(pkt.get("rxTime"), now, KEEP_MESSAGES_DAYS) or now.isoformat()
    key = f"{pkt['from']:08x}-{pkt['id']:08x}" if pkt.get("id") else f"{pkt['from']:08x}-{ts}"
    cur.execute("""
        INSERT OR IGNORE INTO mesh_messages
            (id, timestamp, from_id, to_id, channel, channel_name, text, is_reaction, snr, hops, via_mqtt)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (key, ts, node_id(pkt["from"]), node_id(to) if direct else None, pkt.get("channel", 0),
          None if direct else channel_name, text, int(bool(d.get("emoji"))), pkt.get("rxSnr"), hops_of(pkt),
          int(bool(pkt.get("viaMqtt")))))
    return cur.rowcount == 1


def listing(cur: sqlite3.Cursor, minutes: int, now: datetime, limit: int = 300) -> dict:
    """Nodes and texts heard in the window, newest first. Needs sqlite3.Row rows."""
    since = (now - timedelta(minutes=minutes)).isoformat()
    names = {r["node_id"]: r["long_name"] or r["short_name"]
             for r in cur.execute("SELECT node_id, long_name, short_name FROM mesh_nodes")}
    nodes = []
    for r in cur.execute("SELECT * FROM mesh_nodes WHERE last_heard_at >= ? OR is_self = 1 "
                         "ORDER BY last_heard_at DESC", (since,)):
        n = dict(r)
        n["precision_m"] = precision_m(n["precision_bits"])
        nodes.append(n)
    messages = []
    for r in cur.execute("SELECT * FROM mesh_messages WHERE timestamp >= ? ORDER BY timestamp DESC LIMIT ?",
                         (since, limit)):
        m = dict(r)
        m["from_name"] = names.get(m["from_id"]) or m["from_id"]
        m["to_name"] = (names.get(m["to_id"]) or m["to_id"]) if m["to_id"] else None
        messages.append(m)
    return {"nodes": nodes, "messages": messages}


# ---- the board --------------------------------------------------------------

def allowed_to_radio(msg) -> bool:
    """The only things we ever write to the board. Mesh packets carry the settings
    changes too, so without "packet" the board can't be made to send or change."""
    return msg.WhichOneof("payload_variant") in ("want_config_id", "heartbeat", "disconnect")


def list_ports() -> list[dict]:
    """USB serial ports, without opening any. Named by /dev/serial/by-id where there
    is one, so the choice survives replugging."""
    from serial.tools import list_ports as lp
    by_id = {}
    try:
        for f in Path("/dev/serial/by-id").iterdir():
            by_id[os.path.realpath(f)] = str(f)
    except OSError:
        pass
    out = []
    for p in lp.comports():
        if p.vid is None:
            continue
        out.append({"port": by_id.get(os.path.realpath(p.device), p.device), "device": p.device,
                    "name": p.product or p.description or p.device, "likely": p.vid in BOARD_VIDS})
    return sorted(out, key=lambda x: (not x["likely"], x["device"]))


def pick_port(configured: str, ports: list[dict]) -> tuple[Optional[str], Optional[str]]:
    """(port, None) or (None, what to tell the operator)."""
    if configured != "auto":
        return configured, None
    likely = [p for p in ports if p["likely"]]
    if len(likely) == 1:
        return likely[0]["port"], None
    if not likely:
        return None, "No Meshtastic board found on USB. Plug it in with a data cable."
    return None, "More than one board is plugged in: choose which one in Settings."


def explain(exc: BaseException, port: str) -> str:
    """What went wrong, for someone who isn't reading a traceback."""
    text = str(exc)
    code = getattr(exc, "errno", None)
    if isinstance(exc, ImportError):
        return "The Meshtastic package is missing: run ./install.sh again."
    if isinstance(exc, PermissionError) or code == errno.EACCES:
        return "Not allowed to open the board. In a terminal: sudo usermod -aG dialout $USER, then restart the computer."
    if isinstance(exc, FileNotFoundError) or code in (errno.ENOENT, errno.ENODEV, errno.ENXIO):
        return "The board is not plugged in."
    if "exclusively lock" in text or code in (errno.EBUSY, errno.EAGAIN):
        return "Another program is using the board. Close it (Meshtastic app or web client, Reticulum)."
    if "Timed out" in text:
        return "The board does not answer as Meshtastic. Is Meshtastic flashed on it, and is it the right port?"
    return f"{type(exc).__name__}: {text}"[:200]


def open_board(port: str):
    """Connect with the Meshtastic library, writing only what allowed_to_radio() passes."""
    from meshtastic.serial_interface import SerialInterface

    class ListenOnly(SerialInterface):
        def _sendToRadioImpl(self, toRadio) -> None:
            if allowed_to_radio(toRadio):
                super()._sendToRadioImpl(toRadio)
            else:
                print("[js8-tracker] mesh: blocked a write to the board (receive only)", flush=True)

    return ListenOnly(devPath=port, timeout=CONFIG_TIMEOUT)


def validate_config(cfg: dict) -> dict:
    out = {**DEFAULT_CONFIG, **{k: v for k, v in cfg.items() if k in DEFAULT_CONFIG}}
    out["enabled"] = bool(out["enabled"])
    out["port"] = str(out["port"] or "auto").strip()
    if out["port"] != "auto" and (not PORT_RE.fullmatch(out["port"]) or ".." in out["port"]):
        raise ValueError("port must be auto, a /dev/... device or COMn")
    return out


class MeshLink:
    """Keeps one board connected while enabled, and stores what it hears."""

    def __init__(self, config_path: Path, opener: Callable = open_board):
        self.path = Path(config_path)
        self._open = opener
        self._lock = threading.Lock()
        self._wake = threading.Event()       # settings changed, or the board went away
        self._iface = None
        self.state = "off"                   # off, connecting, connected, waiting
        self.detail: Optional[str] = None
        self.port: Optional[str] = None
        self.my_num: Optional[int] = None
        self.last_packet_at: Optional[str] = None
        self.config = dict(DEFAULT_CONFIG)
        try:
            self.config = validate_config(json.loads(self.path.read_text()))
        except FileNotFoundError:
            pass
        except (ValueError, OSError, AttributeError) as exc:
            self.detail = f"mesh_config.json ignored: {exc}"

    def set_config(self, cfg: dict) -> dict:
        with self._lock:
            new = validate_config({**self.config, **cfg})
            self.path.write_text(json.dumps(new, indent=2))
            changed, self.config = new != self.config, new
        if changed:                          # saving the same settings keeps the link up
            self._wake.set()
        return new

    def status(self) -> dict:
        return {**self.config, "state": self.state, "detail": self.detail, "connected_port": self.port,
                "my_id": node_id(self.my_num) if self.my_num is not None else None,
                "last_packet_at": self.last_packet_at}

    # -- callbacks from the library (on its own thread) --

    def on_connected(self, interface, topic=None) -> None:
        """The board sent its node list: keep it. Also after the board restarts by itself."""
        now = datetime.now(timezone.utc)
        info = getattr(interface, "myInfo", None)
        my_num = info.my_node_num if info else None
        con = db.connect()
        try:
            cur = con.cursor()
            for node in list((interface.nodesByNum or {}).values()):
                mine = node.get("num") == my_num
                heard = now.isoformat() if mine else when(node.get("lastHeard"), now, KEEP_NODES_DAYS)
                store_node(cur, dict(node), heard, my_num, now, snr=node.get("snr"), hops=node.get("hopsAway"),
                           via_mqtt=bool(node.get("viaMqtt")))
            if my_num is not None:           # another board than last time
                cur.execute("UPDATE mesh_nodes SET is_self = 0 WHERE node_id != ?", (node_id(my_num),))
            con.commit()
        finally:
            con.close()
        self.my_num = my_num

    def on_packet(self, packet, interface) -> None:
        now = datetime.now(timezone.utc)
        num = packet.get("from")
        if not num:
            return
        node = dict((interface.nodesByNum or {}).get(num) or {"num": num})
        if (packet.get("decoded") or {}).get("portnum") != "POSITION_APP":
            node.pop("position", None)       # not news: don't restamp an old position
        info = getattr(interface, "myInfo", None)
        heard = when(packet.get("rxTime"), now, KEEP_MESSAGES_DAYS) or now.isoformat()
        con = db.connect()
        try:
            cur = con.cursor()
            store_node(cur, node, heard, info.my_node_num if info else self.my_num, now,
                       snr=packet.get("rxSnr"), hops=hops_of(packet), via_mqtt=bool(packet.get("viaMqtt")))
            store_message(cur, packet, channel_name(interface, packet.get("channel", 0)), now)
            con.commit()
        finally:
            con.close()
        self.last_packet_at = now.isoformat()

    def _on_receive(self, packet, interface) -> None:
        if interface is self._iface or self._iface is None:
            try:
                self.on_packet(packet, interface)
            except Exception as exc:          # one odd packet must not stop the rest
                print(f"[js8-tracker] mesh: packet skipped: {type(exc).__name__}: {exc}", flush=True)

    def _on_established(self, interface) -> None:
        try:
            self.on_connected(interface)
        except Exception as exc:
            print(f"[js8-tracker] mesh: node list skipped: {type(exc).__name__}: {exc}", flush=True)

    def _on_lost(self, interface) -> None:
        if interface is self._iface:
            self._wake.set()

    # -- the thread --

    def _session(self, port: str) -> None:
        """Connect and stay until the board goes away or the settings change."""
        self.state, self.detail = "connecting", None
        iface = self._open(port)
        try:
            self._iface = iface
            if not iface.isConnected.is_set():
                return                       # went away before we were listening for it
            self.state, self.port = "connected", port
            print(f"[js8-tracker] mesh: connected to {port} (receive only)", flush=True)
            self._wake.wait()
        finally:
            self._iface, self.port = None, None
            iface.close()

    def run(self) -> None:
        subscribed = False
        tries = 0
        while True:
            self._wake.clear()
            if not self.config["enabled"]:
                self.state, self.detail, tries = "off", None, 0
                self._wake.wait()
                continue
            port, was = None, dict(self.config)
            try:
                if not subscribed:
                    from pubsub import pub
                    pub.subscribe(self._on_receive, "meshtastic.receive")
                    pub.subscribe(self._on_established, "meshtastic.connection.established")
                    pub.subscribe(self._on_lost, "meshtastic.connection.lost")
                    subscribed = True
                port, problem = pick_port(self.config["port"], list_ports())
                if port:
                    self._session(port)
                    tries, problem = 0, "The board was unplugged or restarted."
            except Exception as exc:
                problem = explain(exc, port or "")
            if self.config != was:
                tries = 0
                continue                     # new settings: use them now
            if problem != self.detail:
                print(f"[js8-tracker] mesh: {problem}", flush=True)
            self.state, self.detail = "waiting", problem
            self._wake.clear()
            if self.config == was:
                self._wake.wait(RETRY_SECONDS[min(tries, len(RETRY_SECONDS) - 1)])
            tries += 1


def channel_name(interface, index: int) -> Optional[str]:
    """The channel's name on this board; the unnamed first channel is the public default."""
    try:
        ch = interface.localNode.channels[index]
        return ch.settings.name or ("Primary" if index == 0 else None)
    except (AttributeError, IndexError, TypeError):
        return None
