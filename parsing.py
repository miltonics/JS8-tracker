"""Decoding and classification of JS8Call text for JS8-tracker.

Pure functions and small classes: WSJT-X UDP packet decoding, fragment
reassembly, and classify_line(), which turns one decoded line into a
ParsedEvent. Nothing here touches the database, the network or the status
counters, so it can be tested with plain strings.
"""

from __future__ import annotations

import re
import struct
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Optional

from models import (
    CONF_HIGH,
    CONF_LOW,
    CONF_MED,
    CONF_NONE,
    Confidence,
    EventType,
    HearingLayer,
    ParsedEvent,
    utc_now,
)
from tactical_parser import extract_tactical

# Fragment reassembly: JS8Call splits long messages at ~12 char boundaries
# Fragment reassembly — JS8Call splits long messages at ~12 char boundaries
FRAG_TIMEOUT_SECS  = 2.0   # flush buffer if no new fragment arrives within this window

FRAG_MAX_LEN       = 500   # safety cap on reassembled message length

# WSJT-X / JS8 UDP constants
MAGIC = 0xADBCCBDA
TYPE_HEARTBEAT = 0
TYPE_STATUS = 1
TYPE_DECODE = 2
TYPE_CLEAR = 3
TYPE_REPLY = 4
TYPE_QSO_LOGGED = 5
TYPE_CLOSE = 6
TYPE_REPLAY = 7
TYPE_HALT_TX = 8
TYPE_FREE_TEXT = 9
TYPE_WSPR_DECODE = 10
TYPE_LOCATION = 11
TYPE_LOGGED_ADIF = 12
TYPE_HIGHLIGHT_CALLSIGN = 13
TYPE_SWITCH_CONFIG = 14
TYPE_CONFIGURE = 15

PACKET_TYPE_NAMES = {
    TYPE_HEARTBEAT: "heartbeat",
    TYPE_STATUS: "status",
    TYPE_DECODE: "decode",
    TYPE_CLEAR: "clear",
    TYPE_REPLY: "reply",
    TYPE_QSO_LOGGED: "qso_logged",
    TYPE_CLOSE: "close",
    TYPE_REPLAY: "replay",
    TYPE_HALT_TX: "halt_tx",
    TYPE_FREE_TEXT: "free_text",
    TYPE_WSPR_DECODE: "wspr_decode",
    TYPE_LOCATION: "location",
    TYPE_LOGGED_ADIF: "logged_adif",
    TYPE_HIGHLIGHT_CALLSIGN: "highlight_callsign",
    TYPE_SWITCH_CONFIG: "switch_config",
    TYPE_CONFIGURE: "configure",
}

GROUP_TOKEN_RE = re.compile(r"@([A-Z0-9_]+)", re.I)

GRID_RE = re.compile(r"\b([A-R]{2}\d{2}(?:[A-X]{2})?)\b", re.I)

NONCALL_WORDS = {
    "CQ", "QRZ", "DE", "HB", "HEARTBEAT", "SNR", "ACK", "ACK?", "INFO", "INFO?",
    "GRID", "GRID?", "STATUS", "MSG", "MSGS", "MSGS?", "QUERY", "QUERY?",
    "NO", "YES", "HEARING", "HEARING?", "ALLCALL", "APRSIS", "TO", "FROM",
    "CALL", "CALL?", "QSO", "73", "RR", "RRR", "FB", "GE", "GM", "GA",
    "GN", "TU", "PSE", "AGN", "SRI", "TEST", "DX", "QRP", "OM", "YL",
    "ANY", "LUC", "RELAY", "Q", "SNR?", "JS8", "JS8CALL",
}

# Shape of an amateur callsign (the base part, without /P or VE3/ additions):
# a 1-2 letter, digit+letter(s) or letter+digit prefix, one digit, then 1-4
# letters. KE8SWO, K9DGY, VA3FOJ, 2E0ABC, 9A1A, 4X1AB. Rejects band names
# (40M), times (0100Z), grids (EN82, EN82PI) and garbled runs (K9DGYMSG).
CALLSIGN_BASE_RE = re.compile(r"^(?:[A-Z]{1,2}|[0-9][A-Z]{1,2}|[A-Z][0-9])[0-9][A-Z]{1,4}$")
# Marks that ride along with callsigns in JS8 text: relay "K9DGY>", queries "WR4ITH?"
_CALL_STRIP = " ,:;>?<*.!()[]{}\"'"

