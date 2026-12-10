"""Heartbeats: the heart next to your callsign.

A heartbeat is JS8Call's standard '@HB HEARTBEAT <grid>'. Stations with
heartbeat acknowledgements on answer 'ME HEARTBEAT SNR -12', which the
coverage reader already records, so each heartbeat's acks come from there.

Repeat never sends by itself: when one is due the page opens the confirm
dialog (Skip moves to the next slot). Heartbeats sent from JS8Call's own
timer are read from ALL.TXT and reset the repeat timer too.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

import coverage

REPEAT_CHOICES = (0, 10, 15, 30, 60)


class HbError(ValueError):
    pass


def init_schema(cur) -> None:
    cur.execute("""CREATE TABLE IF NOT EXISTS hb_settings (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        repeat_min INTEGER NOT NULL DEFAULT 0,
        grid_chars INTEGER NOT NULL DEFAULT 4,
        last_sent_at TEXT,
        skip_until TEXT)""")
    cur.execute("INSERT OR IGNORE INTO hb_settings (id) VALUES (1)")


def settings(cur) -> dict:
    r = cur.execute("SELECT repeat_min, grid_chars, last_sent_at, skip_until FROM hb_settings WHERE id = 1").fetchone()
    return {"repeat_min": r[0], "grid_chars": r[1], "last_sent_at": r[2], "skip_until": r[3]}


def save_settings(cur, repeat_min: Optional[int] = None, grid_chars: Optional[int] = None) -> dict:
    if repeat_min is not None:
        if repeat_min not in REPEAT_CHOICES:
            raise HbError(f"repeat must be one of {', '.join(map(str, REPEAT_CHOICES))} minutes")
        cur.execute("UPDATE hb_settings SET repeat_min = ?, skip_until = NULL WHERE id = 1", (repeat_min,))
    if grid_chars is not None:
        if grid_chars not in (4, 6):
            raise HbError("grid must be 4 or 6 characters")
        cur.execute("UPDATE hb_settings SET grid_chars = ? WHERE id = 1", (grid_chars,))
    return settings(cur)


def text_for(grid: Optional[str], grid_chars: int) -> str:
    g = (grid or "").strip()
    if len(g) < 4:
        raise HbError("your grid is not known yet (set it in Settings)")
    g = g[:grid_chars] if len(g) >= grid_chars else g[:4]
    return f"@HB HEARTBEAT {g[:4].upper()}{g[4:6].lower()}"


def last_sent(cur, st: dict) -> Optional[str]:
    """Newest heartbeat from either source: ALL.TXT (any sender) or this page."""
    r = cur.execute("SELECT MAX(ts) FROM tx_sent WHERE kind = 'hb'").fetchone()[0]
    cands = [t for t in (r, st.get("last_sent_at")) if t]
    return max(cands, key=lambda t: datetime.fromisoformat(t)) if cands else None


def next_at(cur, now: datetime, st: Optional[dict] = None) -> Optional[str]:
    """When the next repeat heartbeat is due (None: repeat off)."""
    st = st or settings(cur)
    if not st["repeat_min"]:
        return None
    last = last_sent(cur, st)
    nxt = datetime.fromisoformat(last) + timedelta(minutes=st["repeat_min"]) if last else now
    if st["skip_until"] and datetime.fromisoformat(st["skip_until"]) > nxt:
        nxt = datetime.fromisoformat(st["skip_until"])
    return nxt.isoformat()


def due(cur, now: datetime, st: Optional[dict] = None) -> Optional[str]:
    """next_at, if that is now or past; else None."""
    n = next_at(cur, now, st)
    return n if n and now >= datetime.fromisoformat(n) else None


def note_sent(cur, now: datetime) -> None:
    cur.execute("UPDATE hb_settings SET last_sent_at = ?, skip_until = NULL WHERE id = 1", (now.isoformat(),))


def skip(cur, now: datetime) -> None:
    st = settings(cur)
    cur.execute("UPDATE hb_settings SET skip_until = ? WHERE id = 1",
                ((now + timedelta(minutes=st["repeat_min"] or 10)).isoformat(),))


def overview(cur, my_call: str, my_grid: Optional[str], now: datetime) -> dict:
    st = settings(cur)
    recent = coverage.replies(cur, my_call, now, limit=6, kinds=["hb"])
    last = last_sent(cur, st)
    try:
        text = text_for(my_grid, st["grid_chars"])
    except HbError as exc:
        text, err = None, str(exc)
    else:
        err = None
    return {"settings": st, "repeat_choices": list(REPEAT_CHOICES), "text": text, "error": err,
            "last_sent_at": last, "recent": recent,
            "last_acks": recent[0]["answered_by"] if recent and recent[0]["ts"] == last else 0,
            "due": due(cur, now, st), "next_at": next_at(cur, now, st)}
