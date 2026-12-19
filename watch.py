"""Watchlist and alerts: callsigns, groups and keywords you want to notice.

Every new decode is checked as it is stored. A match is a hit; hits stay
"new" until you mark them seen. Sound is per item and off unless you turn
it on. Only live traffic alerts: your own transmissions and events older
than LIVE_WINDOW (backfills, replays) are not checked.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Optional

from parsing import same_station, sender_call

KINDS = ("call", "group", "keyword")
LIVE_WINDOW = timedelta(minutes=15)
KEEP_HITS = timedelta(days=30)


class WatchError(ValueError):
    pass


def init_schema(cur) -> None:
    cur.execute("""CREATE TABLE IF NOT EXISTS watch_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL, value TEXT NOT NULL, note TEXT,
        sound INTEGER NOT NULL DEFAULT 0, enabled INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL, UNIQUE (kind, value))""")
    cur.execute("""CREATE TABLE IF NOT EXISTS watch_hits (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        item_id INTEGER NOT NULL, event_id TEXT NOT NULL, ts TEXT NOT NULL,
        call TEXT, text TEXT, band TEXT, seen INTEGER NOT NULL DEFAULT 0,
        UNIQUE (item_id, event_id))""")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_watch_hits_ts ON watch_hits(ts)")


def clean_value(kind: str, value: str) -> str:
    v = re.sub(r"\s+", " ", str(value or "")).strip().upper()
    if kind not in KINDS:
        raise WatchError(f"kind must be one of {', '.join(KINDS)}")
    if kind == "call":
        v = v.split("/")[0] if "/" in v and len(v.split("/")[0]) >= 3 else v
        if not re.fullmatch(r"[A-Z0-9]{3,10}", v) or not re.search(r"\d", v):
            raise WatchError(f"'{value}' does not look like a callsign")
    elif kind == "group":
        v = v if v.startswith("@") else "@" + v
        if not re.fullmatch(r"@[A-Z0-9/]{2,16}", v):
            raise WatchError(f"'{value}' is not a group name")
    else:
        if len(v) < 2:
            raise WatchError("a keyword needs at least 2 characters")
        if len(v) > 40:
            raise WatchError("keep a keyword under 40 characters")
    return v


def add(cur, kind: str, value: str, now: datetime, note: Optional[str] = None, sound: bool = False) -> int:
    v = clean_value(kind, value)
    try:
        cur.execute("INSERT INTO watch_items (kind, value, note, sound, created_at) VALUES (?, ?, ?, ?, ?)",
                    (kind, v, (note or "").strip() or None, int(bool(sound)), now.isoformat()))
    except Exception as exc:
        if "UNIQUE" in str(exc):
            raise WatchError(f"{v} is already on the watchlist")
        raise
    return cur.lastrowid


def update(cur, item_id: int, sound: Optional[bool] = None, enabled: Optional[bool] = None,
           note: Optional[str] = None) -> None:
    if sound is not None:
        cur.execute("UPDATE watch_items SET sound = ? WHERE id = ?", (int(sound), item_id))
    if enabled is not None:
        cur.execute("UPDATE watch_items SET enabled = ? WHERE id = ?", (int(enabled), item_id))
    if note is not None:
        cur.execute("UPDATE watch_items SET note = ? WHERE id = ?", (note.strip() or None, item_id))


def remove(cur, item_id: int) -> bool:
    cur.execute("DELETE FROM watch_hits WHERE item_id = ?", (item_id,))
    return cur.execute("DELETE FROM watch_items WHERE id = ?", (item_id,)).rowcount > 0


def items(cur) -> list[dict]:
    rows = cur.execute("""SELECT i.id, i.kind, i.value, i.note, i.sound, i.enabled, i.created_at,
                                 COUNT(h.id), SUM(CASE WHEN h.seen = 0 THEN 1 ELSE 0 END), MAX(h.ts)
                          FROM watch_items i LEFT JOIN watch_hits h ON h.item_id = i.id
                          GROUP BY i.id ORDER BY i.kind, i.value""").fetchall()
    return [{"id": r[0], "kind": r[1], "value": r[2], "note": r[3], "sound": bool(r[4]), "enabled": bool(r[5]),
             "created_at": r[6], "hits": r[7], "new": r[8] or 0, "last_hit": r[9]} for r in rows]


def _base(call: Optional[str]) -> Optional[str]:
    if not call:
        return None
    c = call.upper()
    return c.split("/")[0] if "/" in c and len(c.split("/")[0]) >= 3 else c


def matches(item: dict, ev: dict) -> bool:
    kind, v = item["kind"], item["value"]
    if kind == "call":
        return v in (_base(ev.get("source_station")), _base(ev.get("target_station"))) or \
            bool(re.search(rf"(?<![A-Z0-9]){re.escape(v)}(?:/[A-Z0-9]+)?(?![A-Z0-9])", (ev.get("raw_text") or "").upper()))
    if kind == "group":
        return (ev.get("group_name") or "").upper() == v or \
            bool(re.search(rf"(?<![A-Z0-9@]){re.escape(v)}(?![A-Z0-9])", (ev.get("raw_text") or "").upper()))
    # keyword or phrase, whole words, any case
    return bool(re.search(rf"(?<![A-Z0-9]){re.escape(v)}(?![A-Z0-9])", (ev.get("raw_text") or "").upper()))


def check(cur, ev: dict, my_call: str, now: datetime) -> list[dict]:
    """Record hits for one stored event; returns the items it matched."""
    # our own transmissions only: our /P or /M station is someone else here
    if same_station(sender_call(ev.get("raw_text")) or ev.get("source_station"), my_call):
        return []
    try:
        ts = datetime.fromisoformat(ev["timestamp"])
    except (KeyError, TypeError, ValueError):
        return []
    if now - ts > LIVE_WINDOW:
        return []
    hit = []
    for it in items(cur):
        if it["enabled"] and matches(it, ev):
            cur.execute("""INSERT OR IGNORE INTO watch_hits (item_id, event_id, ts, call, text, band)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (it["id"], ev["id"], ev["timestamp"], ev.get("source_station"), ev.get("raw_text"), ev.get("band")))
            hit.append(it)
    return hit


def hits(cur, limit: int = 100, only_new: bool = False) -> list[dict]:
    q = """SELECT h.id, h.item_id, i.kind, i.value, h.event_id, h.ts, h.call, h.text, h.band, h.seen, i.sound
           FROM watch_hits h JOIN watch_items i ON i.id = h.item_id"""
    if only_new:
        q += " WHERE h.seen = 0"
    rows = cur.execute(q + " ORDER BY h.ts DESC LIMIT ?", (limit,)).fetchall()
    return [{"id": r[0], "item_id": r[1], "kind": r[2], "value": r[3], "event_id": r[4], "ts": r[5], "call": r[6],
             "text": r[7], "band": r[8], "seen": bool(r[9]), "sound": bool(r[10])} for r in rows]


def mark_seen(cur, ids: Optional[list[int]] = None) -> int:
    if ids:
        return cur.execute(f"UPDATE watch_hits SET seen = 1 WHERE id IN ({','.join('?' * len(ids))})",
                           [int(i) for i in ids]).rowcount
    return cur.execute("UPDATE watch_hits SET seen = 1 WHERE seen = 0").rowcount


def prune(cur, now: datetime) -> None:
    cur.execute("DELETE FROM watch_hits WHERE ts < ?", ((now - KEEP_HITS).isoformat(),))