# Regex: text starts with a plausible callsign or @GROUP — i.e. a message header
_FRAG_HEADER_RE = re.compile(
    r"^(?:[A-Z0-9]{3,10}(?:/[A-Z0-9]+)?\s*:|@[A-Z0-9_]+\s)",
    re.I
)


@dataclass
class PacketParseResult:
    text: Optional[str]
    packet_type: Optional[int]
    packet_type_name: Optional[str]
    parse_error: bool


def unpack_u32(buf: bytes, off: int) -> tuple[int, int]:
    return struct.unpack_from(">I", buf, off)[0], off + 4


def unpack_i32(buf: bytes, off: int) -> tuple[int, int]:
    return struct.unpack_from(">i", buf, off)[0], off + 4


def unpack_bool(buf: bytes, off: int) -> tuple[bool, int]:
    return (struct.unpack_from(">B", buf, off)[0] != 0), off + 1


def unpack_double(buf: bytes, off: int) -> tuple[float, int]:
    return struct.unpack_from(">d", buf, off)[0], off + 8


def unpack_qbytearray_utf8(buf: bytes, off: int) -> tuple[str, int]:
    n, off = unpack_u32(buf, off)
    if n == 0xFFFFFFFF:
        return "", off
    if off + n > len(buf):
        raise ValueError("qbytearray length exceeds packet size")
    s = buf[off:off + n].decode("utf-8", errors="replace")
    return s, off + n


def unpack_qtime(buf: bytes, off: int) -> tuple[int, int]:
    ms, off = unpack_u32(buf, off)
    return ms, off


def parse_wsjtx_packet(packet: bytes) -> PacketParseResult:
    if len(packet) < 12:
        return PacketParseResult(text=None, packet_type=None,
                                 packet_type_name=None, parse_error=True)
    try:
        magic, off = unpack_u32(packet, 0)
        if magic != MAGIC:
            return PacketParseResult(text=None, packet_type=None,
                                     packet_type_name=None, parse_error=False)
        _schema, off = unpack_u32(packet, off)
        packet_type, off = unpack_u32(packet, off)
        packet_type_name = PACKET_TYPE_NAMES.get(packet_type, f"type_{packet_type}")
        _wsjtx_id, off = unpack_qbytearray_utf8(packet, off)

        if packet_type != TYPE_DECODE:
            return PacketParseResult(text=None, packet_type=packet_type,
                                     packet_type_name=packet_type_name, parse_error=False)

        _new, off = unpack_bool(packet, off)
        _time_ms, off = unpack_qtime(packet, off)
        _snr, off = unpack_i32(packet, off)
        _dt, off = unpack_double(packet, off)
        _df, off = unpack_u32(packet, off)
        _mode, off = unpack_qbytearray_utf8(packet, off)
        text, off = unpack_qbytearray_utf8(packet, off)
        text = text.strip()
        return PacketParseResult(text=text or None, packet_type=packet_type,
                                 packet_type_name=packet_type_name, parse_error=False)
    except Exception as exc:
        print(f"[js8-tracker] packet parse error: {exc}", flush=True)
        return PacketParseResult(text=None, packet_type=None,
                                 packet_type_name=None, parse_error=True)


def canonical_call(token: Optional[str]) -> Optional[str]:
    """
    The base callsign in a token, or None if it is not a callsign.
    "K9DGY>" -> "K9DGY", "KE8SWO/P" -> "KE8SWO", "VE3/KE8SWO" -> "KE8SWO",
    "40M" -> None, "JS8CALL" -> None.
    """
    if not token:
        return None
    t = token.upper().strip(_CALL_STRIP)
    if not t or t.startswith("@") or t in NONCALL_WORDS:
        return None
    if not re.fullmatch(r"[A-Z0-9]+(?:/[A-Z0-9]+){0,2}", t):
        return None
    parts = [p for p in t.split("/") if CALLSIGN_BASE_RE.match(p) and p not in NONCALL_WORDS]
    if not parts:
        return None
    return max(parts, key=len)


def normalize_call(call: str) -> str:
    """Base callsign, or the cleaned token when it is not a callsign."""
    return canonical_call(call) or call.split("/")[0].upper().strip(_CALL_STRIP)


