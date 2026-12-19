"""Net switcher: plans for nets (frequency, offset, speed, UTC schedule,
heartbeat), when each is due, and the one active net session.

Nothing here touches the radio. The backend sends RIG.SET_FREQ /
MODE.SET_SPEED only when the operator confirms a switch, and a heartbeat
only through the transmit confirm path.
"""

from __future__ import annotations

import csv
import io
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Optional


SPEEDS = {"SLOW": 4, "NORMAL": 0, "FAST": 1, "TURBO": 2, "ULTRA": 8}
SPEED_NAMES = {v: k.title() for k, v in SPEEDS.items()}

# Decode floors (JS8Call-improved 3.0.3, JS8Submode.cpp rxSNRThreshold). SNR is
# measured against the same 2500 Hz noise at every speed, so one reading is
# comparable across speeds; the floor is what changes.
DECODE_FLOOR = {"Turbo": -20, "Fast": -22, "Normal": -24, "Slow": -28}
SPEED_MARGIN = 3


def speed_advice(snrs) -> dict | None:
    """The fastest speed the weaker of these SNRs clears by SPEED_MARGIN dB
    (Ultra left out: not every JS8Call has it). None without readings."""
    vals = [s for s in snrs if s is not None]
    if not vals:
        return None
    w = min(vals)
    for name in ("Turbo", "Fast", "Normal", "Slow"):
        if w >= DECODE_FLOOR[name] + SPEED_MARGIN:
            return {"speed": name, "weakest": w, "margin": w - DECODE_FLOOR[name], "ok": True}
    slow = DECODE_FLOOR["Slow"]
    return {"speed": "Slow" if w >= slow else None, "weakest": w, "margin": w - slow, "ok": False}
DAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
DUE_GRACE = timedelta(minutes=30)       # a missed start still asks for this long (or the net's duration)


class NetError(ValueError):
    pass


# Amateur band edges (Region 2, Hz). Nets may sit anywhere inside a band,
# not only on the standard JS8 frequencies.
HAM_BANDS = [
    ("160m", 1_800_000, 2_000_000), ("80m", 3_500_000, 4_000_000), ("60m", 5_330_000, 5_407_000),
    ("40m", 7_000_000, 7_300_000), ("30m", 10_100_000, 10_150_000), ("20m", 14_000_000, 14_350_000),
    ("17m", 18_068_000, 18_168_000), ("15m", 21_000_000, 21_450_000), ("12m", 24_890_000, 24_990_000),
    ("10m", 28_000_000, 29_700_000), ("6m", 50_000_000, 54_000_000), ("2m", 144_000_000, 148_000_000),
    ("70cm", 420_000_000, 450_000_000),
]


def ham_band(hz: Optional[int]) -> Optional[str]:
    if not hz:
        return None
    return next((name for name, lo, hi in HAM_BANDS if lo <= hz <= hi), None)


def init_schema(cur: sqlite3.Cursor) -> None:
    cur.execute(RECENT_SCHEMA)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS net_plans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            group_name TEXT,
            dial_hz INTEGER NOT NULL,
            offset_hz INTEGER,
            speed INTEGER,
            days TEXT NOT NULL DEFAULT 'MON,TUE,WED,THU,FRI,SAT,SUN',
            on_date TEXT,                  -- 'YYYY-MM-DD' (UTC): a one-off net on that date only; days ignored
            start_utc TEXT,                -- 'HH:MM', NULL = switch by hand only
            duration_min INTEGER,          -- NULL = stay until something else
            heartbeat_min INTEGER,         -- NULL = no heartbeat prompts
            notes TEXT,
            enabled INTEGER NOT NULL DEFAULT 1,
            quiet INTEGER NOT NULL DEFAULT 0,  -- offer quiet mode (auto reply / HB networking off) with the switch
            auto_quiet INTEGER NOT NULL DEFAULT 0,  -- quiet goes on/off by itself at start/end (autoquiet.py)
            last_handled_at TEXT           -- start time of the last occurrence switched or skipped
        )
    """)
    cols = {r[1] for r in cur.execute("PRAGMA table_info(net_plans)")}
    if "quiet" not in cols:
        cur.execute("ALTER TABLE net_plans ADD COLUMN quiet INTEGER NOT NULL DEFAULT 0")
    if "auto_quiet" not in cols:
        cur.execute("ALTER TABLE net_plans ADD COLUMN auto_quiet INTEGER NOT NULL DEFAULT 0")
    if "on_date" not in cols:
        cur.execute("ALTER TABLE net_plans ADD COLUMN on_date TEXT")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS net_session (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            plan_id INTEGER NOT NULL,
            switched_at TEXT NOT NULL,
            ends_at TEXT,
            prev_dial_hz INTEGER,
            prev_offset_hz INTEGER,
            prev_speed INTEGER,
            last_hb_at TEXT,
            return_handled INTEGER NOT NULL DEFAULT 0
        )
    """)


