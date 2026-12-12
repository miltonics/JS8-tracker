"""Reply tracking and two-way coverage, built from JS8Call's ALL.TXT.

ALL.TXT holds every decode with its SNR and every transmission, including
ones sent from JS8Call itself, so it is the one source for both:

  rf_obs    one row per measurement, either direction
              dir 'in'  : we decoded CALL at snr          (heard here)
              dir 'out' : CALL reported hearing us at snr (heard you)
                          kind 'snr' from "CALL: ME SNR -06",
                          kind 'hb'  from "CALL: ME HEARTBEAT SNR -06"
  tx_sent   our transmissions, frames stitched back into whole messages
  rx_to_me  whole messages addressed to us (answers to queries, AGN?, reports)

Replies are linked to the transmission that caused them by time window: from
the send until the next send of the same kind to the same target, at most
REPLY_WINDOW. Read-only with respect to the radio: nothing here transmits.
"""

from __future__ import annotations

import re
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Optional

from geo import grid_to_latlon
from parsing import looks_like_callsign
from spaceweather import _km

REPLY_WINDOW = timedelta(minutes=10)
MIN_SNR = -30             # JS8 decodes down to about -28 dB; lower values are bad readings

# "vs usual": each station against its own history at this QTH, per band, so
# its power, antenna and distance cancel out and what is left is propagation
BASELINE_DAYS = 90
BASELINE_MIN_N = 10
BASELINE_MIN_DAYS = 3
FRAME_GAP_S = 40          # frames of one transmission are one slot apart (6-30 s by speed)
OVERLAP = timedelta(minutes=3)   # re-read this much on each pass: multi-frame messages straddle passes
SETTLE_S = 60             # a transmission whose last frame is newer than this may still be going

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS rf_obs (
        ts TEXT NOT NULL, call TEXT NOT NULL, dir TEXT NOT NULL, band TEXT,
        snr INTEGER NOT NULL, kind TEXT NOT NULL, PRIMARY KEY (ts, call, dir, kind))""",
    "CREATE INDEX IF NOT EXISTS idx_rf_obs_ts ON rf_obs(ts)",
    "CREATE INDEX IF NOT EXISTS idx_rf_obs_call ON rf_obs(call, ts)",
    """CREATE TABLE IF NOT EXISTS tx_sent (
        ts TEXT PRIMARY KEY, band TEXT, text TEXT NOT NULL, kind TEXT NOT NULL, target TEXT)""",
    """CREATE TABLE IF NOT EXISTS rx_to_me (
        ts TEXT NOT NULL, call TEXT NOT NULL, band TEXT, snr INTEGER, text TEXT NOT NULL,
        PRIMARY KEY (ts, call))""",
    "CREATE TABLE IF NOT EXISTS coverage_meta (key TEXT PRIMARY KEY, value TEXT)",
]

# kinds of our transmissions that expect an answer, and what counts as one
EXPECTS = {
    "snr?":   "out:snr",     # answers are SNR reports about us
    "hb":     "out:hb",      # heartbeat acknowledgements carry an SNR about us
    "query":  "rx",          # QUERY MSGS / QUERY MSG n -> YES MSG ID / NO MSGS / the message
    "agn":    "rx",          # AGN? -> the message again
    "report": "rx",          # #TAG reports -> acks or questions
    "msg":    "rx",          # other directed messages
}
KIND_LABEL = {"snr?": "SNR?", "hb": "Heartbeat", "query": "Query", "agn": "AGN?", "report": "Report",
              "msg": "Message", "snr": "SNR report", "auto": "Auto reply", "other": "Other"}


def init_schema(cur) -> None:
    for s in SCHEMA:
        cur.execute(s)
    cur.execute("DELETE FROM rf_obs WHERE snr < ?", (MIN_SNR,))     # bad readings stored before v0.9.5


def _dt(ts: str) -> datetime:
    return datetime.fromisoformat(ts)


# ---- classify ------------------------------------------------------------------------

_DEST = r"(@[A-Z0-9/]+|[A-Z0-9/]+)"


def classify_sent(text: str, my_call: str) -> tuple[str, Optional[str], str]:
    """(kind, target, body) for one of our whole transmissions."""
    t = re.sub(r"\s+", " ", text or "").strip().upper()
    me = (my_call or "").upper()
    body = t[len(me) + 1:].strip() if me and t.startswith(me + ":") else t
    if re.match(r"^@HB\b.*\bHEARTBEAT\b", body) or re.match(r"^HEARTBEAT\b", body):
        return "hb", "@HB", body
    m = re.match(rf"^{_DEST} (.*)$", body)
    if not m:
        return "other", None, body
    dest, rest = m.group(1), m.group(2)
    if not (dest.startswith("@") or looks_like_callsign(dest)):
        return "other", None, body
    if rest == "SNR?":
        return "snr?", dest, body
    if re.fullmatch(r"(HEARTBEAT )?SNR [+-]?\d+", rest):
        return "snr", dest, body
    if re.match(r"QUERY MSGS?\b", rest):
        return "query", dest, body
    if rest == "AGN?":
        return "agn", dest, body
    if re.search(r"#[A-Z]{2,}", rest):
        return "report", dest, body
    if re.fullmatch(r"(ACK|NO|YES|RR|73|HEARING\b.*|YES MSG ID \d+|NO MSGS?|GRID\b.*|INFO\b.*|STATUS\b.*|QTH\b.*)", rest):
        return "auto", dest, body
    return "msg", dest, body



def _out_report(body: str, me: str) -> Optional[tuple[str, int]]:
    m = re.match(rf"^{re.escape(me)} (HEARTBEAT )?SNR ([+-]?\d+)\b", body)
    if not m:
        return None
    return ("hb" if m.group(1) else "snr"), int(m.group(2))


# ---- read ALL.TXT ---------------------------------------------------------------------

class _TxStitcher:
    """Joins transmitted frames into whole messages. A message starts at a frame
    beginning 'MYCALL:' or after a gap longer than a slot."""

    def __init__(self, my_call: str):
        self.me = my_call.upper()
        self.cur: Optional[dict] = None

    def push(self, ts: str, raw: str, band: Optional[str]) -> Optional[dict]:
        done = None
        starts_new = raw.strip().upper().startswith(self.me + ":")
        if self.cur and (starts_new or (_dt(ts) - _dt(self.cur["last"])).total_seconds() > FRAME_GAP_S):
            done = self.cur
            self.cur = None
        if self.cur is None:
            self.cur = {"ts": ts, "last": ts, "raw": raw, "band": band}
        else:
            self.cur["raw"] += raw
            self.cur["last"] = ts
        return done


def _store_sent(cur, msg: dict, me: str) -> None:
    text = re.sub(r"\s+", " ", msg["raw"]).strip().upper()
    if not text or text == me + ":":
        return
    kind, target, _ = classify_sent(text, me)
    cur.execute("INSERT OR REPLACE INTO tx_sent (ts, band, text, kind, target) VALUES (?, ?, ?, ?, ?)",
                (msg["ts"], msg["band"], text, kind, target))


COMMIT_EVERY = 500       # messages: keep each write lock short, the live feed writes too


def ingest(cur, messages: Iterable, my_call: str, now: datetime, commit=None) -> Optional[str]:
    """Store what `messages` (alltxt.LogMessage, oldest first) say. Returns the
    timestamp the next pass should resume from (None: nothing read). `commit`
    is called every COMMIT_EVERY messages."""
    me = (my_call or "").upper()
    stitch = _TxStitcher(me)
    last_ts = None
    for n, m in enumerate(messages, 1):
        last_ts = m.timestamp
        if commit and n % COMMIT_EVERY == 0:
            commit()
        if m.transmitted:
            done = stitch.push(m.timestamp, m.raw or m.text, m.band)
            if done:
                _store_sent(cur, done, me)
            continue
        mm = re.match(r"^([A-Z0-9/]+):\s*(.*)$", (m.text or "").strip().upper())
        if not mm or not looks_like_callsign(mm.group(1)) or mm.group(1) == me:
            continue
        call, body = mm.group(1), mm.group(2).strip()
        if m.snr is not None and m.snr >= MIN_SNR:
            cur.execute("INSERT OR IGNORE INTO rf_obs (ts, call, dir, band, snr, kind) VALUES (?, ?, 'in', ?, ?, 'msg')",
                        (m.timestamp, call, m.band, int(m.snr)))
        if me and body.startswith(me + " "):
            cur.execute("INSERT OR IGNORE INTO rx_to_me (ts, call, band, snr, text) VALUES (?, ?, ?, ?, ?)",
                        (m.timestamp, call, m.band, m.snr, body))
            rep = _out_report(body, me)
            if rep and rep[1] >= MIN_SNR:
                cur.execute("INSERT OR IGNORE INTO rf_obs (ts, call, dir, band, snr, kind) VALUES (?, ?, 'out', ?, ?, ?)",
                            (m.timestamp, call, m.band, rep[1], rep[0]))
    if last_ts is None:
        return None
    resume = _dt(last_ts) - OVERLAP
    pending = stitch.cur
    if pending:
        if (now - _dt(pending["last"])).total_seconds() > SETTLE_S:
            _store_sent(cur, pending, me)
        else:
            resume = min(resume, _dt(pending["ts"]) - timedelta(seconds=1))
    return resume.isoformat()


def sync(con, path: Path, my_call: str, now: Optional[datetime] = None) -> dict:
    """One pass over ALL.TXT from where the last one stopped."""
    from alltxt import iter_messages          # local: keeps this module light for tests
    now = now or datetime.now(timezone.utc)
    cur = con.cursor()
    row = cur.execute("SELECT value FROM coverage_meta WHERE key = 'alltxt_since'").fetchone()
    since = _dt(row[0]) if row else None
    if since and since > now + timedelta(minutes=10):
        # A bookmark in the future (a mis-dated ALL.TXT line before the reader fixed
        # them) would skip everything new: drop rows dated in the future and go back
        # to the last real reading.
        soon = (now + timedelta(minutes=10)).isoformat()
        for table in ("rf_obs", "tx_sent", "rx_to_me"):
            cur.execute(f"DELETE FROM {table} WHERE ts > ?", (soon,))
        last = cur.execute("SELECT MAX(ts) FROM (SELECT MAX(ts) ts FROM rf_obs UNION ALL SELECT MAX(ts) FROM tx_sent)").fetchone()[0]
        since = (_dt(last) - OVERLAP) if last else None
    if not Path(path).exists():
        return {"ok": False, "error": f"{path} not found"}
    before = cur.execute("SELECT (SELECT COUNT(*) FROM rf_obs), (SELECT COUNT(*) FROM tx_sent)").fetchone()
    resume = ingest(cur, iter_messages(Path(path), since=since), my_call, now, commit=con.commit)
    if resume:
        resume = min(_dt(resume), now).isoformat()       # never a bookmark ahead of now
        cur.execute("INSERT OR REPLACE INTO coverage_meta (key, value) VALUES ('alltxt_since', ?)", (resume,))
    cur.execute("INSERT OR REPLACE INTO coverage_meta (key, value) VALUES ('synced_at', ?)", (now.isoformat(),))
    con.commit()
    after = cur.execute("SELECT (SELECT COUNT(*) FROM rf_obs), (SELECT COUNT(*) FROM tx_sent)").fetchone()
    return {"ok": True, "new_obs": after[0] - before[0], "new_sent": after[1] - before[1], "full": since is None}


# ---- item 13: replies ------------------------------------------------------------------

def replies(cur, my_call: str, now: datetime, limit: int = 30, include_all: bool = False,
            kinds: Optional[list[str]] = None) -> list[dict]:
    me = (my_call or "").upper()
    if include_all and not kinds:
        cur.execute("SELECT ts, band, text, kind, target FROM tx_sent ORDER BY ts DESC LIMIT ?", (limit,))
    else:
        kinds = kinds or list(EXPECTS)
        cur.execute(f"SELECT ts, band, text, kind, target FROM tx_sent WHERE kind IN ({','.join('?' * len(kinds))}) "
                    "ORDER BY ts DESC LIMIT ?", (*kinds, limit))
    out = []
    for ts, band, text, kind, target in cur.fetchall():
        item = {"ts": ts, "band": band, "text": text, "kind": kind, "kind_label": KIND_LABEL.get(kind, kind),
                "target": target, "replies": [], "status": "sent"}
        how = EXPECTS.get(kind)
        if how:
            nxt = cur.execute("SELECT MIN(ts) FROM tx_sent WHERE kind = ? AND target IS ? AND ts > ?",
                              (kind, target, ts)).fetchone()[0]
            end = _dt(ts) + REPLY_WINDOW
            if nxt and _dt(nxt) < end:
                end = _dt(nxt)
            from_one = target if target and not target.startswith("@") else None
            if how.startswith("out:"):
                q = """SELECT o.call, o.snr, o.ts, i.snr FROM rf_obs o
                       LEFT JOIN rf_obs i ON i.call = o.call AND i.ts = o.ts AND i.dir = 'in'
                       WHERE o.dir = 'out' AND o.kind = ? AND o.ts > ? AND o.ts <= ?"""
                args = [how[4:], ts, end.isoformat()]
                if from_one:
                    q += " AND o.call = ?"
                    args.append(from_one)
                rows = cur.execute(q + " ORDER BY o.ts", args).fetchall()
                item["replies"] = [{"call": c, "they_hear_you": s, "ts": t, "you_hear_them": rx}
                                   for c, s, t, rx in rows]
            else:
                q = "SELECT call, snr, ts, text FROM rx_to_me WHERE ts > ? AND ts <= ?"
                args = [ts, end.isoformat()]
                if from_one:
                    q += " AND call = ?"
                    args.append(from_one)
                rows = cur.execute(q + " ORDER BY ts", args).fetchall()
                item["replies"] = [{"call": c, "you_hear_them": s, "ts": t, "text": tx, "they_hear_you": None}
                                   for c, s, t, tx in rows]
            calls = {r["call"] for r in item["replies"]}
            item["answered_by"] = len(calls)
            item["status"] = "answered" if calls else ("waiting" if now < end else "no answer")
            item["window_end"] = end.isoformat()
        out.append(item)
    return out


# ---- item 14: coverage -----------------------------------------------------------------

def _med(xs: list[int]) -> Optional[float]:
    return round(statistics.median(xs), 1) if xs else None


def baselines(cur, calls: Iterable[str], before: str, now: datetime) -> dict:
    """{(call, band): {median, n, days}} from 'in' readings in the BASELINE_DAYS
    before `before`, only where there are enough readings on enough days."""
    calls = list(calls)
    out: dict = {}
    start = (datetime.fromisoformat(before) - timedelta(days=BASELINE_DAYS)).isoformat()
    for i in range(0, len(calls), 500):
        chunk = calls[i:i + 500]
        rows = cur.execute(f"""SELECT call, band, snr, substr(ts, 1, 10) FROM rf_obs
                               WHERE dir = 'in' AND ts >= ? AND ts < ? AND call IN ({','.join('?' * len(chunk))})""",
                           (start, before, *chunk)).fetchall()
        acc: dict = {}
        for call, band, snr, day in rows:
            a = acc.setdefault((call, band), {"snr": [], "days": set()})
            a["snr"].append(snr)
            a["days"].add(day)
        for key, a in acc.items():
            if len(a["snr"]) >= BASELINE_MIN_N and len(a["days"]) >= BASELINE_MIN_DAYS:
                out[key] = {"median": statistics.median(a["snr"]), "n": len(a["snr"]), "days": len(a["days"])}
    return out


def coverage(cur, my_call: str, my_grid: Optional[str], now: datetime, days: float = 7,
             band: Optional[str] = None, vs_usual: bool = False) -> dict:
    since = (now - timedelta(days=days)).isoformat()
    q = f"SELECT call, dir, band, snr, ts FROM rf_obs WHERE ts >= ? AND snr >= {MIN_SNR}"
    args: list = [since]
    if band:
        q += " AND band = ?"
        args.append(band)
    rows = cur.execute(q, args).fetchall()
    bands = [b for (b,) in cur.execute("SELECT DISTINCT band FROM rf_obs WHERE ts >= ? AND band IS NOT NULL ORDER BY band",
                                       (since,))]
    grids = dict(cur.execute("SELECT callsign, best_grid FROM stations WHERE best_grid IS NOT NULL AND best_grid != ''"))
    me_ll = grid_to_latlon(my_grid) if my_grid else None

    st: dict[str, dict] = {}
    hours = [{"hour": h, "in": set(), "out": set(), "in_snr": [], "out_snr": []} for h in range(24)]
    for call, d, b, snr, ts in rows:
        s = st.setdefault(call, {"call": call, "in": [], "out": [], "in_last": None, "out_last": None, "bands": set(),
                                 "in_by_band": {}})
        s[d].append(snr)
        if d == "in":
            s["in_by_band"].setdefault(b, []).append(snr)
        if s[f"{d}_last"] is None or ts > s[f"{d}_last"]:
            s[f"{d}_last"] = ts
        if b:
            s["bands"].add(b)
        h = hours[int(ts[11:13])]
        h[d].add(call)
        h[f"{d}_snr"].append(snr)

    base = baselines(cur, [c for c, s in st.items() if s["in"]], since, now) if vs_usual else {}
    stations = []
    for call, s in st.items():
        grid = grids.get(call)
        ll = grid_to_latlon(grid) if grid else None
        status = "two-way" if s["in"] and s["out"] else ("you hear them" if s["in"] else "they hear you")
        stations.append({
            "call": call, "grid": grid, "km": round(_km(me_ll, ll)) if (me_ll and ll) else None,
            "status": status, "bands": sorted(s["bands"]),
            "heard_here": {"n": len(s["in"]), "median": _med(s["in"]), "best": max(s["in"]) if s["in"] else None,
                           "last": s["in_last"]},
            "heard_you": {"n": len(s["out"]), "median": _med(s["out"]), "best": max(s["out"]) if s["out"] else None,
                          "last": s["out_last"]},
        })
        if vs_usual and s["in"]:
            # each reading against that station's usual on the same band; the median of those
            deltas, usual = [], []
            for b, snrs in s["in_by_band"].items():
                bl = base.get((call, b))
                if bl:
                    deltas += [x - bl["median"] for x in snrs]
                    usual.append({"band": b, **bl})
            stations[-1]["heard_here"]["vs_usual"] = _med(deltas)
            stations[-1]["heard_here"]["usual"] = usual
    order = {"two-way": 0, "they hear you": 1, "you hear them": 2}
    stations.sort(key=lambda x: (order[x["status"]], -(x["heard_here"]["n"] + x["heard_you"]["n"])))

    by_grid: dict[str, dict] = {}
    for s in stations:
        if not s["grid"]:
            continue
        g = by_grid.setdefault(s["grid"][:4], {"grid": s["grid"][:4], "stations": 0, "two_way": 0,
                                                "hears_you": 0, "you_hear": 0, "km": s["km"],
                                                "in": [], "out": []})
        g["stations"] += 1
        g["two_way"] += s["status"] == "two-way"
        g["hears_you"] += s["heard_you"]["n"] > 0
        g["you_hear"] += s["heard_here"]["n"] > 0
        g["in"] += st[s["call"]]["in"]
        g["out"] += st[s["call"]]["out"]
    grid_rows = []
    for g in by_grid.values():
        g["in_median"], g["out_median"] = _med(g.pop("in")), _med(g.pop("out"))
        grid_rows.append(g)
    grid_rows.sort(key=lambda g: (-g["two_way"], -g["stations"]))

    hour_rows = [{"hour": h["hour"], "heard_here": len(h["in"]), "heard_you": len(h["out"]),
                  "in_median": _med(h["in_snr"]), "out_median": _med(h["out_snr"])} for h in hours]
    totals = {k: sum(1 for s in stations if s["status"] == k) for k in order}
    return {"days": days, "band": band, "bands": bands, "stations": stations, "grids": grid_rows,
            "hours": hour_rows, "totals": totals, "my_grid": my_grid,
            "baseline": {"days": BASELINE_DAYS, "min_n": BASELINE_MIN_N, "min_days": BASELINE_MIN_DAYS} if vs_usual else None}
