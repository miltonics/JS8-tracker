"""Did the radio move? Reads the dial back after every frequency change.

RIG.SET_FREQ has no answer of its own, so "sent" says nothing about the radio.
start() asks JS8Call for the dial (RIG.GET_FREQ, read only) until it is where we
asked or QUICK_WAIT is up, then a background thread keeps reading for
WATCH_SECONDS. The second part matters: right after a change JS8Call repeats the
frequency it was told, and only its later polls of the radio (Settings > Radio >
Poll Interval) show the real dial. A slow radio that gets there late clears the
warning again.

Nothing here changes the radio or retries a change; it only reports.
"""
from __future__ import annotations

import threading
import time
from typing import Optional

import db
import nets
import tx

SLACK_HZ = 100           # radios that round the dial
SPLIT_HZ = 3000          # while transmitting split, JS8Call reports the shifted TX dial
QUICK_WAIT = 4.0         # a band change can take a few seconds
WATCH_SECONDS = 20.0
WATCH_EVERY = 2.0

_lock = threading.Lock()
_check: Optional[dict] = None        # the latest frequency change; an older one is dropped


def read_dial(wait: float = 1.0) -> dict:
    """One fresh read: {"hz": dial or None, "ptt": transmitting}. None: no answer, or no dial known."""
    import core                                   # late: core is heavy and imports a lot
    asked = time.time()
    try:
        core.send_js8call("RIG.GET_PTT", "")      # JS8Call 3.0.3+; answered before the dial
        core.send_js8call("RIG.GET_FREQ", "")
    except tx.TxError:
        return {"hz": None, "ptt": False}
    while time.time() - asked < wait:
        with core.STATUS_LOCK:
            answered, hz = (core.STATUS.get("rig_read_at") or 0) >= asked, core.STATUS.get("rig_read_dial")
        if answered:
            with core._js8_api_lock:
                ptt = core._js8_ptt["at"] >= asked and bool(core._js8_ptt["ptt"])
            return {"hz": hz or None, "ptt": ptt}
        time.sleep(0.05)
    return {"hz": None, "ptt": False}


def judge(want: int, read: dict) -> str:
    """'ok' (there), 'off' (somewhere else) or 'unknown' (no dial to compare)."""
    if not read["hz"]:
        return "unknown"
    return "ok" if abs(read["hz"] - want) <= (SPLIT_HZ if read["ptt"] else SLACK_HZ) else "off"


def message(state: str, want: int, got: Optional[int], before: Optional[int]) -> str:
    if state == "ok":
        return ""
    if state == "unknown":
        return (f"JS8Call did not report the dial, so the change to {nets.fmt_mhz(want)} is not confirmed. "
                "Look at the radio, and check rig control in JS8Call.")
    still = before and abs(got - before) <= SLACK_HZ
    return ((f"The radio did not move: it is still on {nets.fmt_mhz(got)}, not {nets.fmt_mhz(want)}." if still
             else f"The radio is on {nets.fmt_mhz(got)}, not {nets.fmt_mhz(want)}.")
            + " Check rig control and that Monitor is on in JS8Call, and that it is not transmitting; then try again.")


def _set(c: dict, read: dict) -> None:
    """Record a reading, and correct the TX log when the verdict changed."""
    state = judge(c["want"], read)
    with _lock:
        changed = state != c["state"]
        c.update(state=state, got=read["hz"], text=message(state, c["want"], read["hz"], c["before"]))
    if not changed:
        return
    result = {"ok": "sent", "off": f"error: dial reads {nets.fmt_mhz(read['hz'])}" if read["hz"] else "",
              "unknown": "error: sent, but the dial could not be read back"}[state]
    con = db.connect()
    try:
        con.execute("UPDATE tx_log SET result = ? WHERE id = ?", (result, c["log_id"]))
        con.commit()
    finally:
        con.close()
    print(f"[js8-tracker] dial check: {c['text'] or 'radio is on ' + nets.fmt_mhz(c['want'])}", flush=True)


def _current(c: dict) -> bool:
    with _lock:
        return _check is c


def _watch(c: dict) -> None:
    end = time.time() + WATCH_SECONDS
    while time.time() < end:
        time.sleep(WATCH_EVERY)
        if not _current(c):
            return
        read = read_dial()
        if not _current(c):                       # a newer change went out while we asked
            return
        _set(c, read)


def start(want: int, before: Optional[int], log_id: int) -> dict:
    """After RIG.SET_FREQ went out: first verdict now, then keep watching. Returns view()."""
    global _check
    c = {"id": log_id, "want": int(want), "before": before, "log_id": log_id, "state": None, "got": None, "text": ""}
    with _lock:
        _check = c
    end = time.time() + QUICK_WAIT
    while True:
        read = read_dial()
        if judge(c["want"], read) == "ok" or time.time() >= end or not _current(c):
            break
        time.sleep(0.4)
    _set(c, read)
    threading.Thread(target=_watch, args=(c,), daemon=True, name="dial-check").start()
    return _view(c)


def _view(c: dict) -> dict:
    with _lock:
        return {k: c[k] for k in ("id", "state", "want", "got", "text")}


def status() -> Optional[dict]:
    """The latest check, for the page. A warning goes away once the dial is where it was
    asked to be (set by hand, say); the TX log keeps what happened."""
    import core
    with _lock:
        c = _check
    if c is None or c["state"] is None:
        return None
    out = _view(c)
    if out["state"] != "ok":
        with core.STATUS_LOCK:
            dial = core.STATUS.get("current_dial_freq_hz")
            fresh = core.STATUS.get("rig_read_dial")
        if fresh and dial and abs(dial - c["want"]) <= SLACK_HZ:
            out.update(state="ok", got=dial, text="")
    return out