def sender_call(raw_text: Optional[str]) -> Optional[str]:
    """The sender's callsign as sent, suffix and prefix kept: "KE8SWO/P: @HB" -> "KE8SWO/P".
    None when the text doesn't start with a callsign and a colon."""
    m = re.match(r"^\s*([A-Z0-9]+(?:/[A-Z0-9]+){0,2})\s*:", (raw_text or "").upper())
    return m.group(1) if m and canonical_call(m.group(1)) else None


# Own-callsign rules, as in desktop JS8Call (and JS8-Tactical since 1.2.0-alpha.8):
# a portable or mobile station (KE8SWO/P, KE8SWO/M) is a station of its own.

def same_station(a: Optional[str], b: Optional[str]) -> bool:
    """The whole callsign, suffix included: KE8SWO and KE8SWO/P are different stations."""
    return bool(a and b) and a.strip().upper() == b.strip().upper()


def is_me(to: Optional[str], my_call: Optional[str]) -> bool:
    """Is a message to `to` for us? Our exact call, or the base of our call: a portable
    KE8SWO/P still answers to KE8SWO; the home station KE8SWO does not answer to KE8SWO/P."""
    if not (to and my_call):
        return False
    t, me = to.strip().upper(), my_call.strip().upper()
    return t == me or t == canonical_call(me)


def looks_like_callsign(token: str) -> bool:
    return canonical_call(token) is not None


def first_callsign(tokens: list[str]) -> Optional[str]:
    for token in tokens:
        call = canonical_call(token)
        if call:
            return call
    return None


def parse_snr(text: str) -> Optional[int]:
    match = re.search(r"\bSNR\s*([+\-]?\d+)\b", text.upper())
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def parse_group(text: str) -> Optional[str]:
    match = GROUP_TOKEN_RE.search(text.upper())
    if not match:
        return None
    return "@" + match.group(1).upper()