# ---- validation -----------------------------------------------------------------

def validate_plan(p: dict) -> dict:
    name = str(p.get("name") or "").strip()
    if not name or len(name) > 40:
        raise NetError("give the net a name (up to 40 characters)")
    group = str(p.get("group_name") or "").strip().upper() or None
    if group and not re.fullmatch(r"@[A-Z0-9/]{2,16}", group):
        raise NetError("group must look like @GHOSTNET")
    try:
        dial = int(p.get("dial_hz"))
    except (TypeError, ValueError):
        raise NetError("dial frequency is required")
    if ham_band(dial) is None:
        raise NetError(f"{dial / 1e6:.3f} MHz is not inside an amateur band")
    offset = p.get("offset_hz")
    offset = int(offset) if offset not in (None, "") else None
    if offset is not None and not 100 <= offset <= 3000:
        raise NetError("offset must be 100-3000 Hz")
    speed = p.get("speed")
    if isinstance(speed, str) and speed.strip():
        speed = SPEEDS.get(speed.strip().upper(), speed)
    try:
        speed = int(speed) if speed not in (None, "") else None
    except (TypeError, ValueError):
        speed = -1
    if speed is not None and speed not in SPEED_NAMES:
        raise NetError("speed must be Slow, Normal, Fast, Turbo or Ultra")
    days = p["days"] if "days" in p and p["days"] is not None else DAYS
    if isinstance(days, str):
        days = [d for d in days.split(",") if d]
    days = [d.strip().upper()[:3] for d in days]
    if p.get("on_date"):
        days = DAYS                       # one-off: the date decides (checked below)
    if not days or any(d not in DAYS for d in days):
        raise NetError("pick at least one day")
    start = (p.get("start_utc") or "").strip() or None
    if start:
        m = re.fullmatch(r"(\d{1,2}):?(\d{2})", start)
        if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
            raise NetError("start must be HH:MM in UTC")
        start = f"{int(m.group(1)):02d}:{m.group(2)}"
    on_date = (str(p.get("on_date") or "")).strip() or None
    if on_date:
        try:
            on_date = datetime.strptime(on_date, "%Y-%m-%d").date().isoformat()
        except ValueError:
            raise NetError("date must be YYYY-MM-DD")
        if not start:
            raise NetError("a one-off net needs a start time (HH:MM UTC)")

    def opt_int(key, lo, hi, label):
        v = p.get(key)
        if v in (None, ""):
            return None
        v = int(v)
        if not lo <= v <= hi:
            raise NetError(f"{label} must be {lo}-{hi} minutes")
        return v
    duration = opt_int("duration_min", 5, 24 * 60, "duration")
    auto_quiet = bool(p.get("auto_quiet"))
    if auto_quiet and not (start and duration):
        raise NetError("automatic quiet needs a start time and a length, so it knows when to turn things back on")
    return {
        "name": name, "group_name": group, "dial_hz": dial, "offset_hz": offset, "speed": speed,
        "days": ",".join(d for d in DAYS if d in days), "on_date": on_date, "start_utc": start,
        "duration_min": duration,
        "heartbeat_min": opt_int("heartbeat_min", 10, 24 * 60, "heartbeat"),
        "notes": (str(p.get("notes") or "").strip() or None),
        "enabled": 1 if p.get("enabled", True) else 0,
        "quiet": 1 if p.get("quiet") or auto_quiet else 0,
        "auto_quiet": 1 if auto_quiet else 0,
    }


# ---- schedule ---------------------------------------------------------------------

