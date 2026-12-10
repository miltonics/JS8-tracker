#!/usr/bin/env python3
"""Remove junk "stations" left by earlier mis-parses.

A station whose name is not a callsign (40M, 0100Z, EM26HEARTBEAT, JS8) is
removed: its station, grid and connection rows are deleted, and it is cleared
from events, tactical messages, tactical reports and net control.

A callsign with relay or punctuation marks attached (K9DGY>, WR4ITH?) is
merged into the plain callsign instead, so its history is kept.

Dry run by default. With --apply it first copies the database next to itself
(js8_tracker_phase2.db.bak-YYYYmmdd-HHMMSS). Stop js8-tracker before applying.

    venv/bin/python tools/clean_stations.py            # show what would change
    venv/bin/python tools/clean_stations.py --apply    # do it
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from parsing import canonical_call  # noqa: E402

DEFAULT_DB = ROOT / "js8_tracker_phase2.db"

# (table, column) pairs that hold a station callsign and may be NULL
NULLABLE_REFS = [
    ("events", "source_station"),
    ("events", "target_station"),
    ("tactical_messages", "from_call"),
    ("tactical_messages", "to_call"),
    ("tactical_messages", "relay_call"),
    ("tactical_reports", "from_call"),
    ("tactical_reports", "to_call"),
    ("net_configs", "net_control"),
]


def plan(con: sqlite3.Connection) -> tuple[dict[str, str], list[str]]:
    """Return ({junk name: callsign to merge into}, [junk names to remove])."""
    merges: dict[str, str] = {}
    removes: list[str] = []
    for (call,) in con.execute("SELECT callsign FROM stations"):
        canon = canonical_call(call)
        if canon == call:
            continue
        if canon:
            merges[call] = canon
        else:
            removes.append(call)
    return merges, removes


def _merge_station_row(cur: sqlite3.Cursor, old: str, new: str) -> None:
    cur.execute("SELECT 1 FROM stations WHERE callsign = ?", (new,))
    if cur.fetchone() is None:
        cur.execute("UPDATE stations SET callsign = ? WHERE callsign = ?", (new, old))
        return
    cur.execute("""
        UPDATE stations SET
            event_count = event_count + COALESCE((SELECT event_count FROM stations WHERE callsign = :old), 0),
            last_heard_at = MAX(COALESCE(last_heard_at, ''),
                                COALESCE((SELECT last_heard_at FROM stations WHERE callsign = :old), '')),
            snr_min = MIN(COALESCE(snr_min, 99), COALESCE((SELECT snr_min FROM stations WHERE callsign = :old), 99)),
            snr_max = MAX(COALESCE(snr_max, -99), COALESCE((SELECT snr_max FROM stations WHERE callsign = :old), -99))
        WHERE callsign = :new
    """, {"old": old, "new": new})
    cur.execute("UPDATE stations SET snr_min = NULL WHERE callsign = ? AND snr_min = 99", (new,))
    cur.execute("UPDATE stations SET snr_max = NULL WHERE callsign = ? AND snr_max = -99", (new,))
    cur.execute("DELETE FROM stations WHERE callsign = ?", (old,))


def apply(con: sqlite3.Connection, merges: dict[str, str], removes: list[str]) -> dict[str, int]:
    cur = con.cursor()
    counts = {"merged": 0, "removed": 0, "refs_renamed": 0, "refs_cleared": 0,
              "connections_deleted": 0, "grids_deleted": 0}

    for old, new in merges.items():
        for table, col in NULLABLE_REFS:
            cur.execute(f"UPDATE {table} SET {col} = ? WHERE {col} = ?", (new, old))
            counts["refs_renamed"] += cur.rowcount
        # Unique keys: move what fits, drop the duplicates that remain.
        cur.execute("UPDATE OR IGNORE station_grids SET callsign = ? WHERE callsign = ?", (new, old))
        cur.execute("DELETE FROM station_grids WHERE callsign = ?", (old,))
        for col in ("source", "target"):
            cur.execute(f"UPDATE OR IGNORE connections SET {col} = ? WHERE {col} = ?", (new, old))
            cur.execute(f"DELETE FROM connections WHERE {col} = ?", (old,))
            counts["connections_deleted"] += cur.rowcount
        cur.execute("DELETE FROM connections WHERE source = target")
        _merge_station_row(cur, old, new)
        counts["merged"] += 1

    for junk in removes:
        for table, col in NULLABLE_REFS:
            cur.execute(f"UPDATE {table} SET {col} = NULL WHERE {col} = ?", (junk,))
            counts["refs_cleared"] += cur.rowcount
        cur.execute("DELETE FROM station_grids WHERE callsign = ?", (junk,))
        counts["grids_deleted"] += cur.rowcount
        cur.execute("DELETE FROM connections WHERE source = ? OR (target = ? AND target_type = 'station')",
                    (junk, junk))
        counts["connections_deleted"] += cur.rowcount
        cur.execute("DELETE FROM stations WHERE callsign = ?", (junk,))
        counts["removed"] += cur.rowcount

    con.commit()
    return counts


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--apply", action="store_true", help="make the changes (default: dry run)")
    args = ap.parse_args()

    if not args.db.exists():
        print(f"no database at {args.db}")
        return 1

    con = sqlite3.connect(args.db)
    try:
        total = con.execute("SELECT COUNT(*) FROM stations").fetchone()[0]
        merges, removes = plan(con)
        print(f"{total} stations: {len(merges)} to merge, {len(removes)} to remove, "
              f"{total - len(merges) - len(removes)} kept")
        for old, new in sorted(merges.items()):
            print(f"  merge  {old!r} -> {new}")
        busiest = con.execute(
            f"SELECT callsign, event_count FROM stations WHERE callsign IN ({','.join('?' * len(removes))}) "
            f"ORDER BY event_count DESC LIMIT 25", removes).fetchall() if removes else []
        if busiest:
            print("  remove (busiest 25): " + ", ".join(f"{c} ({n})" for c, n in busiest))

        if not args.apply:
            print("dry run; nothing changed. Run with --apply to clean up.")
            return 0
        if not merges and not removes:
            print("nothing to do")
            return 0

        backup = args.db.with_name(f"{args.db.name}.bak-{datetime.now():%Y%m%d-%H%M%S}")
        with sqlite3.connect(backup) as dst:      # SQLite's backup copies the WAL too; a file copy may not
            con.backup(dst)
        con.close()
        print(f"backup: {backup}")
        con = sqlite3.connect(args.db)
        counts = apply(con, merges, removes)
        print("done: " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in counts.items()))
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
