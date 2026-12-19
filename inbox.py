"""JS8Call's own inbox, read-only: For me / Holding / Posted.

JS8Call keeps store-and-forward messages in inbox.db3 (one per profile):
  UNREAD / READ        received, for us or for a group we are in   -> For me
  STORE / DELIVERED    held here for another station or group:
                         left by someone else                      -> Holding
                         posted by us (INBOX.STORE_MESSAGE)        -> Posted
JS8Call sends held messages itself when the recipient asks (QUERY MSGS /
QUERY MSG n) and auto-reply is on. We open the file read-only and never
write to it; posting goes through JS8Call's API.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from parsing import canonical_call, is_me, same_station

DATA_ROOT = Path.home() / ".local" / "share"


def candidate_paths() -> list[Path]:
    override = os.environ.get("JS8T_INBOX_PATH")
    if override:
        return [Path(override)]
    return sorted(DATA_ROOT.glob("JS8Call*/inbox.db3"))


def find_inbox() -> Optional[Path]:
    """The inbox of the JS8Call profile used most recently."""
    paths = [p for p in candidate_paths() if p.exists()]
    return max(paths, key=lambda p: p.stat().st_mtime) if paths else None


def _utc(s: Optional[str]) -> Optional[str]:
    if not s:
        return None
    try:
        return datetime.strptime(s.strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).isoformat()
    except ValueError:
        return None


def read_inbox(path: Path) -> list[dict]:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
    try:
        picked: dict[int, list[str]] = {}
        try:
            for msg_id, call in con.execute("SELECT msg_id, callsign FROM inbox_group_recip_v1"):
                picked.setdefault(msg_id, []).append(call)
        except sqlite3.OperationalError:
            pass                         # older JS8Call without group pickup tracking
        out = []
        for rid, blob in con.execute("SELECT id, blob FROM inbox_v1 ORDER BY id"):
            try:
                d = json.loads(blob)
            except (TypeError, ValueError):
                continue
            p = d.get("params") or {}
            out.append({
                "id": rid,
                "type": str(d.get("type") or "").upper(),
                "from": str(p.get("FROM") or "").strip().upper(),
                "to": str(p.get("TO") or "").strip().upper(),
                "cmd": str(p.get("CMD") or "").strip(),
                "text": str(p.get("TEXT") or "").strip(),
                "utc": _utc(p.get("UTC")),
                "path": str(p.get("PATH") or "").strip().upper() or None,
                "snr": p.get("SNR"),
                "grid": str(p.get("GRID") or "").strip().upper() or None,
                "dial_hz": p.get("DIAL"),
                "picked_up_by": picked.get(rid, []),
            })
        return out
    finally:
        con.close()


def classify(msgs: list[dict], my_call: str) -> dict[str, list[dict]]:
    me = (my_call or "").upper()
    views: dict[str, list[dict]] = {"for_me": [], "holding": [], "posted": []}
    for m in msgs:
        if m["type"] in ("UNREAD", "READ"):
            m["scope"] = "me" if is_me(m["to"], me) else ("group" if m["to"].startswith("@") else "other")
            views["for_me"].append(m)
        elif m["type"] in ("STORE", "DELIVERED"):
            m["delivered"] = m["type"] == "DELIVERED" or bool(m["picked_up_by"])
            views["posted" if same_station(m["from"], me) else "holding"].append(m)
    for v in views.values():
        v.sort(key=lambda m: (m["utc"] or "", m["id"]), reverse=True)
    return views


def offers_for(cur: sqlite3.Cursor, my_call: str) -> list[dict]:
    """Messages other stations were heard holding for us and not yet delivered
    (from the overheard store-and-forward tracking in holding.py)."""
    cur.execute("""
        SELECT holder, originator, msg_id, body, status, last_at, band FROM held_messages
        WHERE recipient IN (?, ?) AND status IN ('stored', 'announced', 'requested')
        ORDER BY last_at DESC
    """, ((my_call or "").upper(), canonical_call(my_call) or (my_call or "").upper()))
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]
