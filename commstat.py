"""CommStat StatReps, alerts and RRSR acks: receive-only decoding.

CommStat traffic rides inside ordinary JS8Call group messages:

    StatRep  CALL: @GROUP ,GRID,SCOPE,ID,STATUS,REMARKS,{&%}
             STATUS is 12 digits (1 green, 2 yellow, 3 red, 4 unknown), one per
             item in STATUS_ITEMS, or "+" for all green. The end marker says how
             it travelled: {&%} radio, {&%3} the CommStat internet backbone,
             {F%} forwarded for another station.
    Alert    CALL: @GROUP ,ID,COLOUR,TITLE,MESSAGE,{%%}
    Ack      CALL: @GROUP RRSR TARGET,ID     (TARGET's report ID was received)

Messages that lost frames (JS8Call writes "……" for them) keep whatever fields
survived and are marked partial. Read from JS8Call's DIRECTED.TXT, read only
and incrementally, like mcforms. Nothing here transmits.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import mcforms
from geo import grid_to_latlon

STATUS_ITEMS = ["Overall", "Power", "Water", "Medical", "Comms", "Travel", "Internet",
                "Fuel", "Food", "Crime", "Civil", "Weather"]
STATUS_NAMES = {"1": "green", "2": "yellow", "3": "red", "4": "unknown"}
_SEVERITY = {"green": 0, "unknown": 1, "yellow": 2, "red": 3}
SCOPES = {"1": "my location", "2": "my community", "3": "my county", "4": "my region", "5": "other location"}
ALERT_COLOURS = {"1": "yellow", "2": "orange", "3": "red", "4": "black"}
VIA = {"&%": "radio", "&%3": "internet", "F%": "forwarded"}
REPEAT_GAP = timedelta(minutes=2)
LOST = "…"

_GRID = re.compile(r"^[A-R]{2}[0-9]{2}(?:[A-X]{2})?$")
_ID = re.compile(r"^[A-Z0-9]{3}$")
_STATUS = re.compile(r"^(?:\+|[0-9]{12})$")
_PREFIX = re.compile(r"^(?P<call>[A-Z0-9/]+):\s*(?P<body>.*)$")
_MARKER = re.compile(r",?\s*\{(?P<mk>&%3?|F%|%%3?)\}(?P<after>.*)$")
_CUT = re.compile(r",\s*(?:\{?&?%3?\}|\{)?\s*(?:…+)?\s*$")
_RRSR = re.compile(r"^(?P<to>@?[A-Z0-9/]+)(?:\s+@[A-Z0-9/]+)*\s+RRSR\s+(?P<target>[A-Z0-9/]{3,12})\s*,\s*(?P<id>[A-Z0-9]{3})\b")
_TO = re.compile(r"^(?P<to>@?[A-Z0-9/]+)(?:\s+MSG\s*\*?)?\s*(?P<rest>.*)$")
_FWD = re.compile(r"\s*-?\s*FORWARDED BY:\s*(?P<call>[A-Z0-9/]+)\s*$")


def status_name(code: str) -> str:
    return STATUS_NAMES.get(code, "unknown")


def worst(status: Optional[str]) -> Optional[str]:
    """The worst colour among the 12 items, or None when the status was lost."""
    if not status:
        return None
    return max((status_name(c) for c in status), key=lambda n: _SEVERITY[n])


def items(status: Optional[str]) -> list[dict]:
    if not status:
        return []
    return [{"item": name, "code": c, "status": status_name(c)} for name, c in zip(STATUS_ITEMS, status)]


def _statrep(sender: str, to: str, rest: str, via: Optional[str], lost: bool) -> Optional[dict]:
    fields = [f.strip() for f in rest.split(",")]
    grid = scope = rid = status = None
    remarks: list[str] = []
    # The usual layout, position by position
    if len(fields) >= 4 and _STATUS.match(fields[3]):
        g, s, i = fields[0], fields[1], fields[2]
        grid = g if _GRID.match(g) else None
        scope = s if s in SCOPES else None
        rid = i if _ID.match(i) else None
        status, remarks = fields[3], fields[4:]
    else:
        # Frames lost or fields missing: take what can be recognised, in order
        idx = next((n for n, f in enumerate(fields) if _STATUS.match(f)), None)
        head = fields[:idx] if idx is not None else fields
        used = 0
        for f in head:
            if grid is None and _GRID.match(f):
                grid = f
            elif scope is None and f in SCOPES and rid is None:
                scope = f
            elif rid is None and _ID.match(f) and not f.isdigit():
                rid = f
            elif idx is None and not f.strip(LOST):
                pass                 # a lost stretch
            elif idx is None:
                break
            used += 1
        if idx is not None:
            status, remarks = fields[idx], fields[idx + 1:]
        else:
            remarks = fields[used:]
            if not via:
                return None          # no marker and no status: not recognisably a StatRep
    if status == "+":
        status = "1" * 12
    text = ", ".join(r for r in remarks if r).strip(" ,")
    fwd = _FWD.search(text)
    forwarded_by = fwd.group("call") if fwd else None
    if fwd:
        text = text[: fwd.start()].strip(" ,-")
    text = re.sub(r"[,\s]*\{&?%?3?(?=…|$)", "", text).rstrip("{ ,")
    if not text.strip(LOST + " ,{"):
        text = ""
    return {"kind": "statrep", "sender": sender, "to": to, "grid": grid, "scope": scope, "report_id": rid,
            "status": status, "remarks": text[:300], "via": via or "radio",
            "forwarded_by": forwarded_by or (sender if via == "forwarded" else None),
            "partial": lost or via is None or status is None}


def parse(text: str) -> Optional[dict]:
    """One DIRECTED.TXT message -> a StatRep, alert or ack dict, or None."""
    t = (text or "").replace("♢", " ").strip().upper()
    m = _PREFIX.match(t)
    if not m:
        return None
    sender, body = m.group("call"), m.group("body").strip()
    lost = LOST in body

    a = _RRSR.match(body)
    if a:
        return {"kind": "ack", "sender": sender, "to": a.group("to"), "target": a.group("target"),
                "report_id": a.group("id")}

    mk = _MARKER.search(body)
    marker = mk.group("mk") if mk else None
    after = mk.group("after").strip() if mk else ""
    cut = False
    if mk:
        body = body[: mk.start()]
    else:
        c = _CUT.search(body)                    # the tail (and its marker) was lost
        if c and (lost or "%" in c.group(0) or "}" in c.group(0)):
            cut, body = True, body[: c.start()] + ("," + LOST if LOST in c.group(0) else "")
    to_m = _TO.match(body)
    if not to_m:
        return None
    to, rest = to_m.group("to"), to_m.group("rest").strip()
    if to == "RRSR" or rest.startswith("RRSR"):
        return None
    head_lost = not rest.startswith(",")
    rest = rest[1:] if rest.startswith(",") else rest

    if marker and marker.startswith("%%"):
        f = [x.strip() for x in rest.split(",", 3)]
        if len(f) >= 3 and _ID.match(f[0]) and f[1] in ALERT_COLOURS:
            return {"kind": "alert", "sender": sender, "to": to, "report_id": f[0],
                    "colour": ALERT_COLOURS[f[1]], "title": f[2][:80],
                    "message": (f[3] if len(f) > 3 else "").strip(" ,")[:400], "partial": lost}
        if len(f) >= 2 and f[0] in ALERT_COLOURS:        # older alerts carry no ID
            g = [x.strip() for x in rest.split(",", 2)]
            return {"kind": "alert", "sender": sender, "to": to, "report_id": None,
                    "colour": ALERT_COLOURS[g[0]], "title": g[1][:80],
                    "message": (g[2] if len(g) > 2 else "").strip(" ,")[:400], "partial": lost}
        return None

    via = VIA.get(marker) if marker else None
    if not via and not (cut or lost):
        return None
    rep = _statrep(sender, to, rest, via, lost or cut or head_lost)
    if rep and not via and rep["status"] is None:
        return None
    if rep and after:
        rep["remarks"] = (rep["remarks"] + " / " + after).strip(" /")[:300]
    return rep


# ---- storage --------------------------------------------------------------------

def init_schema(cur) -> None:
    cur.execute("""CREATE TABLE IF NOT EXISTS commstat (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL, first_heard TEXT NOT NULL, last_heard TEXT NOT NULL, heard INTEGER NOT NULL DEFAULT 1,
        sender TEXT NOT NULL, to_call TEXT, grid TEXT, scope TEXT, report_id TEXT, status TEXT,
        remarks TEXT, via TEXT, forwarded_by TEXT, colour TEXT, title TEXT, partial INTEGER NOT NULL DEFAULT 0,
        band TEXT, snr INTEGER, raw TEXT, dedupe TEXT NOT NULL UNIQUE)""")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_commstat_last ON commstat(last_heard)")
    cur.execute("""CREATE TABLE IF NOT EXISTS commstat_acks (
        acker TEXT NOT NULL, target TEXT NOT NULL, report_id TEXT NOT NULL, to_call TEXT,
        heard_at TEXT NOT NULL, band TEXT, snr INTEGER,
        PRIMARY KEY (acker, target, report_id))""")
    cur.execute("CREATE TABLE IF NOT EXISTS commstat_meta (k TEXT PRIMARY KEY, v TEXT)")


def _dedupe(r: dict) -> str:
    if r["kind"] == "alert":
        return json.dumps(["alert", r["sender"], r["report_id"], r["title"], r["message"]])
    return json.dumps(["statrep", r["sender"], r["report_id"], r["status"], r["remarks"], r["grid"]])


def store(cur, r: dict, heard: datetime, band: Optional[str] = None, snr: Optional[int] = None,
          raw: str = "") -> bool:
    """Add a report, alert or ack. Returns True when it is new."""
    ts = heard.isoformat()
    if r["kind"] == "ack":
        n = cur.execute("""INSERT OR IGNORE INTO commstat_acks (acker, target, report_id, to_call, heard_at, band, snr)
                           VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (r["sender"], r["target"], r["report_id"], r["to"], ts, band, snr)).rowcount
        return bool(n)
    key = _dedupe(r)
    row = cur.execute("SELECT id, last_heard FROM commstat WHERE dedupe = ?", (key,)).fetchone()
    if row:
        if heard - datetime.fromisoformat(row[1]) > REPEAT_GAP:
            cur.execute("UPDATE commstat SET heard = heard + 1, last_heard = ? WHERE id = ?", (ts, row[0]))
        elif ts > row[1]:
            cur.execute("UPDATE commstat SET last_heard = ? WHERE id = ?", (ts, row[0]))
        return False
    cur.execute("""INSERT INTO commstat (kind, first_heard, last_heard, sender, to_call, grid, scope, report_id, status,
                   remarks, via, forwarded_by, colour, title, partial, band, snr, raw, dedupe)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (r["kind"], ts, ts, r["sender"], r["to"], r.get("grid"), r.get("scope"), r.get("report_id"),
                 r.get("status"), r.get("remarks") if r["kind"] == "statrep" else r.get("message"),
                 r.get("via"), r.get("forwarded_by"), r.get("colour"), r.get("title"), int(bool(r.get("partial"))),
                 band, snr, raw[:500], key))
    return True


_NEEDLES = (b"{&%", b"{F%", b"{%%", b" RRSR ", b"%}", "…".encode())


def sync(con, path: Path = None) -> int:
    """Read new lines of DIRECTED.TXT (from where the last read stopped). Returns how many new items."""
    path = Path(path or mcforms.DIRECTED_PATH)
    try:
        st = path.stat()
    except OSError:
        return 0
    cur = con.cursor()
    row = cur.execute("SELECT v FROM commstat_meta WHERE k = 'directed'").fetchone()
    pos = json.loads(row[0]) if row else {"ino": None, "offset": 0}
    offset = pos["offset"] if pos["ino"] == st.st_ino and pos["offset"] <= st.st_size else 0
    new = 0
    with open(path, "rb") as f:
        f.seek(offset)
        for line in f:
            if not line.endswith(b"\n"):
                break                        # still being written: next time
            offset += len(line)
            if not any(n in line for n in _NEEDLES):
                continue
            parts = line.decode("utf-8", "replace").rstrip("\n").split("\t")
            if len(parts) < 5:
                continue
            r = parse(parts[4])
            if not r:
                continue
            try:
                heard = datetime.strptime(parts[0], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                band = mcforms._band(float(parts[1]))
                snr = int(parts[3])
            except ValueError:
                continue
            new += store(cur, r, heard, band, snr, parts[4].replace("♢", "").strip())
    cur.execute("INSERT OR REPLACE INTO commstat_meta (k, v) VALUES ('directed', ?)",
                (json.dumps({"ino": st.st_ino, "offset": offset}),))
    con.commit()
    return new


def _base(call: Optional[str]) -> str:
    c = (call or "").upper()
    parts = [p for p in c.split("/") if p]
    return max(parts, key=len) if parts else c


def _row(cols, r) -> dict:
    d = dict(zip(cols, r))
    d.pop("dedupe", None)
    d["partial"] = bool(d["partial"])
    if d["kind"] == "statrep":
        d["worst"] = worst(d["status"])
        d["overall"] = status_name(d["status"][0]) if d["status"] else None
        d["items"] = items(d["status"])
        d["scope_name"] = SCOPES.get(d["scope"] or "")
    return d


def listing(cur, days: float = 30, group: Optional[str] = None, limit: int = 500,
            now: Optional[datetime] = None) -> dict:
    """StatReps and alerts heard in the window, newest first, with who acknowledged each report."""
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=days)).isoformat()
    q, args = "SELECT * FROM commstat WHERE last_heard >= ?", [since]
    if group:
        q += " AND to_call = ?"
        args.append(group.upper())
    cols = [d[0] for d in cur.execute(q + " LIMIT 0", args).description]
    rows = [_row(cols, r) for r in cur.execute(q + " ORDER BY last_heard DESC LIMIT ?", args + [limit]).fetchall()]
    acks: dict = {}
    for acker, target, rid, heard_at in cur.execute(
            "SELECT acker, target, report_id, heard_at FROM commstat_acks WHERE heard_at >= ?",
            ((now - timedelta(days=days + 2)).isoformat(),)):
        acks.setdefault((_base(target), rid), []).append({"call": acker, "at": heard_at})
    reports, alerts = [], []
    for d in rows:
        if d["kind"] == "alert":
            alerts.append(d)
            continue
        d["acks"] = sorted(acks.get((_base(d["sender"]), d["report_id"]), []), key=lambda a: a["at"]) \
            if d["report_id"] else []
        reports.append(d)
    latest: dict = {}
    for d in reports:                           # newest first: the first one per station is its latest
        if d["worst"] and _base(d["sender"]) not in latest:
            latest[_base(d["sender"])] = d["worst"]
    tally = {k: 0 for k in _SEVERITY}
    for v in latest.values():
        tally[v] += 1
    groups = cur.execute("""SELECT to_call, COUNT(*) FROM commstat WHERE last_heard >= ? AND kind = 'statrep'
                            GROUP BY to_call ORDER BY COUNT(*) DESC""", (since,)).fetchall()
    return {"reports": reports, "alerts": alerts, "latest": tally,
            "groups": [{"group": g, "n": n} for g, n in groups]}


_MAP_STATUS = {"red": "RED", "yellow": "YELLOW", "unknown": "UNKNOWN", "green": "GREEN"}


def map_items(cur, start: datetime, end: datetime, band: Optional[str] = None, limit: int = 500) -> list[dict]:
    """StatReps with a grid, shaped like tactical reports for the map's ⚑ layer."""
    q = ("SELECT * FROM commstat WHERE kind = 'statrep' AND grid IS NOT NULL "
         "AND last_heard >= ? AND first_heard <= ?")
    args: list = [start.isoformat(), end.isoformat()]
    if band:
        q += " AND (band = ? OR band IS NULL)"
        args.append(band)
    cols = [d[0] for d in cur.execute(q + " LIMIT 0", args).description]
    out = []
    for r in cur.execute(q + " ORDER BY last_heard DESC LIMIT ?", args + [limit]).fetchall():
        d = _row(cols, r)
        ll = grid_to_latlon(d["grid"])
        if not ll:
            continue
        fields = {}
        if d["worst"]:
            fields["STATUS"] = _MAP_STATUS[d["worst"]]
            bad = [f"{i['item']} {i['status']}" for i in d["items"] if i["status"] in ("yellow", "red")]
            unknown = sum(1 for i in d["items"] if i["status"] == "unknown")
            if bad or unknown:
                fields["NOT GREEN"] = ", ".join(bad + ([f"{unknown} unknown"] if unknown else []))
        if d["scope_name"]:
            fields["SCOPE"] = d["scope_name"]
        if d["report_id"]:
            fields["ID"] = d["report_id"]
        if d["remarks"]:
            fields["REMARKS"] = d["remarks"]
        if d["via"] != "radio":
            fields["VIA"] = d["via"]
        out.append({"report_type": "STATREP", "from_call": d["sender"], "timestamp": d["last_heard"],
                    "lat": ll[0], "lon": ll[1], "loc_text": d["grid"], "loc_source": "report",
                    "grid": d["grid"], "group_name": d["to_call"], "to_call": d["to_call"], "band": d["band"],
                    "priority": None, "fields": fields, "raw_text": d["raw"], "partial": d["partial"]})
    return out