def occurrence(plan: dict, now: datetime, which: str = "last") -> Optional[datetime]:
    """The plan's most recent start at or before now ('last'), or the next one after now ('next')."""
    if not plan.get("start_utc"):
        return None
    hh, mm = (int(x) for x in plan["start_utc"].split(":"))
    if plan.get("on_date"):                                   # one-off: that date only
        t = datetime.fromisoformat(plan["on_date"]).replace(hour=hh, minute=mm, tzinfo=timezone.utc)
        return t if ((t <= now) if which == "last" else (t > now)) else None
    days = set(plan["days"].split(","))
    base = now.astimezone(timezone.utc).replace(hour=hh, minute=mm, second=0, microsecond=0)
    rng = range(0, -8, -1) if which == "last" else range(0, 8)
    for d in rng:
        t = base + timedelta(days=d)
        if DAYS[t.weekday()] in days and ((t <= now) if which == "last" else (t > now)):
            return t
    return None


def due_switch(plan: dict, now: datetime) -> Optional[datetime]:
    """Start time of an occurrence that should ask now, else None."""
    if not plan.get("enabled"):
        return None
    t = occurrence(plan, now, "last")
    if t is None:
        return None
    window = timedelta(minutes=plan["duration_min"]) if plan.get("duration_min") else DUE_GRACE
    if now - t > min(window, DUE_GRACE * 4):
        return None
    handled = plan.get("last_handled_at")
    if handled and datetime.fromisoformat(handled) >= t:
        return None
    return t


def get_session(cur: sqlite3.Cursor) -> Optional[dict]:
    cur.execute("SELECT * FROM net_session WHERE id = 1")
    row = cur.fetchone()
    if not row:
        return None
    return dict(zip([d[0] for d in cur.description], row))


def due_items(cur: sqlite3.Cursor, plans: list[dict], now: datetime) -> list[dict]:
    """What should ask the operator now: switches, the return at a net's end,
    and heartbeats while on a net."""
    out = []
    session = get_session(cur)
    if session:
        plan = next((p for p in plans if p["id"] == session["plan_id"]), None)
        if session.get("ends_at") and not session["return_handled"] and datetime.fromisoformat(session["ends_at"]) <= now \
                and session.get("prev_dial_hz"):
            out.append({"action": "return", "plan_id": session["plan_id"],
                        "label": f"{plan['name'] if plan else 'Net'} has ended"})
        if plan and plan.get("heartbeat_min"):
            last = datetime.fromisoformat(session["last_hb_at"] or session["switched_at"])
            if now - last >= timedelta(minutes=plan["heartbeat_min"]):
                out.append({"action": "heartbeat", "plan_id": plan["id"], "label": f"Heartbeat on {plan['name']}"})
    for p in plans:
        t = due_switch(p, now)
        if t and not (session and session["plan_id"] == p["id"]):      # already on this net
            out.append({"action": "switch", "plan_id": p["id"], "occurrence": t.isoformat(),
                        "label": f"{p['name']} starts {t.strftime('%H:%MZ')}"})
    return out


# ---- describing and recording a switch ---------------------------------------------

def fmt_mhz(hz: Optional[int]) -> str:
    return f"{hz / 1e6:.6f}".rstrip("0").rstrip(".") + " MHz" if hz else "?"


def changes(plan: dict, rig: dict) -> list[dict]:
    """What a switch would change: [{what, from, to}] (unchanged items left out)."""
    out = []
    if rig.get("dial_hz") != plan["dial_hz"]:
        out.append({"what": "Dial", "from": fmt_mhz(rig.get("dial_hz")) +
                    (f" ({ham_band(rig['dial_hz'])})" if rig.get("dial_hz") else ""),
                    "to": f"{fmt_mhz(plan['dial_hz'])} ({ham_band(plan['dial_hz'])})"})
    if plan.get("offset_hz") is not None and rig.get("offset_hz") != plan["offset_hz"]:
        out.append({"what": "Offset", "from": f"{rig.get('offset_hz')} Hz" if rig.get("offset_hz") else "?",
                    "to": f"{plan['offset_hz']} Hz"})
    if plan.get("speed") is not None and rig.get("speed") != plan["speed"]:
        out.append({"what": "Speed", "from": SPEED_NAMES.get(rig.get("speed"), "?"), "to": SPEED_NAMES[plan["speed"]]})
    return out