def classify_line(raw_text: str) -> Optional[ParsedEvent]:
    text = raw_text.strip().upper()
    if not text:
        return None
    if re.fullmatch(r"[A-Z0-9/]+\s*:\s*", text):
        return None

    group_name = parse_group(text)
    snr = parse_snr(text)
    grid_in_text = None
    grid_match = GRID_RE.search(text)
    if grid_match:
        grid_in_text = grid_match.group(1).upper()

    source_station: Optional[str] = None
    target_station: Optional[str] = None
    parser_note: Optional[str] = None
    event_type = EventType.UNKNOWN.value
    hearing_layer: HearingLayer = "inferred"
    confidence: Confidence = "low"

    if ":" in text:
        left, right = text.split(":", 1)
        left_tokens = left.strip().split()
        right_tokens = right.strip().split()
        source_station = first_callsign(left_tokens)
        target_station = first_callsign(right_tokens)

        # Helper: check for a keyword token in the right side of A: B ...
        right_text = right.strip()
        def has_token(*tokens):
            for tok in tokens:
                if re.search(r"\b" + re.escape(tok) + r"\b", right_text):
                    return True
            return False

        if group_name and source_station:
            event_type = EventType.BROADCAST_GROUP.value
            hearing_layer = "reported"
            confidence = "high"
        elif "HEARTBEAT" in text and source_station and target_station:
            event_type = EventType.HEARTBEAT_REPORT.value
            hearing_layer = "reported"
            confidence = "high"
        elif re.search(r"\bSNR\b", text) and source_station and target_station:
            event_type = EventType.SNR_REPORT.value
            hearing_layer = "reported"
            confidence = "high" if snr is not None else "medium"
        elif has_token("MSG", "MSGS", "MSGS?") and source_station and target_station:
            event_type = EventType.DIRECTED_MESSAGE.value
            hearing_layer = "reported"
            confidence = "medium"
        elif has_token("ACK", "ACK?", "RR", "RRR", "NO", "YES", "73") and source_station and target_station:
            event_type = EventType.DIRECTED_ACK.value
            hearing_layer = "reported"
            confidence = "medium"
        elif has_token("QUERY", "QUERY?") and source_station and target_station:
            event_type = EventType.DIRECTED_QUERY.value
            hearing_layer = "reported"
            confidence = "medium"
        elif has_token("INFO", "INFO?") and source_station and target_station:
            event_type = EventType.DIRECTED_INFO.value
            hearing_layer = "reported"
            confidence = "medium"
        elif has_token("GRID", "GRID?") and source_station and target_station:
            event_type = EventType.DIRECTED_GRID.value
            hearing_layer = "reported"
            confidence = "medium"
        elif has_token("STATUS", "STATUS?") and source_station and target_station:
            event_type = EventType.DIRECTED_STATUS.value
            hearing_layer = "reported"
            confidence = "medium"
        elif re.search(r"\bHEARING\?", right_text) and source_station and target_station:
            # Query form: "can you hear me?"
            event_type = EventType.DIRECTED_HEARING_QUERY.value
            hearing_layer = "reported"
            confidence = "medium"
        elif re.search(r"\bHEARING\b(?!\?)", right_text) and source_station and target_station:
            # Statement form: "I can hear you" — explicit confirmed reception
            event_type = EventType.DIRECTED_HEARING.value
            hearing_layer = "reported"
            confidence = "high"
            # Parse any additional callsigns after HEARING as also-heard stations
            # e.g. "A: B HEARING C D E" means A heard B, C, D, and E
            hearing_extras = []
            for t in right_tokens:
                call = canonical_call(t)
                if call and call != target_station and call not in hearing_extras:
                    hearing_extras.append(call)
            if hearing_extras:
                parser_note = f"also heard: {' '.join(hearing_extras)}"
        elif has_token("RELAY") and source_station and target_station:
            event_type = EventType.DIRECTED_RELAY.value
            hearing_layer = "reported"
            confidence = "medium"
        elif source_station and target_station:
            # Bare "A: B" = right side has only callsign(s), no keyword payload
            non_call_tokens = [t for t in right_tokens if not looks_like_callsign(t)]
            if not non_call_tokens:
                event_type = EventType.DIRECTED_CALL.value
                hearing_layer = "reported"
                confidence = "medium"
                parser_note = "bare directed call"
            else:
                # Has unrecognized content — still directed, low confidence
                event_type = EventType.DIRECTED_MESSAGE.value
                hearing_layer = "reported"
                confidence = "low"
                parser_note = "unrecognized marker, classified as directed message"
        elif source_station and not target_station and right_tokens:
            # A: <no callsign> content — activity from source
            event_type = EventType.ACTIVITY_INFERRED.value
            hearing_layer = "inferred"
            confidence = "low"
            parser_note = "source only, no target callsign found"
    else:
        tokens = text.split()
        target_station = first_callsign(tokens)
        if group_name and target_station:
            event_type = EventType.BROADCAST_GROUP.value
            hearing_layer = "direct"
            confidence = "medium"
        elif "CQ" in text and target_station:
            event_type = EventType.BROADCAST_CQ.value
            hearing_layer = "direct"
            confidence = "medium"
        elif "HEARTBEAT" in text and target_station:
            event_type = EventType.HEARTBEAT_DIRECT.value
            hearing_layer = "direct"
            confidence = "high"
        elif target_station and snr is not None:
            event_type = EventType.ACTIVITY_DIRECT.value
            hearing_layer = "direct"
            confidence = "medium"
        elif target_station:
            event_type = EventType.ACTIVITY_INFERRED.value
            hearing_layer = "inferred"
            confidence = "low"
            parser_note = "single callsign from ambiguous direct text"

    if event_type == EventType.UNKNOWN.value and not target_station and not source_station and not group_name:
        return None

    tac = extract_tactical(
        raw_text,
        source_station=source_station,
        target_station=target_station,
        group_name=group_name,
    )

    return ParsedEvent(
        id=str(uuid.uuid4()),
        timestamp=utc_now(),
        raw_text=raw_text,
        event_type=event_type,
        source_station=source_station,
        target_station=target_station,
        group_name=group_name,
        snr=snr,
        hearing_layer=hearing_layer,
        confidence=confidence,
        grid_in_text=grid_in_text,
        parser_note=parser_note,
        tactical_type=tac.tactical_type,
        priority=tac.priority,
    )


def _is_fragment_header(text: str) -> bool:
    """Return True if text looks like the start of a new message."""
    return bool(_FRAG_HEADER_RE.match(text.strip()))


