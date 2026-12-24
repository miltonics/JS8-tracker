"""Health checks: is everything the tracker depends on working right now?

`evaluate(snap, now)` turns a snapshot of plain facts (gathered by the
backend) into a list of checks, each ok / warn / err / info with a one-line
detail and, when something is wrong, what to do about it. Pure: tested
with plain dicts.
"""

from __future__ import annotations

import re
import statistics
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

ORDER = {"err": 3, "warn": 2, "info": 1, "ok": 0}
_FRAME_RE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\s*([+-]?\d+)\s+(-?\d+\.\d)\s+(\d+)\s+[A-Z]\s")


def _age(ts: Optional[str], now: datetime) -> Optional[float]:
    if not ts:
        return None
    try:
        return (now - datetime.fromisoformat(ts)).total_seconds()
    except ValueError:
        return None


def _ago(sec: Optional[float]) -> str:
    if sec is None:
        return "never"
    if sec < 90:
        return f"{int(sec)} s ago"
    if sec < 5400:
        return f"{int(sec // 60)} min ago"
    if sec < 172800:
        return f"{sec / 3600:.1f} h ago"
    return f"{int(sec // 86400)} days ago"


def decode_dt(path: Path, now: datetime, minutes: int = 20, tail_bytes: int = 200_000) -> Optional[dict]:
    """Median DT of recent decodes in ALL.TXT. Other stations' DT spread around 0;
    the median drifting off 0 means this computer's clock is off."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - tail_bytes))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    cutoff = now - timedelta(minutes=minutes)
    dts = []
    for line in lines:
        m = _FRAME_RE.match(line)
        if not m:
            continue
        try:
            t = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=now.tzinfo)
        except ValueError:
            continue
        if t >= cutoff:
            dts.append(float(m.group(3)))
    if len(dts) < 5:
        return None
    return {"median": round(statistics.median(dts), 2), "n": len(dts)}


_ntp_cache = {"at": 0.0, "value": None}


def ntp_synced() -> Optional[bool]:
    """systemd's view of clock sync (cached 5 min). None if it can't be asked."""
    if time.time() - _ntp_cache["at"] < 300:
        return _ntp_cache["value"]
    val = None
    try:
        out = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                             capture_output=True, text=True, timeout=3).stdout.strip()
        val = {"yes": True, "no": False}.get(out)
    except (OSError, subprocess.SubprocessError):
        pass
    _ntp_cache.update(at=time.time(), value=val)
    return val


def _check(cid, name, state, detail, fix=None):
    return {"id": cid, "name": name, "state": state, "detail": detail, "fix": fix}


def evaluate(s: dict, now: datetime) -> dict:
    out = []

    # JS8Call API link
    link = s.get("link") or {}
    if link.get("state") == "ok":
        out.append(_check("js8call", "JS8Call connected", "ok", f"API heard {_ago(link.get('age_seconds'))}"))
    elif link.get("state") == "stale":
        out.append(_check("js8call", "JS8Call connected", "err", f"nothing from JS8Call for {_ago(link.get('age_seconds'))[:-4]}",
                          "Is JS8Call still running? Restart it if it froze."))
    else:
        out.append(_check("js8call", "JS8Call connected", "err", "never heard on the API since the tracker started",
                          "Start JS8Call; in Settings > Reporting set the UDP server to 127.0.0.1:2239 and tick Accept UDP requests."))

    # Decodes arriving
    n10, n60 = s.get("decodes_10m", 0), s.get("decodes_60m", 0)
    last = _age(s.get("last_event_at"), now)
    if n10 > 0:
        out.append(_check("decodes", "Decodes arriving", "ok", f"{n10} in the last 10 min, {n60} in the hour; last {_ago(last)}"))
    elif n60 > 0:
        out.append(_check("decodes", "Decodes arriving", "warn", f"none in 10 min ({n60} in the hour); last {_ago(last)}",
                          "Quiet band, or the radio/audio stopped: check the waterfall in JS8Call."))
    else:
        out.append(_check("decodes", "Decodes arriving", "err", f"none in the last hour; last {_ago(last)}",
                          "Check the radio, audio input level and that JS8Call is decoding; then the UDP 2237 forward."))

    # Rig frequency vs the active net plan
    rig = s.get("rig") or {}
    sess = s.get("session")
    rig_age = s.get("rig_read_age")
    if not rig.get("dial_hz"):
        out.append(_check("rig", "Rig frequency", "warn", "dial not known yet", "Click your frequency to read the rig, or check CAT control."))
    elif sess and sess.get("plan_dial_hz"):
        want = sess["plan_dial_hz"]
        if rig["dial_hz"] == want:
            out.append(_check("rig", "Rig on the net frequency", "ok",
                              f"{rig['dial_hz'] / 1e6:.3f} MHz = {sess.get('plan_name')} plan"))
        else:
            out.append(_check("rig", "Rig on the net frequency", "err",
                              f"rig {rig['dial_hz'] / 1e6:.3f} MHz but {sess.get('plan_name')} is {want / 1e6:.3f} MHz",
                              "Someone changed the dial, or the switch did not arrive: use the plan's Switch again (QSY tab)."))
    else:
        out.append(_check("rig", "Rig frequency", "ok" if rig_age is None or rig_age < 900 else "info",
                          f"{rig['dial_hz'] / 1e6:.3f} MHz ({rig.get('band') or '?'})"
                          + (f", {rig['speed_name']}" if rig.get("speed_name") else "")
                          + " · no net plan active"))

    # Clock: NTP and the decodes' DT
    ntp, dt = s.get("ntp"), s.get("dt")
    if dt and abs(dt["median"]) >= 1.5:
        out.append(_check("clock", "Clock in time", "err", f"decodes' median DT {dt['median']:+.1f} s ({dt['n']} frames)"
                          + (", NTP says synced" if ntp else ""),
                          "JS8 needs the clock within about 1 s: run 'sudo chronyc makestep' or check time sync (et-time)."))
    elif dt and abs(dt["median"]) >= 0.8:
        out.append(_check("clock", "Clock in time", "warn", f"decodes' median DT {dt['median']:+.1f} s ({dt['n']} frames)",
                          "Getting close to the limit: check time sync (et-time)."))
    elif ntp is False:
        out.append(_check("clock", "Clock in time", "warn", "NTP not synchronized" + (f"; DT {dt['median']:+.1f} s" if dt else ""),
                          "Without internet use GPS time or set it by hand (et-time); watch DT in JS8Call."))
    else:
        out.append(_check("clock", "Clock in time", "ok", ("NTP synced" if ntp else "NTP unknown")
                          + (f", decodes' median DT {dt['median']:+.1f} s" if dt else "")))

    # JS8Call log files the tracker reads
    for cid, name, key, warn_after in (("alltxt", "ALL.TXT (coverage)", "alltxt", 3600),
                                       ("directed", "DIRECTED.TXT (forms)", "directed", 6 * 3600)):
        f = s.get(key) or {}
        if not f.get("exists"):
            out.append(_check(cid, name, "warn", f"not found at {f.get('path')}", "Is JS8Call writing its logs to the usual place?"))
        else:
            age = f.get("age")
            out.append(_check(cid, name, "ok" if age is not None and age < warn_after else "info",
                              f"last written {_ago(age)}, {f.get('size', 0) / 1e6:.1f} MB"))
    cov = s.get("coverage") or {}
    if cov.get("error"):
        out.append(_check("coverage", "Coverage reader", "err", cov["error"][:160], "See the tracker log."))

    # Background work
    sw = s.get("space_weather") or {}
    if sw.get("source") in (None, "none"):
        out.append(_check("solar", "Solar data", "info", "none yet (needs internet or a relayed report)"))
    else:
        out.append(_check("solar", "Solar data", "ok" if not sw.get("stale") else "info",
                          f"SFI {sw.get('sfi')} K {sw.get('k')} from {sw.get('source')}, {_ago((sw.get('age_minutes') or 0) * 60)}"))
    q = s.get("lookup_queue", 0)
    out.append(_check("lookups", "Grid lookups", "ok" if q < 100 else "warn",
                      f"{q} waiting · {s.get('lookup_hits', 0)} found, {s.get('lookup_errors', 0)} errors"))
    tiles = s.get("tiles") or {}
    out.append(_check("tiles", "Map tiles", "ok" if tiles.get("online", True) else "info",
                      f"{tiles.get('tiles', 0)} cached ({tiles.get('bytes', 0) / 1e6:.1f} MB)"
                      + ("" if tiles.get("online", True) else ", internet down: showing cached tiles")))

    # Storage
    free = s.get("disk_free")
    db_mb = (s.get("db_bytes") or 0) / 1e6
    if free is not None and free < 2e9:
        out.append(_check("disk", "Disk space", "err" if free < 5e8 else "warn", f"{free / 1e9:.1f} GB free; database {db_mb:.0f} MB",
                          "Free some space: the database and ALL.TXT keep growing."))
    else:
        out.append(_check("disk", "Disk space", "ok", (f"{free / 1e9:.0f} GB free; " if free is not None else "") + f"database {db_mb:.0f} MB"))

    # Meshtastic board, only once it is switched on
    m = s.get("mesh") or {}
    if m.get("enabled"):
        if m.get("state") == "connected":
            out.append(_check("mesh", "Meshtastic board", "ok",
                              f"connected; last packet {_ago(_age(m.get('last_packet_at'), now))}"))
        elif m.get("state") == "connecting":
            out.append(_check("mesh", "Meshtastic board", "info", "connecting"))
        else:
            out.append(_check("mesh", "Meshtastic board", "warn", "not connected",
                              m.get("detail") or "Check it is plugged in, or switch it off in Settings."))

    # Online SDRs, only once they are switched on
    m = s.get("sdr") or {}
    if m.get("enabled"):
        feeds = m.get("feeds") or []
        bad = [f for f in feeds if f["state"] in ("waiting", "stopped") or f.get("detail")]
        if m.get("detail"):
            out.append(_check("sdr", "Online SDRs", "warn", "not running", m["detail"]))
        elif bad:
            out.append(_check("sdr", "Online SDRs", "warn", f"{len(feeds) - len(bad)} of {len(feeds)} streams listening",
                              f"{bad[0]['sdr']}: {bad[0]['detail']}"))
        elif m.get("skipped"):
            out.append(_check("sdr", "Online SDRs", "warn", f"decoding falls behind ({m['skipped']} slots skipped)",
                              "Use fewer SDRs, frequencies or speeds."))
        else:
            out.append(_check("sdr", "Online SDRs", "ok", f"{len(feeds)} streams"))

    # Modes worth knowing about
    if s.get("quiet"):
        out.append(_check("quiet", "Quiet mode", "info", f"on since {s['quiet']['since'][11:16]}Z: auto reply and HB networking off",
                          "Restore from Nets > Net log when the net is over."))
    if s.get("netlog"):
        out.append(_check("netlog", "Net log", "info", f"{s['netlog']['group']} running, {s['netlog']['count']} check-ins"))

    worst = max((c["state"] for c in out), key=lambda st: ORDER[st], default="ok")
    return {"overall": worst, "checks": out, "at": now.isoformat(), "uptime_s": s.get("uptime_s"),
            "build": s.get("build")}
