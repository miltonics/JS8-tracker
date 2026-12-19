"""Automatic quiet mode for scheduled nets (no confirm).

A net plan with "Quiet during the net" and "Automatically" ticked turns
JS8Call's auto reply, HB networking, HB acks and HB timer off at the plan's
start time (UTC) and puts back what was on when its length is up. Only the
clock decides: nothing heard on the air can start it. The frequency switch
is not part of this; it still asks as before.

apply() sends quiet-mode steps and records them; the confirm path in
routes/rig.py uses it too. tick() runs from a background thread.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Optional

import db
import nets
import quiet
import tx


def init_schema(cur) -> None:
    # run: the quiet mode this module turned on and must turn off at ends_at
    cur.execute("""CREATE TABLE IF NOT EXISTS auto_quiet_run (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        plan_id INTEGER NOT NULL, occurrence TEXT NOT NULL, ends_at TEXT NOT NULL)""")
    # done: the last occurrence of each plan already handled (entered or found quiet)
    cur.execute("""CREATE TABLE IF NOT EXISTS auto_quiet_done (
        plan_id INTEGER PRIMARY KEY, occurrence TEXT NOT NULL)""")


def get_run(cur) -> Optional[dict]:
    r = cur.execute("SELECT plan_id, occurrence, ends_at FROM auto_quiet_run WHERE id = 1").fetchone()
    return {"plan_id": r[0], "occurrence": r[1], "ends_at": r[2]} if r else None


def _done(cur, plan_id: int, occurrence: str) -> None:
    cur.execute("INSERT OR REPLACE INTO auto_quiet_done (plan_id, occurrence) VALUES (?, ?)", (plan_id, occurrence))


def due_start(plan: dict, now: datetime, done: Optional[str]) -> Optional[datetime]:
    """The occurrence whose quiet window [start, start + length) holds now and is not handled yet."""
    if not (plan.get("enabled") and plan.get("quiet") and plan.get("auto_quiet") and plan.get("duration_min")):
        return None
    t = nets.occurrence(plan, now, "last")
    if t is None or now >= t + timedelta(minutes=plan["duration_min"]):
        return None
    return None if done == t.isoformat() else t


def apply(qp: dict, now: datetime, cur, source_note: str = "") -> tuple[Optional[str], list, Optional[dict], str]:
    """Send the quiet-mode steps, read back, save or clear the saved state, log it.
    Returns (error, missed, config after, description)."""
    import core                                   # late: core is heavy and imports a lot
    error = None
    try:
        for st in qp["steps"]:
            core.send_js8call(st["command"], st["value"])
            time.sleep(0.15)
        after = core._read_js8_config(2.0) if qp["steps"] else qp["config"]
    except tx.TxError as exc:
        error, after = str(exc), None
    missed = quiet.check(after, qp["steps"]) if after is not None else []
    if after is None and error is None:
        error = "JS8Call did not confirm the new settings"
    desc = ("Quiet mode on: " if qp["action"] == "on" else "Quiet mode off: ") + (
        ", ".join(f"{s['what']} {s['to']}" for s in qp["steps"]) or "nothing to change") + source_note
    tx.log_tx(cur, now, desc, "config", f"quiet:{qp['action']}",
              "sent" if error is None and not missed else f"error: {error or '; '.join(missed)}")
    if error is None:
        if qp["action"] == "on":
            quiet.enter(cur, qp["config"], now, qp.get("log_id"))
        elif not missed:
            quiet.leave(cur)
    print(f"[js8-tracker] {desc}", flush=True)
    return error, missed, after, desc


_warned: set = set()


def _warn_once(key: str, text: str) -> None:
    if key not in _warned:
        _warned.add(key)
        print(f"[js8-tracker] auto quiet: {text}", flush=True)


def tick(now: datetime, read_config=None) -> Optional[str]:
    """One pass: end a run whose time is up, else start one that is due.
    Returns what it did ('on', 'off', 'skip') or None. read_config is for tests."""
    if read_config is None:
        import core
        read_config = lambda: core._read_js8_config(1.5)    # noqa: E731
    con = db.connect()
    try:
        cur = con.cursor()
        run = get_run(cur)
        q = quiet.state(cur)
        if run:
            if now < datetime.fromisoformat(run["ends_at"]):
                return None
            if not q:                             # already restored by hand or by the Return
                cur.execute("DELETE FROM auto_quiet_run")
                con.commit()
                return "skip"
            try:
                cfg = read_config()
            except tx.TxError:
                cfg = None
            if cfg is None:
                _warn_once("off" + run["occurrence"], "JS8Call did not answer; will restore when it does")
                return None
            error, missed, _, _ = apply({"action": "off", "steps": quiet.plan(cfg, "off", q["saved"]), "config": cfg},
                                        now, cur, " (automatic, net over)")
            if error is None and not missed:
                cur.execute("DELETE FROM auto_quiet_run")
            con.commit()
            return "off"
        done = {r[0]: r[1] for r in cur.execute("SELECT plan_id, occurrence FROM auto_quiet_done")}
        for plan in nets.plan_rows(cur):
            t = due_start(plan, now, done.get(plan["id"]))
            if t is None:
                continue
            if q:                                 # quiet by hand already: leave it to the operator
                _done(cur, plan["id"], t.isoformat())
                con.commit()
                return "skip"
            try:
                cfg = read_config()
            except tx.TxError:
                cfg = None
            if cfg is None:
                _warn_once("on" + t.isoformat(), f"JS8Call did not answer; will retry for {plan['name']}")
                return None
            error, _, _, _ = apply({"action": "on", "steps": quiet.plan(cfg, "on"), "config": cfg},
                                   now, cur, f" (automatic, {plan['name']})")
            if error is None:
                ends = t + timedelta(minutes=plan["duration_min"])
                cur.execute("INSERT OR REPLACE INTO auto_quiet_run (id, plan_id, occurrence, ends_at) VALUES (1, ?, ?, ?)",
                            (plan["id"], t.isoformat(), ends.isoformat()))
            _done(cur, plan["id"], t.isoformat())     # one try per net: an error is in the TX log
            con.commit()
            return "on" if error is None else None
        return None
    finally:
        con.close()