class FragmentBuffer:
    """
    Accumulates JS8Call message fragments and flushes when a new message
    starts or the timeout expires.

    JS8Call splits long decoded text at ~12-character boundaries and emits
    each chunk as a separate UDP decode packet. Fragments arrive in order
    with no sequence numbers. A new message always starts with a callsign
    or @GROUP token; continuation fragments do not.
    """
    def __init__(self) -> None:
        self._buf: str = ""
        self._last_at: float = 0.0
        self._lock = threading.Lock()

    def push(self, text: str) -> Optional[str]:
        """
        Add a text fragment. Returns a completed message if one is ready,
        otherwise None.

        Rules:
        - If text looks like a new message header AND the buffer is non-empty,
          flush the buffer first (return it), then start a new buffer with text.
        - If text looks like a new message header AND buffer is empty,
          start buffering it (it may have continuations).
        - If text does NOT look like a header, it's a continuation — append.
        - If FRAG_TIMEOUT_SECS has elapsed since last fragment, flush and restart.
        """
        now = time.time()
        with self._lock:
            # Timeout: flush stale buffer
            if self._buf and (now - self._last_at) > FRAG_TIMEOUT_SECS:
                flushed = self._buf.strip()
                self._buf = text
                self._last_at = now
                return flushed if flushed else None

            is_header = _is_fragment_header(text)

            if is_header and self._buf:
                # New message starting — flush current buffer
                flushed = self._buf.strip()
                self._buf = text
                self._last_at = now
                return flushed if flushed else None
            else:
                # Continuation or first fragment — append
                self._buf += text
                self._last_at = now
                # Safety cap
                if len(self._buf) > FRAG_MAX_LEN:
                    flushed = self._buf.strip()
                    self._buf = ""
                    return flushed
                return None

    def flush(self) -> Optional[str]:
        """Force-flush whatever is in the buffer."""
        with self._lock:
            if self._buf:
                flushed = self._buf.strip()
                self._buf = ""
                return flushed
            return None


JS8_BAND_MAP = [
    (1_840_000,  "160m"),
    (3_578_000,  "80m"),
    (7_078_000,  "40m"),
    (10_130_000, "30m"),
    (14_078_000, "20m"),
    (18_104_000, "17m"),
    (21_078_000, "15m"),
    (24_922_000, "12m"),
    (28_078_000, "10m"),
    (50_318_000, "6m"),
]


def freq_to_band(freq_hz: Optional[int]) -> Optional[str]:
    """Map a dial frequency in Hz to a band name."""
    if not freq_hz:
        return None
    for center, band in JS8_BAND_MAP:
        if abs(freq_hz - center) <= 100_000:
            return band
    return f"{freq_hz // 1_000_000}m"  # fallback: raw MHz


def freq_to_band_mhz(mhz: float) -> Optional[str]:
    return freq_to_band(int(round(mhz * 1_000_000)))


# ------------------------------------------------------------
# Frame assembly from the JS8Call API (RX.ACTIVITY with BITS)
# ------------------------------------------------------------
# Every RX.ACTIVITY packet is one frame. params.BITS carries the JS8 frame
# flags: 1 = first frame of a message, 2 = last frame, 3 = both (a whole
# message in one frame), 0 = a middle frame. Frames of one message share an
# audio OFFSET, and other stations can be sending at the same time on other
# offsets, so each offset gets its own buffer.

FRAME_FIRST = 1
FRAME_LAST = 2
OFFSET_TOLERANCE_HZ = 10

# JS8 SPEED value -> seconds per frame
FRAME_PERIOD_SECS = {0: 15.0, 1: 10.0, 2: 6.0, 4: 30.0, 8: 4.0}


def frame_period(speed: Optional[int]) -> float:
    return FRAME_PERIOD_SECS.get(speed if speed is not None else 0, 15.0)


@dataclass
class AssembledMessage:
    text: str
    offset: int
    speed: int
    frames: int
    missing: list[str]          # subset of ["start", "end"], in that order
    rx_snr: Optional[int] = None  # mean decode SNR of the frames received

    @property
    def complete(self) -> bool:
        return not self.missing

    @property
    def missing_parts(self) -> str:
        return ",".join(self.missing)


