"""Transmit support: report forms, on-air text, confirm tokens and schedules.

Nothing in this module talks to the radio. The backend sends through the
JS8Call API only when a confirm token from prepare() is redeemed, and the UI
only redeems one after the operator has seen the exact text. Schedules make
a report *due*; the operator still confirms each one.

Report text follows JS8-Tactical's format so their app and ours read each
other: "@TEAM #SPOT S:2 A:DIGGING L:EN82LK T:101500Z".
"""

from __future__ import annotations

import math
import re
import secrets
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from parsing import looks_like_callsign
from tactical_parser import JS8T_TYPES, parse_js8t_report

# ---- forms --------------------------------------------------------------------
# key = on-air key, name = our field name (see tactical_parser.JS8T_TYPES)

FORMS: list[dict] = [
    {"tag": "CHECKIN", "label": "Check-in", "fields": [
        {"key": "S", "label": "Status", "kind": "choice", "options": ["GOOD", "NEED", "EMERG"]},
        {"key": "L", "label": "Location", "kind": "location"},
        {"key": "N", "label": "Note", "hint": "Optional"}]},
    {"tag": "SITREP", "label": "Situation report", "fields": [
        {"key": "S", "label": "Status", "kind": "choice", "options": ["GREEN", "AMBER", "RED"]},
        {"key": "L", "label": "Location", "kind": "location"},
        {"key": "R", "label": "Needs", "hint": "Water, fuel, medical..."},
        {"key": "N", "label": "Notes"}]},
    {"tag": "SPOT", "label": "Spot report", "fields": [
        {"key": "S", "label": "Size", "hint": "How many / how big"},
        {"key": "A", "label": "Activity", "hint": "What they are doing"},
        {"key": "L", "label": "Location", "kind": "location"},
        {"key": "T", "label": "Time", "kind": "time"}]},
    {"tag": "SALUTE", "label": "SALUTE report", "fields": [
        {"key": "S", "label": "Size", "hint": "Number of people or vehicles"},
        {"key": "A", "label": "Activity", "hint": "What they are doing"},
        {"key": "L", "label": "Location", "kind": "location"},
        {"key": "U", "label": "Unit", "hint": "Who: uniforms, markings, civilians"},
        {"key": "T", "label": "Time", "kind": "time"},
        {"key": "E", "label": "Equipment", "hint": "Vehicles, gear"}]},
    {"tag": "POSREP", "label": "Position report", "fields": [
        {"key": "L", "label": "Location", "kind": "location"},
        {"key": "S", "label": "Status", "hint": "Moving, holding, arrived..."},
        {"key": "T", "label": "Time", "kind": "time"}]},
    {"tag": "WX", "label": "Weather", "fields": [
        {"key": "L", "label": "Location", "kind": "location"},
        {"key": "T", "label": "Observed", "kind": "time"},
        {"key": "C", "label": "Conditions", "hint": "Clear, overcast, rain, fog, snow..."},
        {"key": "TEMP", "label": "Temperature", "hint": "e.g. 41F or 5C"},
        {"key": "W", "label": "Wind", "hint": "e.g. NW 15G25 MPH"},
        {"key": "P", "label": "Pressure", "hint": "e.g. 1013 MB falling"},
        {"key": "R", "label": "Precipitation", "hint": "e.g. 0.4 IN last 24 h"},
        {"key": "V", "label": "Visibility", "hint": "e.g. 2 MI"}]},
    {"tag": "JAM", "label": "Interference / jamming", "fields": [
        {"key": "F", "label": "Frequency", "hint": "Dial in kHz, e.g. 7078"},
        {"key": "Y", "label": "Type", "kind": "choice", "options": ["NOISE", "CARRIER", "SWEEP", "PULSE", "VOICE", "OTHER"]},
        {"key": "S", "label": "Strength", "hint": "e.g. S9, or 15DB over normal"},
        {"key": "E", "label": "Effect", "kind": "choice", "options": ["DEGRADED", "DENIED"]},
        {"key": "L", "label": "Location", "kind": "location"},
        {"key": "T", "label": "Time", "kind": "time"},
        {"key": "N", "label": "Note", "hint": "Since when, pattern, other bands"}]},
    {"tag": "SWX", "label": "Space weather", "fields": [
        {"key": "F", "label": "Solar flux (SFI)"},
        {"key": "K", "label": "K index"},
        {"key": "T", "label": "Observed", "kind": "time"}]},
]
FORMS_BY_TAG = {f["tag"]: f for f in FORMS}
assert set(FORMS_BY_TAG) == set(JS8T_TYPES), "forms and parser must cover the same report types"