def start_session(cur: sqlite3.Cursor, plan: dict, rig: dict, now: datetime) -> None:
    prev = get_session(cur)
    # Switching from one net to another keeps the original "home" to return to
    home = (prev["prev_dial_hz"], prev["prev_offset_hz"], prev["prev_speed"]) if prev and not prev["return_handled"] \
        else (rig.get("dial_hz"), rig.get("offset_hz"), rig.get("speed"))
    ends = now + timedelta(minutes=plan["duration_min"]) if plan.get("duration_min") else None
    cur.execute("DELETE FROM net_session")
    cur.execute("""INSERT INTO net_session (id, plan_id, switched_at, ends_at, prev_dial_hz, prev_offset_hz,
                   prev_speed, last_hb_at, return_handled) VALUES (1, ?, ?, ?, ?, ?, ?, NULL, 0)""",
                (plan["id"], now.isoformat(), ends.isoformat() if ends else None, *home))


def mark_handled(cur: sqlite3.Cursor, plan_id: int, occurrence_iso: Optional[str], now: datetime) -> None:
    cur.execute("UPDATE net_plans SET last_handled_at = ? WHERE id = ?", (occurrence_iso or now.isoformat(), plan_id))


def end_session(cur: sqlite3.Cursor) -> None:
    cur.execute("DELETE FROM net_session")


def note_heartbeat(cur: sqlite3.Cursor, now: datetime) -> None:
    cur.execute("UPDATE net_session SET last_hb_at = ? WHERE id = 1", (now.isoformat(),))


def plan_rows(cur: sqlite3.Cursor) -> list[dict]:
    cur.execute("SELECT * FROM net_plans ORDER BY start_utc IS NULL, on_date IS NOT NULL, on_date, start_utc, name")
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def one_off_over(p: dict, now: datetime) -> bool:
    """A one-off net whose date and time have passed (and its asking window with them)."""
    t = occurrence(p, now, "last") if p.get("on_date") else None
    if t is None:
        return False
    window = timedelta(minutes=p["duration_min"]) if p.get("duration_min") else DUE_GRACE
    return now - t > min(window, DUE_GRACE * 4)


def plan_summary(p: dict, now: datetime) -> dict:
    nxt = occurrence(p, now, "next")
    return {**p, "band": ham_band(p["dial_hz"]), "dial_mhz": fmt_mhz(p["dial_hz"]),
            "speed_name": SPEED_NAMES.get(p["speed"]) if p.get("speed") is not None else None,
            "next_start": nxt.isoformat() if nxt and p.get("enabled") else None,
            "over": one_off_over(p, now)}


# ---- Manual frequency change (click the frequency under your callsign) ----

RECENT_SCHEMA = """CREATE TABLE IF NOT EXISTS qsy_recent (
    dial_hz INTEGER PRIMARY KEY, used_at TEXT NOT NULL)"""
RECENT_KEEP = 12


def parse_freq(text: str) -> int:
    """'7.108' (MHz), '7108' (kHz) or '7108000' (Hz) -> Hz, inside an amateur band."""
    t = re.sub(r"\s+", "", str(text or "")).lower()
    unit = None
    for suffix, u in (("mhz", "mhz"), ("khz", "khz"), ("hz", "hz")):
        if t.endswith(suffix):
            t, unit = t[: -len(suffix)], u
            break
    try:
        v = float(t.replace(",", "."))
    except ValueError:
        raise NetError(f"'{text}' is not a frequency; try 7.108 (MHz) or 7108 (kHz)")
    if unit is None:
        unit = "mhz" if v < 1000 else "khz" if v < 1_000_000 else "hz"
    hz = int(round(v * {"mhz": 1e6, "khz": 1e3, "hz": 1}[unit]))
    if not ham_band(hz):
        raise NetError(f"{fmt_mhz(hz)} is not inside an amateur band")
    return hz


def remember_freq(cur: sqlite3.Cursor, hz: int, now: datetime) -> None:
    cur.execute("INSERT OR REPLACE INTO qsy_recent (dial_hz, used_at) VALUES (?, ?)", (int(hz), now.isoformat()))
    cur.execute("""DELETE FROM qsy_recent WHERE dial_hz NOT IN
                   (SELECT dial_hz FROM qsy_recent ORDER BY used_at DESC LIMIT ?)""", (RECENT_KEEP,))