@dataclass
class _OpenMessage:
    offset: int
    speed: int
    parts: list[str]
    last_at: float
    missing_start: bool
    snrs: list = None

    def __post_init__(self) -> None:
        if self.snrs is None:
            self.snrs = []

    def finish(self, missing_end: bool) -> AssembledMessage:
        missing = []
        if self.missing_start:
            missing.append("start")
        if missing_end:
            missing.append("end")
        text = re.sub(r"\s+", " ", "".join(self.parts)).strip()
        return AssembledMessage(text=text[:FRAG_MAX_LEN], offset=self.offset, speed=self.speed,
                                frames=len(self.parts),
                                missing=missing,
                                rx_snr=round(sum(self.snrs) / len(self.snrs)) if self.snrs else None)


# How long an unfinished message waits for its next frame, in frame periods.
# JS8Call decodes in several passes, so frames of one message often arrive
# late or bunched up: in ALL.TXT 1% of gaps inside complete messages are 13
# or more periods. Waiting longer only delays flushing a message whose last
# frame never comes; a new first frame on the same offset still closes it at
# once. The same timing noise is why a lost middle frame cannot be detected:
# JS8 frames carry no sequence number.
EXPIRE_FRAME_PERIODS = 15


class FrameAssembler:
    """
    Joins RX.ACTIVITY frames into whole messages using the BITS flags.

    push() returns the messages finished by this frame (usually zero or one,
    two when a new first frame closes an unfinished message on the same
    offset). expire() returns messages whose next frame never came; call it
    every few seconds.
    """

    def __init__(self) -> None:
        self._open: dict[int, _OpenMessage] = {}
        self._lock = threading.Lock()

    def _find(self, offset: int) -> Optional[int]:
        for key in self._open:
            if abs(key - offset) <= OFFSET_TOLERANCE_HZ:
                return key
        return None

    def push(self, text: str, bits: int, offset: int, speed: Optional[int] = 0,
             now: Optional[float] = None, snr: Optional[int] = None) -> list[AssembledMessage]:
        now = time.time() if now is None else now
        speed = speed or 0
        text = text.replace("♢", "")
        done: list[AssembledMessage] = []
        with self._lock:
            done.extend(self._expire_locked(now))
            key = self._find(offset)
            msg = self._open.get(key) if key is not None else None

            if bits & FRAME_FIRST:
                if msg is not None:
                    done.append(self._open.pop(key).finish(missing_end=True))
                msg = _OpenMessage(offset=offset, speed=speed, parts=[], last_at=now,
                                   missing_start=False)
                self._open[offset] = msg
                key = offset
            elif msg is None:
                msg = _OpenMessage(offset=offset, speed=speed, parts=[], last_at=now,
                                   missing_start=True)
                self._open[offset] = msg
                key = offset

            msg.parts.append(text)
            msg.last_at = now
            if isinstance(snr, (int, float)):
                msg.snrs.append(snr)

            if bits & FRAME_LAST:
                done.append(self._open.pop(key).finish(missing_end=False))
        return done

    def _expire_locked(self, now: float) -> list[AssembledMessage]:
        done = []
        for key in list(self._open):
            msg = self._open[key]
            if now - msg.last_at > EXPIRE_FRAME_PERIODS * frame_period(msg.speed) + 5:
                done.append(self._open.pop(key).finish(missing_end=True))
        return done

    def expire(self, now: Optional[float] = None) -> list[AssembledMessage]:
        now = time.time() if now is None else now
        with self._lock:
            return self._expire_locked(now)


def build_sample_decode_packet(text: str) -> bytes:
    def pack_u32(x: int) -> bytes:
        return struct.pack(">I", x)

    def pack_i32(x: int) -> bytes:
        return struct.pack(">i", x)

    def pack_bool(b: bool) -> bytes:
        return struct.pack(">B", 1 if b else 0)

    def pack_double(x: float) -> bytes:
        return struct.pack(">d", x)

    def pack_qbytearray(s: str) -> bytes:
        b = s.encode("utf-8")
        return pack_u32(len(b)) + b

    out = bytearray()
    out += pack_u32(MAGIC)
    out += pack_u32(2)
    out += pack_u32(TYPE_DECODE)
    out += pack_qbytearray("JS8Call")
    out += pack_bool(True)
    out += pack_u32(0)
    out += pack_i32(0)
    out += pack_double(0.0)
    out += pack_u32(0)
    out += pack_qbytearray("JS8")
    out += pack_qbytearray(text)
    out += pack_bool(False)
    out += pack_bool(False)
    return bytes(out)
