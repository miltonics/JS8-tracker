"""Net logging: one button starts a log for a group, everyone heard on it is a check-in.

A log is just a group and a time span (start, and end once stopped). The
check-ins are read from the stored events at query time, so a log started
a few minutes late can be backdated, and nothing is lost if the tracker
restarts during the net. You can add a station by hand (heard on voice,
relayed, a partial decode) and strike one that does not belong.

Your own transmissions are not check-ins (you are net control).
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta
from typing import Optional

from parsing import same_station, sender_call

from digest_export import Anonymizer, _hhmm

QUERY_RE = re.compile(r"^(SNR\?|HEARTBEAT\?|GRID\?|INFO\?|STATUS\?|QUERY|CQ\b|AGN\?|HB\b|HEARTBEAT\b)")
MAX_LOG_HOURS = 24


class NetLogError(ValueError):
    pass


def init_schema(cur) -> None:
    cur.execute("""CREATE TABLE IF NOT EXISTS net_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        group_name TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT,
        title TEXT, notes TEXT)""")
    cur.execute("""CREATE TABLE IF NOT EXISTS net_log_marks (
        log_id INTEGER NOT NULL, call TEXT NOT NULL,
        action TEXT NOT NULL CHECK (action IN ('add', 'strike')),
        note TEXT, at TEXT NOT NULL,
        PRIMARY KEY (log_id, call))""")


def clean_group(g: str) -> str:
    g = (g or "").strip().upper()
    g = g if g.startswith("@") else "@" + g
    if not re.fullmatch(r"@[A-Z0-9/]{2,16}", g):
        raise NetLogError(f"'{g}' is not a group name")
    return g


def _base(call: Optional[str]) -> str:
    c = (call or "").upper()
    b = c.split("/")[0]
    return b if "/" in c and len(b) >= 3 else c


def active(cur) -> Optional[dict]:
    r = cur.execute("SELECT id FROM net_logs WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1").fetchone()
    return get(cur, r[0]) if r else None


def get(cur, log_id: int) -> Optional[dict]:
    r = cur.execute("SELECT id, group_name, started_at, ended_at, title, notes FROM net_logs WHERE id = ?",
                    (log_id,)).fetchone()
    if not r:
        return None
    return {"id": r[0], "group": r[1], "started_at": r[2], "ended_at": r[3], "title": r[4], "notes": r[5]}


def start(cur, group: str, now: datetime, back_min: int = 0, title: Optional[str] = None) -> int:
    if active(cur):
        raise NetLogError("a net log is already running: stop it first")
    if not 0 <= back_min <= 180:
        raise NetLogError("start can be backdated up to 180 minutes")
    cur.execute("INSERT INTO net_logs (group_name, started_at, title) VALUES (?, ?, ?)",
                (clean_group(group), (now - timedelta(minutes=back_min)).isoformat(), (title or "").strip() or None))
    return cur.lastrowid


def stop(cur, log_id: int, now: datetime) -> None:
    cur.execute("UPDATE net_logs SET ended_at = ? WHERE id = ? AND ended_at IS NULL", (now.isoformat(), log_id))


def update(cur, log_id: int, title: Optional[str] = None, notes: Optional[str] = None) -> None:
    if title is not None:
        cur.execute("UPDATE net_logs SET title = ? WHERE id = ?", (title.strip() or None, log_id))
    if notes is not None:
        cur.execute("UPDATE net_logs SET notes = ? WHERE id = ?", (notes.strip() or None, log_id))


def delete(cur, log_id: int) -> bool:
    cur.execute("DELETE FROM net_log_marks WHERE log_id = ?", (log_id,))
    return cur.execute("DELETE FROM net_logs WHERE id = ?", (log_id,)).rowcount > 0


def mark(cur, log_id: int, call: str, action: str, now: datetime, note: Optional[str] = None) -> None:
    """add: put a station in by hand; strike: leave a heard station out; clear: undo either."""
    c = _base(call.strip())
    if not re.fullmatch(r"[A-Z0-9]{3,10}", c) or not re.search(r"\d", c):
        raise NetLogError(f"'{call}' does not look like a callsign")
    if action == "clear":
        cur.execute("DELETE FROM net_log_marks WHERE log_id = ? AND call = ?", (log_id, c))
        return
    if action not in ("add", "strike"):
        raise NetLogError("action must be add, strike or clear")
    cur.execute("INSERT OR REPLACE INTO net_log_marks (log_id, call, action, note, at) VALUES (?, ?, ?, ?, ?)",
                (log_id, c, action, (note or "").strip() or None, now.isoformat()))


def listing(cur, limit: int = 30) -> list[dict]:
    rows = cur.execute("SELECT id FROM net_logs ORDER BY started_at DESC LIMIT ?", (limit,)).fetchall()
    return [get(cur, r[0]) for r in rows]


def _report(text: str, call: str, group: str) -> str:
    t = (text or "").upper().replace("♢", "").strip()
    for prefix in (f"{call}:", f"{_base(call)}:"):
        if t.startswith(prefix):
            t = t[len(prefix):].strip()
            break
    if t.startswith(group):
        t = t[len(group):].strip()
    return t


def checkins(cur, log: dict, my_call: str, now: datetime) -> dict:
    """Everyone heard on the log's group between its start and end, plus hand marks."""
    end = log["ended_at"] or now.isoformat()
    rows = cur.execute("""
        SELECT e.timestamp, e.source_station, e.raw_text, e.rx_snr, e.band, e.grid_in_text, s.best_grid
        FROM events e LEFT JOIN stations s ON s.callsign = e.source_station
        WHERE e.group_name = ? AND e.timestamp >= ? AND e.timestamp <= ?
        ORDER BY e.timestamp""", (log["group"], log["started_at"], end)).fetchall()
    by: dict[str, dict] = {}
    no_sender = []
    for ts, src, raw, snr, band, grid_txt, best in rows:
        if not src:
            no_sender.append({"ts": ts, "text": raw})
            continue
        heard = sender_call(raw) or src
        if same_station(heard, my_call):       # our own; our /P or /M station is a check-in
            continue
        c = _base(src)
        rep = _report(raw, heard, log["group"])
        st = by.setdefault(c, {"call": c, "as_heard": heard, "first": ts, "last": ts, "n": 0, "snr": [],
                               "grid": None, "band": band, "messages": [], "report": "", "source": "heard"})
        st["last"] = ts
        st["n"] += 1
        if snr is not None:
            st["snr"].append(snr)
        st["grid"] = grid_txt or st["grid"] or best
        st["messages"].append({"ts": ts, "text": rep})
        if rep and not QUERY_RE.match(rep):
            st["report"] = rep                # latest real report wins
    marks = {r[0]: {"action": r[1], "note": r[2], "at": r[3]} for r in cur.execute(
        "SELECT call, action, note, at FROM net_log_marks WHERE log_id = ?", (log["id"],))}
    struck = []
    for c, m in marks.items():
        if m["action"] == "strike" and c in by:
            struck.append(by.pop(c) | {"note": m["note"]})
        elif m["action"] == "add":
            st = by.get(c)
            if st:
                st["note"] = m["note"]
            else:
                by[c] = {"call": c, "as_heard": c, "first": m["at"], "last": m["at"], "n": 0, "snr": [],
                         "grid": None, "band": None, "messages": [], "report": m["note"] or "",
                         "source": "by hand", "note": m["note"]}
    out = sorted(by.values(), key=lambda s: s["first"])
    done = acked(cur, log["id"])
    for s in out:
        s["acked_at"] = done.get(s["call"])
    for s in out + struck:
        s["snr_best"] = max(s["snr"]) if s["snr"] else None
        if not s["report"] and s["messages"]:
            s["report"] = s["messages"][-1]["text"]
        del s["snr"]
    return {"log": log, "checkins": out, "struck": struck, "no_sender": no_sender, "count": len(out),
            "to_ack": sum(1 for s in out if not s["acked_at"])}