MAX_TEXT = 300          # long messages tie up the frequency; JS8Call itself allows more


class TxError(ValueError):
    pass


def clean_value(value: str) -> str:
    """Upper case, printable ASCII, no '#' or ':' (they separate fields), single spaces."""
    v = str(value or "").upper()
    v = re.sub(r"[#:]", " ", v)
    v = re.sub(r"[^ -~]", "", v)
    return re.sub(r"\s+", " ", v).strip()


def dtg(now: datetime) -> str:
    """Date-time group, e.g. '101530Z'."""
    now = now.astimezone(timezone.utc)
    return f"{now.day:02d}{now.hour:02d}{now.minute:02d}Z"


def check_destination(to: str) -> str:
    t = (to or "").strip().upper()
    if re.fullmatch(r"@[A-Z0-9/]{2,16}", t) or looks_like_callsign(t):
        return t
    raise TxError(f"'{to}' is not a callsign or @GROUP")


def encode_report(tag: str, values: dict, to: str, now: datetime) -> str:
    """'@TEAM #SPOT S:2 ...'. A time field of 'NOW' (or blank time on a
    scheduled send) becomes the date-time group at the moment of encoding."""
    form = FORMS_BY_TAG.get((tag or "").upper())
    if not form:
        raise TxError(f"unknown report type '{tag}'")
    dest = check_destination(to)
    parts = [dest, f"#{form['tag']}"]
    for f in form["fields"]:
        raw = values.get(f["key"], "")
        if f.get("kind") == "time" and str(raw).strip().upper() == "NOW":
            raw = dtg(now)
        v = clean_value(raw)
        if v:
            parts.append(f"{f['key']}:{v}")
    if len(parts) == 2:
        raise TxError("fill in at least one field")
    return " ".join(parts)


def check_text(text: str) -> str:
    t = re.sub(r"\s+", " ", str(text or "")).strip().upper()
    if not t:
        raise TxError("nothing to send")
    if re.search(r"[^ -~]", t):
        raise TxError("only plain ASCII characters can be sent")
    if len(t) > MAX_TEXT:
        raise TxError(f"message is {len(t)} characters; keep it under {MAX_TEXT}")
    return t


FRAME_SECONDS = {0: 15, 1: 10, 2: 6, 4: 30, 8: 4}
SPEED_NAMES = {0: "Normal", 1: "Fast", 2: "Turbo", 4: "Slow", 8: "Ultra"}


def estimate(text: str, my_call: Optional[str], speed: Optional[int]) -> dict:
    """Rough airtime. A JS8 data frame carries about a dozen characters of
    typical text; JS8Call adds 'CALL: ' in front."""
    n = len(text) + len(my_call or "") + 2
    frames = max(1, math.ceil(n / 12))
    sp = speed if speed in FRAME_SECONDS else 0
    return {"frames": frames, "seconds": frames * FRAME_SECONDS[sp], "speed": SPEED_NAMES[sp],
            "speed_known": speed in FRAME_SECONDS}


def round_trips(text: str) -> bool:
    """Our own parser reads the report back with the same type (sanity check)."""
    return parse_js8t_report(text) is not None


# ---- confirm tokens -----------------------------------------------------------

@dataclass
class Pending:
    text: str
    expires: datetime
    source: str = "composer"            # composer | schedule:<id> | agn:<event> | net-hb:<plan> | net:<action>
    payload: Optional[dict] = None      # what a non-text action (a QSY) will do


KIND_WORDS = {"tx": "a transmission", "net": "a frequency change", "post": "posting a message",
              "quiet": "a JS8Call settings change"}


def token_kind(source: str) -> str:
    """'net:...' -> frequency change, 'post' -> post for pickup, 'quiet:...' -> JS8Call
    settings (quiet mode), anything else transmits."""
    if source.startswith("quiet:"):
        return "quiet"
    return "net" if source.startswith("net:") else "post" if source == "post" else "tx"


