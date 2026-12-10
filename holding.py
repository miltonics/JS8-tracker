"""Overheard store-and-forward traffic: who is holding messages for whom.

JS8Call stations hold messages for others and hand them over on request.
On air, with B the holding station, C the recipient and A the originator:

    stored     A: B MSG TO:C text            (or A: @GROUP MSG TO:C text)
    announced  B: C YES MSG ID 42            (reply to QUERY MSGS)
               B: C HEARTBEAT SNR -12 MSG ID 42
    requested  C: B QUERY MSG 42 XYZ         (XYZ is a checksum)
    delivered  B: C MSG text FROM A XYZ      (then C: B ACK)
    none held  B: C NO MSG / NO MSGS
    checking   C: B QUERY MSGS / C: @GROUP QUERY MSGS

parse_sf() turns one decoded message into an SfAction; apply_sf_action()
updates the held_messages table. @APRSIS is the APRS internet gateway, not a
holding station, so MSG TO: through it is ignored.
"""

from __future__ import annotations

import re
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

GATEWAYS = {"@APRSIS"}

_CALL = r"[A-Z0-9/]{3,12}"
MSG_TO_RE = re.compile(rf"^MSG\s+TO\s*:?\s*({_CALL})\b\s*(.*)$")
YES_MSG_ID_RE = re.compile(r"\bYES\s+MSG\s+ID\s+(\d+)\b")
HB_MSG_ID_RE = re.compile(r"\bHEARTBEAT\b.*\bMSG\s+ID\s+(\d+)\s*$")
QUERY_MSG_RE = re.compile(r"^QUERY\s+MSG\s+(\d+)\b")
QUERY_MSGS_RE = re.compile(r"^(?:QUERY\s+MSGS|MSGS\?)")
NO_MSGS_RE = re.compile(r"^NO\s+MSGS?\b")
DELIVERY_RE = re.compile(rf"^MSG\s+(.+?)\s+FROM\s+({_CALL})\s+\S{{3}}$")
ACK_RE = re.compile(r"^ACK\b")

OPEN_STATES = ("stored", "announced", "requested")
ACK_WINDOW_MIN = 15


@dataclass
class SfAction:
    kind: str                       # store | announce | request | deliver | none | query | ack
    holder: Optional[str] = None    # station (or @GROUP) holding the message
    recipient: Optional[str] = None
    originator: Optional[str] = None
    msg_id: Optional[str] = None
    body: Optional[str] = None


def _payload(raw_text: str) -> tuple[Optional[str], str]:
    """Split "SRC: DEST rest" into (DEST, rest), upper case."""
    text = re.sub(r"\s+", " ", raw_text.replace("♢", "")).strip().upper()
    if ":" not in text:
        return None, text
    right = text.split(":", 1)[1].strip()
    parts = right.split(" ", 1)
    return parts[0], (parts[1] if len(parts) > 1 else "")


def parse_sf(raw_text: str, source: Optional[str], target: Optional[str],
             group: Optional[str]) -> Optional[SfAction]:
    """Recognise one store-and-forward step in a decoded message, or None."""
    if not source:
        return None
    dest_token, rest = _payload(raw_text)
    dest = group if (dest_token or "").startswith("@") else target
    if not dest:
        return None

    m = MSG_TO_RE.match(rest)
    if m:
        if dest in GATEWAYS:
            return None
        recipient = m.group(1).strip("/")
        return SfAction("store", holder=dest, recipient=recipient, originator=source,
                        body=m.group(2).strip() or None)
    if dest.startswith("@"):
        if QUERY_MSGS_RE.match(rest):
            return SfAction("query", holder=dest, recipient=source)
        return None

    m = YES_MSG_ID_RE.search(rest) or HB_MSG_ID_RE.search(rest)
    if m:
        return SfAction("announce", holder=source, recipient=dest, msg_id=m.group(1))
    m = QUERY_MSG_RE.match(rest)
    if m:
        return SfAction("request", holder=dest, recipient=source, msg_id=m.group(1))
    if QUERY_MSGS_RE.match(rest):
        return SfAction("query", holder=dest, recipient=source)
    if NO_MSGS_RE.match(rest):
        return SfAction("none", holder=source, recipient=dest)
    m = DELIVERY_RE.match(rest)
    if m:
        return SfAction("deliver", holder=source, recipient=dest, originator=m.group(2),
                        body=m.group(1).strip())
    if ACK_RE.match(rest):
        return SfAction("ack", holder=dest, recipient=source)
    return None


