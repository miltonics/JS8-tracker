"""A pretend Meshtastic board on a pseudo-terminal, speaking the real serial
protocol (0x94 0xC3, length, protobuf), so tests run the real library end to end.
Keeps every message written to it in .written."""
from __future__ import annotations

import os
import pty
import select
import threading
import tty

from meshtastic.protobuf import channel_pb2, config_pb2, mesh_pb2, portnums_pb2

ME, ANNA, BEN = 0x11110001, 0x22220002, 0x33330003


def exact(deg: float) -> int:
    return round(deg * 1e7)


class FakeBoard:
    def __init__(self, nodes=(), channel_names=("", "Friends"), silent=False):
        self.nodes, self.channel_names, self.silent = list(nodes), channel_names, silent
        self.written: list = []
        self.configured = threading.Event()
        self._master, self._slave = pty.openpty()
        tty.setraw(self._master)
        tty.setraw(self._slave)
        self.port = os.ttyname(self._slave)
        self._next = 1
        self._gone = False
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    # -- from the computer --
    def _read(self) -> None:
        buf = b""
        while not self._gone:
            if not select.select([self._master], [], [], 0.05)[0]:
                continue
            buf += os.read(self._master, 512)
            while True:
                i = buf.find(b"\x94\xc3")
                if i < 0 or len(buf) < i + 4:
                    break
                n = (buf[i + 2] << 8) + buf[i + 3]
                if len(buf) < i + 4 + n:
                    break
                msg = mesh_pb2.ToRadio.FromString(buf[i + 4:i + 4 + n])
                buf = buf[i + 4 + n:]
                self.written.append(msg)
                if msg.WhichOneof("payload_variant") == "want_config_id" and not self.silent:
                    self._send_config(msg.want_config_id)

    # -- to the computer --
    def send(self, msg) -> None:
        b = msg.SerializeToString()
        os.write(self._master, bytes([0x94, 0xC3, len(b) >> 8, len(b) & 0xFF]) + b)

    def _send_config(self, config_id: int) -> None:
        self.send(mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=ME)))
        for n in self.nodes:
            self.send(mesh_pb2.FromRadio(node_info=n))
        for i in range(8):
            ch = channel_pb2.Channel(index=i)
            if i < len(self.channel_names):
                ch.settings.name = self.channel_names[i]
                ch.role = channel_pb2.Channel.PRIMARY if i == 0 else channel_pb2.Channel.SECONDARY
            self.send(mesh_pb2.FromRadio(channel=ch))
        self.send(mesh_pb2.FromRadio(config=config_pb2.Config(device=config_pb2.Config.DeviceConfig())))
        self.send(mesh_pb2.FromRadio(config_complete_id=config_id))
        self.configured.set()

    def packet(self, frm: int, portnum: int, payload: bytes, to: int = 0xFFFFFFFF, **kw) -> int:
        p = mesh_pb2.MeshPacket(to=to, id=kw.pop("id", None) or self._next, **kw)
        self._next += 1
        setattr(p, "from", frm)
        p.decoded.portnum = portnum
        p.decoded.payload = payload
        self.send(mesh_pb2.FromRadio(packet=p))
        return p.id

    def text(self, frm: int, text: str, **kw) -> int:
        return self.packet(frm, portnums_pb2.TEXT_MESSAGE_APP, text.encode(), **kw)

    def position(self, frm: int, lat: float, lon: float, bits: int = 32, **kw) -> int:
        pos = mesh_pb2.Position(latitude_i=exact(lat), longitude_i=exact(lon), precision_bits=bits)
        return self.packet(frm, portnums_pb2.POSITION_APP, pos.SerializeToString(), **kw)

    def user(self, frm: int, long_name: str, short_name: str, **kw) -> int:
        u = mesh_pb2.User(id=f"!{frm:08x}", long_name=long_name, short_name=short_name,
                          hw_model=mesh_pb2.HELTEC_MESH_NODE_T114)
        return self.packet(frm, portnums_pb2.NODEINFO_APP, u.SerializeToString(), **kw)

    def unplug(self) -> None:
        self._gone = True                # a blocked read would keep the terminal open
        self._reader.join()
        os.close(self._slave)
        os.close(self._master)


def node_info(num: int, name: str = "", short: str = "", lat=None, lon=None, last_heard: int = 0, **kw):
    n = mesh_pb2.NodeInfo(num=num, last_heard=last_heard, **kw)
    if name:
        n.user.CopyFrom(mesh_pb2.User(id=f"!{num:08x}", long_name=name, short_name=short,
                                      hw_model=mesh_pb2.HELTEC_MESH_NODE_T114))
    if lat is not None:
        n.position.CopyFrom(mesh_pb2.Position(latitude_i=exact(lat), longitude_i=exact(lon)))
    return n