class PendingStore:
    """Single-use tokens: the text the operator saw is the text that is sent."""

    TTL = timedelta(minutes=2)

    def __init__(self):
        self._lock = threading.Lock()
        self._items: dict[str, Pending] = {}

    def add(self, text: str, now: datetime, source: str = "composer",
            payload: Optional[dict] = None) -> tuple[str, datetime]:
        token = secrets.token_urlsafe(16)
        exp = now + self.TTL
        with self._lock:
            self._items = {k: v for k, v in self._items.items() if v.expires > now}
            self._items[token] = Pending(text, exp, source, payload)
        return token, exp

    def take(self, token: str, now: datetime, kind: Optional[str] = None) -> Pending:
        """Redeem a token. With `kind`, a token of another kind is refused and left
        unused: a transmit confirmation can't change frequency or post, and the reverse."""
        with self._lock:
            p = self._items.get(token or "")
            if p is not None and kind is not None and token_kind(p.source) != kind:
                raise TxError(f"that confirmation is for {KIND_WORDS[token_kind(p.source)]}, not {KIND_WORDS[kind]}")
            p = self._items.pop(token or "", None)
        if p is None:
            raise TxError("this confirmation was already used or never existed; review the message again")
        if p.expires <= now:
            raise TxError("this confirmation expired; review the message again")
        return p


# ---- storage: log and schedules -------------------------------------------------

def init_schema(cur: sqlite3.Cursor) -> None:
    cur.execute("""
        CREATE TABLE IF NOT EXISTS tx_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sent_at TEXT NOT NULL,
            text TEXT NOT NULL,
            mode TEXT NOT NULL,          -- send | box
            source TEXT NOT NULL,
            result TEXT NOT NULL,        -- sent | error: ...
            keyed_at TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS tx_schedule (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            label TEXT,
            to_dest TEXT NOT NULL,
            report_type TEXT NOT NULL,
            values_json TEXT NOT NULL,
            next_due TEXT NOT NULL,
            repeat_minutes INTEGER NOT NULL DEFAULT 0,
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            last_sent_at TEXT
        )
    """)


def log_tx(cur: sqlite3.Cursor, now: datetime, text: str, mode: str, source: str, result: str) -> int:
    cur.execute("INSERT INTO tx_log (sent_at, text, mode, source, result) VALUES (?, ?, ?, ?, ?)",
                (now.isoformat(), text, mode, source, result))
    return cur.lastrowid


def mark_keyed(cur: sqlite3.Cursor, now: datetime, within: timedelta = timedelta(minutes=3)) -> None:
    """JS8Call keyed the radio: credit the newest unkeyed 'send' in the last few minutes."""
    cur.execute("""
        UPDATE tx_log SET keyed_at = ? WHERE id = (
            SELECT id FROM tx_log WHERE mode = 'send' AND result = 'sent' AND keyed_at IS NULL
              AND sent_at >= ? ORDER BY sent_at DESC LIMIT 1)
    """, (now.isoformat(), (now - within).isoformat()))


def advance_schedule(cur: sqlite3.Cursor, sid: int, now: datetime, sent: bool) -> None:
    row = cur.execute("SELECT next_due, repeat_minutes FROM tx_schedule WHERE id = ?", (sid,)).fetchone()
    if not row:
        return
    due, rep = datetime.fromisoformat(row[0]), int(row[1])
    if rep <= 0:
        cur.execute("UPDATE tx_schedule SET enabled = 0, last_sent_at = COALESCE(?, last_sent_at) WHERE id = ?",
                    (now.isoformat() if sent else None, sid))
        return
    step = timedelta(minutes=rep)
    while due <= now:              # skip slots missed while nobody was there
        due += step
    cur.execute("UPDATE tx_schedule SET next_due = ?, last_sent_at = COALESCE(?, last_sent_at) WHERE id = ?",
                (due.isoformat(), now.isoformat() if sent else None, sid))


# ---- resend requests (AGN?) -------------------------------------------------------

OFFSET_MATCH_HZ = 10                    # same audio offset = same transmitting station, usually
OFFSET_MATCH_WINDOW = timedelta(minutes=10)