ACK_MAX_CALLS = 10


def acked(cur, log_id: int) -> dict:
    """Calls acknowledged from this log -> when. From the tracker's own TX log
    (source netack:<log>:<CALL,CALL>); a halted ack doesn't count."""
    out: dict = {}
    try:
        rows = cur.execute(
            """SELECT source, sent_at FROM tx_log WHERE source LIKE ? AND result = 'sent' AND cleared_at IS NULL
               ORDER BY sent_at""", (f"netack:{int(log_id)}:%",)).fetchall()
    except sqlite3.OperationalError:          # no TX log table (a bare test database)
        return out
    for source, sent_at in rows:
        for c in source.split(":", 2)[2].split(","):
            if c:
                out[c] = sent_at
    return out


def ack_plan(cur, data: dict) -> dict:
    """'@GROUP QSL CALL CALL …' for the check-ins not acked yet (at most ACK_MAX_CALLS, first come first)."""
    done = acked(cur, data["log"]["id"])
    todo = [c for c in data["checkins"] if c["call"] not in done]
    if not todo:
        raise NetLogError("Every check-in on this log has been acknowledged already.")
    take = todo[:ACK_MAX_CALLS]
    calls = [c["as_heard"] for c in take]
    warnings = []
    if len(todo) > len(take):
        warnings.append(f"{len(todo) - len(take)} more not acked yet: press Ack again after this one.")
    return {"text": f"{data['log']['group']} QSL {' '.join(calls)}", "calls": [c["call"] for c in take],
            "source": f"netack:{data['log']['id']}:{','.join(c['call'] for c in take)}", "warnings": warnings}


def format_log(data: dict, my_call: str = "", anonymize: bool = False) -> str:
    """Plain text, for saving or pasting into a message. Same style and aliasing as the digest export."""
    log = data["log"]
    anon = Anonymizer(anonymize)
    if anonymize:
        anon.add_known([my_call, *(s["as_heard"] for s in data["checkins"])])
    start = log["started_at"]
    end = log["ended_at"]
    lines = [f"NET LOG {log['group']}" + (f" - {log['title']}" if log.get("title") else "")]
    lines.append(f"Date: {start[:10]}  {_hhmm(start)} to {_hhmm(end) if end else 'now (still open)'}")
    if my_call:
        lines.append(f"Net control: {anon.call(my_call)}")
    lines.append(f"Check-ins: {data['count']}")
    if log.get("notes"):
        lines.append(f"Notes: {anon.text(log['notes'])}")
    lines.append("")
    w = max([len(anon.call(s["as_heard"])) for s in data["checkins"]] + [4])
    for i, s in enumerate(data["checkins"], 1):
        snr = f"{s['snr_best']:+d}" if s["snr_best"] is not None else "  -"
        grid = anon.grid(s["grid"]) or "-"
        extra = " (by hand)" if s["source"] == "by hand" else ""
        lines.append(f"{i:>3}. {_hhmm(s['first'])} {anon.call(s['as_heard']):<{w}} {grid:<6} {snr:>4}  "
                     f"{anon.text(s['report'])}{extra}")
    if not data["checkins"]:
        lines.append("  (no check-ins)")
    if data["no_sender"]:
        lines.append("")
        lines.append(f"Also heard without a readable sender ({len(data['no_sender'])}):")
        for m in data["no_sender"]:
            lines.append(f"     {_hhmm(m['ts'])} {anon.text(m['text'])}")
    return "\n".join(lines) + "\n"