def recent_freqs(cur: sqlite3.Cursor) -> list[dict]:
    rows = cur.execute("SELECT dial_hz, used_at FROM qsy_recent ORDER BY used_at DESC").fetchall()
    return [{"dial_hz": hz, "mhz": fmt_mhz(hz), "band": ham_band(hz), "used_at": at} for hz, at in rows]


def forget_freq(cur: sqlite3.Cursor, hz: int) -> bool:
    return cur.execute("DELETE FROM qsy_recent WHERE dial_hz = ?", (int(hz),)).rowcount > 0


# ---- net lists (CSV the operator picks, read in memory, nothing stored) -----------

_DAY_WORDS = {"MON": "MON", "TUE": "TUE", "WED": "WED", "THU": "THU", "FRI": "FRI", "SAT": "SAT", "SUN": "SUN"}
_UTC_SPAN = re.compile(r"(\d{1,2}):?(\d{2})\s*(?:Z|UTC)?\s*[–\-]\s*(\d{1,2}):?(\d{2})\s*(?:Z|UTC)\b(?:\s+(MON|TUE|WED|THU|FRI|SAT|SUN)[A-Z]*)?", re.I)
_UTC_AT = re.compile(r"\b(\d{1,2}):?(\d{2})\s*(?:Z|UTC)\b(?:\s+(MON|TUE|WED|THU|FRI|SAT|SUN)[A-Z]*)?", re.I)
_JS8_OFFSET = re.compile(r"JS8(?:CALL)?[^@~0-9]{0,12}[@~≥>]?\s*(\d{3,4})\s*(?:HZ)?\b", re.I)
_GROUP = re.compile(r"(@[A-Z][A-Z0-9]{1,15})\b")
LIST_MAX_ROWS = 2000


def _col(row: dict, *names: str) -> str:
    for n in names:
        for k, v in row.items():
            if k and k.strip().lower() == n:
                return (v or "").strip()
    return ""


def parse_net_list(text: str, js8_only: bool = True) -> list[dict]:
    """Rows of a net list CSV (e.g. Flrig-EMCOMM's HF_Digital_Nets.csv: frequency_khz,
    mode, name, schedule, comment) -> plan suggestions. UTC times are used only when
    the list writes them as UTC (01:00–01:30Z FRI); local times stay in the notes."""
    out = []
    reader = csv.DictReader(io.StringIO(text))
    for n, row in enumerate(reader):
        if n >= LIST_MAX_ROWS:
            break
        name = _col(row, "name", "net", "title")
        freq = _col(row, "frequency_khz", "frequency", "freq", "khz", "mhz", "dial")
        sched = _col(row, "schedule", "time", "when")
        comment = _col(row, "comment", "notes", "note", "description")
        mode = _col(row, "mode", "modes")
        blob = " ".join((name, mode, sched, comment))
        if js8_only and "JS8" not in blob.upper():
            continue
        try:
            f = float(freq.replace(",", "."))
        except ValueError:
            continue
        dial_hz = round(f * 1e6) if f < 1000 else round(f * 1e3)       # MHz or kHz
        if not 1_800_000 <= dial_hz <= 54_000_000 or not name:
            continue
        item = {"name": name[:60], "dial_hz": dial_hz, "group_name": None, "offset_hz": None, "days": None,
                "start_utc": None, "duration_min": None, "schedule": sched, "comment": comment,
                "notes": " · ".join(x for x in (sched, comment) if x)[:200]}
        g = _GROUP.search(blob.upper())
        if g:
            item["group_name"] = g.group(1)
        o = _JS8_OFFSET.search(blob)
        if o and 300 <= int(o.group(1)) <= 3000:
            item["offset_hz"] = int(o.group(1))
        span = _UTC_SPAN.search(blob)
        at = span or _UTC_AT.search(blob)
        if at:
            h, m = int(at.group(1)), int(at.group(2))
            if h < 24 and m < 60:
                item["start_utc"] = f"{h:02d}:{m:02d}"
                if span:
                    h2, m2 = int(span.group(3)), int(span.group(4))
                    item["duration_min"] = ((h2 * 60 + m2) - (h * 60 + m)) % 1440 or None
                day = at.group(5) if span else at.group(3)
                if day:
                    item["days"] = [_DAY_WORDS[day.upper()[:3]]]
                elif re.search(r"\bDAILY\b", blob, re.I):
                    item["days"] = list(DAYS)
        out.append(item)
    return out