# ------------------------------------------------------------
# Database
# ------------------------------------------------------------

SCHEMA = """
    CREATE TABLE IF NOT EXISTS held_messages (
        id TEXT PRIMARY KEY,
        holder TEXT NOT NULL,
        recipient TEXT NOT NULL,
        originator TEXT,
        msg_id TEXT,
        body TEXT,
        status TEXT NOT NULL,
        stored_at TEXT,
        announced_at TEXT,
        requested_at TEXT,
        delivered_at TEXT,
        acked INTEGER NOT NULL DEFAULT 0,
        first_at TEXT NOT NULL,
        last_at TEXT NOT NULL,
        band TEXT
    )
"""
QUERY_SCHEMA = """
    CREATE TABLE IF NOT EXISTS sf_queries (
        requester TEXT NOT NULL,
        holder TEXT NOT NULL,
        last_at TEXT NOT NULL,
        count INTEGER NOT NULL DEFAULT 1,
        band TEXT,
        PRIMARY KEY (requester, holder)
    )
"""


def init_schema(cur: sqlite3.Cursor) -> bool:
    """Create the tables. Returns True if held_messages was just created."""
    cur.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'held_messages'")
    existed = cur.fetchone() is not None
    cur.execute(SCHEMA)
    cur.execute(QUERY_SCHEMA)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_held_pair ON held_messages(holder, recipient)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_held_last ON held_messages(last_at DESC)")
    return not existed


def _find(cur: sqlite3.Cursor, holder: str, recipient: str, states: tuple[str, ...],
          msg_id: Optional[str] = None, any_id: bool = False, newest: bool = False) -> Optional[sqlite3.Row]:
    sql = (f"SELECT * FROM held_messages WHERE holder = ? AND recipient = ? "
           f"AND status IN ({','.join('?' * len(states))})")
    params: list = [holder, recipient, *states]
    if msg_id is not None and not any_id:
        sql += " AND msg_id = ?"
        params.append(msg_id)
    elif not any_id:
        sql += " AND msg_id IS NULL"
    sql += f" ORDER BY first_at {'DESC' if newest else 'ASC'} LIMIT 1"
    return _rows(cur).execute(sql, params).fetchone()


def _rows(cur: sqlite3.Cursor) -> sqlite3.Cursor:
    """A cursor on the same connection that returns rows by column name."""
    c = cur.connection.cursor()
    c.row_factory = sqlite3.Row
    return c