def agn_plan(cur: sqlite3.Cursor, event_id: str, my_call: Optional[str]) -> dict:
    """Who to ask to repeat a partial message, and what could go wrong.

    'CALL AGN?' makes CALL's JS8Call send its last transmission again. The
    sender is known unless the first frame (which carries it) was lost; then
    the station last heard on the same audio offset is offered as 'likely'.
    """
    row = cur.execute(
        "SELECT id, timestamp, source_station, band, offset_hz, missing_parts FROM events WHERE id = ?",
        (event_id,),
    ).fetchone()
    if not row:
        raise TxError("that message is no longer stored")
    _, ts, sender, band, offset, missing = row
    if not missing:
        raise TxError("that message arrived complete; nothing to ask for")
    when = datetime.fromisoformat(ts)
    likely = False
    if not sender and offset is not None:
        best = None
        for call, t, off in cur.execute("""
            SELECT source_station, timestamp, offset_hz FROM events
            WHERE source_station IS NOT NULL AND source_station != COALESCE(?, '')
              AND offset_hz IS NOT NULL AND ABS(offset_hz - ?) <= ?
              AND (? IS NULL OR band = ?) AND timestamp BETWEEN ? AND ? AND id != ?
        """, (my_call, offset, OFFSET_MATCH_HZ, band, band,
              (when - OFFSET_MATCH_WINDOW).isoformat(), (when + OFFSET_MATCH_WINDOW).isoformat(), event_id)):
            gap = abs((datetime.fromisoformat(t) - when).total_seconds())
            if best is None or gap < best[0]:
                best = (gap, call)
        if best:
            sender, likely = best[1], True
    if not sender:
        raise TxError("sender unknown: the first frame (which carries the callsign) was lost, "
                      "and no station was heard on that audio offset around then")
    if my_call and sender == my_call:
        raise TxError("that partial message is your own transmission")

    warnings = []
    if likely:
        warnings.append(f"Sender not received; {sender} was heard on the same audio offset ({offset} Hz) "
                        "around then, so it is probably theirs.")
    later = cur.execute(
        "SELECT COUNT(*) FROM events WHERE source_station = ? AND timestamp > ? AND id != ?",
        (sender, ts, event_id),
    ).fetchone()[0]
    if later:
        warnings.append(f"{sender} has sent {later} message{'s' if later != 1 else ''} since. "
                        "AGN? repeats their latest transmission, which may not be this one.")
    asked = cur.execute(
        "SELECT sent_at FROM tx_log WHERE source = ? AND result = 'sent' ORDER BY id DESC LIMIT 1",
        (f"agn:{event_id}",),
    ).fetchone()
    if asked:
        mins = max(0, round((datetime.now(timezone.utc) - datetime.fromisoformat(asked[0])).total_seconds() / 60))
        warnings.append(f"You already asked for this one {mins} min ago.")
    return {"text": f"{sender} AGN?", "call": sender, "likely": likely, "warnings": warnings}


# ---- SNR: ask a station how it hears us, or tell it how we hear it ----

def format_snr(snr: int) -> str:
    """JS8Call's own form: sign and two digits, '+05', '-12'."""
    return f"{int(snr):+03d}"


def snr_plan(cur, call: str, kind: str, now: datetime, my_call: str = "") -> dict:
    """kind 'ask': 'CALL SNR?' or '@GROUP SNR?' (JS8Call there answers automatically,
    every group member that hears us). kind 'tell': 'CALL SNR -12' from the last
    decode we heard from that station (one station only)."""
    call = (call or "").strip().upper()
    is_group = bool(re.fullmatch(r"@[A-Z0-9/]{2,16}", call))
    if is_group:
        if kind == "tell":
            raise TxError("an SNR report goes to one station, not a group")
        return {"text": f"{call} SNR?", "heard": None, "age_min": None,
                "warnings": [f"Every station in {call} that hears you answers; expect several replies over the next few minutes."]}
    if not looks_like_callsign(call):
        raise TxError(f"'{call}' is not a callsign or @GROUP")
    if my_call and call == my_call.upper():
        raise TxError("that is your own callsign")
    cur.execute("""SELECT rx_snr, timestamp FROM events
                   WHERE source_station = ? AND rx_snr IS NOT NULL
                   ORDER BY timestamp DESC LIMIT 1""", (call,))
    row = cur.fetchone()
    heard = {"snr": row[0], "at": row[1]} if row else None
    warnings = []
    age_min = None
    if heard:
        try:
            age_min = (now - datetime.fromisoformat(heard["at"])).total_seconds() / 60
        except (TypeError, ValueError):
            pass
    if kind == "ask":
        text = f"{call} SNR?"
        if heard is None:
            warnings.append(f"You have not decoded {call}; they may not hear you either.")
    elif kind == "tell":
        if heard is None:
            raise TxError(f"no decode from {call} with an SNR to report")
        text = f"{call} SNR {format_snr(heard['snr'])}"
        if age_min is not None and age_min > 30:
            warnings.append(f"That SNR is from {int(age_min)} min ago; conditions may have changed.")
    else:
        raise TxError("kind must be 'ask' or 'tell'")
    return {"text": text, "heard": heard, "age_min": round(age_min) if age_min is not None else None,
            "warnings": warnings}