def _insert(cur: sqlite3.Cursor, ts: str, band: Optional[str], **cols) -> None:
    row = {"id": str(uuid.uuid4()), "first_at": ts, "last_at": ts, "band": band, **cols}
    cur.execute(f"INSERT INTO held_messages ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                list(row.values()))


def _update(cur: sqlite3.Cursor, row_id: str, ts: str, **cols) -> None:
    cols["last_at"] = ts
    cur.execute(f"UPDATE held_messages SET {', '.join(f'{k} = ?' for k in cols)} WHERE id = ?",
                [*cols.values(), row_id])


def apply_sf_action(cur: sqlite3.Cursor, a: SfAction, ts: str, band: Optional[str]) -> None:
    """Move one held message along (stored -> announced -> requested -> delivered)."""
    if a.kind == "query":
        cur.execute("""
            INSERT INTO sf_queries (requester, holder, last_at, count, band) VALUES (?, ?, ?, 1, ?)
            ON CONFLICT(requester, holder) DO UPDATE SET
                last_at = excluded.last_at, count = count + 1, band = excluded.band
        """, (a.recipient, a.holder, ts, band))
        return

    if a.kind == "store":
        _insert(cur, ts, band, holder=a.holder, recipient=a.recipient, originator=a.originator,
                body=a.body, status="stored", stored_at=ts)
        return

    if a.kind == "announce":
        row = (_find(cur, a.holder, a.recipient, OPEN_STATES, a.msg_id)
               or _find(cur, a.holder, a.recipient, ("stored",)))
        if row is None:
            # held by a group the holder belongs to: claim the oldest one for this recipient
            row = _rows(cur).execute("""
                SELECT * FROM held_messages
                WHERE holder LIKE '@%' AND recipient = ? AND status = 'stored' AND msg_id IS NULL
                ORDER BY first_at LIMIT 1
            """, (a.recipient,)).fetchone()
        if row is None:
            _insert(cur, ts, band, holder=a.holder, recipient=a.recipient, msg_id=a.msg_id,
                    status="announced", announced_at=ts)
        else:
            _update(cur, row["id"], ts, holder=a.holder, msg_id=a.msg_id,
                    status="announced" if row["status"] == "stored" else row["status"],
                    announced_at=row["announced_at"] or ts)
        return

    if a.kind == "request":
        row = (_find(cur, a.holder, a.recipient, OPEN_STATES, a.msg_id)
               or _find(cur, a.holder, a.recipient, ("stored",)))
        if row is None:
            _insert(cur, ts, band, holder=a.holder, recipient=a.recipient, msg_id=a.msg_id,
                    status="requested", requested_at=ts)
        else:
            _update(cur, row["id"], ts, msg_id=a.msg_id, status="requested", requested_at=ts)
        return

    if a.kind == "deliver":
        row = (_find(cur, a.holder, a.recipient, ("requested",), any_id=True, newest=True)
               or _find(cur, a.holder, a.recipient, OPEN_STATES, any_id=True))
        if row is None:
            _insert(cur, ts, band, holder=a.holder, recipient=a.recipient, originator=a.originator,
                    body=a.body, status="delivered", delivered_at=ts)
        else:
            _update(cur, row["id"], ts, status="delivered", delivered_at=ts,
                    originator=row["originator"] or a.originator, body=row["body"] or a.body)
        return

    if a.kind == "ack":
        since = (datetime.fromisoformat(ts) - timedelta(minutes=ACK_WINDOW_MIN)).isoformat()
        row = _rows(cur).execute("""
            SELECT id FROM held_messages
            WHERE holder = ? AND recipient = ? AND status = 'delivered' AND acked = 0 AND delivered_at >= ?
            ORDER BY delivered_at DESC LIMIT 1
        """, (a.holder, a.recipient, since)).fetchone()
        if row:
            _update(cur, row["id"], ts, acked=1)
        return

    if a.kind == "none":
        # The holder says it has nothing for the recipient: anything we thought
        # it was holding has gone (delivered unheard, expired or deleted).
        cur.execute("""
            UPDATE held_messages SET status = 'cleared', last_at = ?
            WHERE holder = ? AND recipient = ? AND status IN ('stored', 'announced', 'requested')
        """, (ts, a.holder, a.recipient))


def record_event(cur: sqlite3.Cursor, raw_text: str, source: Optional[str], target: Optional[str],
                 group: Optional[str], ts: str, band: Optional[str]) -> Optional[SfAction]:
    action = parse_sf(raw_text, source, target, group)
    if action:
        apply_sf_action(cur, action, ts, band)
    return action


def rebuild_from_log(cur: sqlite3.Cursor, path, days: int = 14) -> int:
    """Fill held_messages from JS8Call's ALL.TXT, which keeps whole frames."""
    from alltxt import iter_messages          # local: keeps this module light for tests
    from parsing import classify_line

    cur.execute("DELETE FROM held_messages")
    cur.execute("DELETE FROM sf_queries")
    since = datetime.now(timezone.utc) - timedelta(days=days)
    n = 0
    for m in iter_messages(path, since=since):
        if "start" in m.missing:
            continue                          # sender was in the lost first frame
        ev = classify_line(m.text)
        if ev and record_event(cur, m.text, ev.source_station, ev.target_station, ev.group_name,
                               m.timestamp, m.band):
            n += 1
    return n


def rebuild(cur: sqlite3.Cursor) -> int:
    """Fill held_messages from the events table (fallback when there is no ALL.TXT)."""
    cur.execute("DELETE FROM held_messages")
    cur.execute("DELETE FROM sf_queries")
    cur.execute("""
        SELECT raw_text, source_station, target_station, group_name, timestamp, band
        FROM events WHERE source_station IS NOT NULL ORDER BY timestamp
    """)
    n = 0
    for raw, src, dst, grp, ts, band in cur.fetchall():
        if record_event(cur, raw, src, dst, grp, ts, band):
            n += 1
    return n


def prune(cur: sqlite3.Cursor, cutoff_iso: str) -> int:
    cur.execute("DELETE FROM held_messages WHERE last_at < ?", (cutoff_iso,))
    n = cur.rowcount
    cur.execute("DELETE FROM sf_queries WHERE last_at < ?", (cutoff_iso,))
    return n + cur.rowcount
