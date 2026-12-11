"""Quiet mode for nets: turn JS8Call's auto reply and heartbeat networking off, then put them back.

Uses JS8Call's own API (3.x, API 2.6+): STATION.GET_CONFIG reads the state,
STATION.SET_AUTO_REPLY / SET_HBACK / SET_JS8HB / SET_HB_TIMER take
value "true"/"false" and answer with the new state. What was on before
quiet mode is saved here, so Restore puts back exactly that (and survives
a tracker restart). While quiet, the tracker's own heartbeat prompts are
paused too.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

# (config key, set command, label) in the order they are turned off;
# the HB timer first so no heartbeat goes out while the rest changes.
SWITCHES = [
    ("HB_TIMER_ACTIVE", "STATION.SET_HB_TIMER", "Heartbeat timer"),
    ("HBACK", "STATION.SET_HBACK", "HB acknowledgements"),
    ("JS8HB", "STATION.SET_JS8HB", "HB networking"),
    ("AUTO_REPLY", "STATION.SET_AUTO_REPLY", "Auto reply"),
]


def init_schema(cur) -> None:
    cur.execute("""CREATE TABLE IF NOT EXISTS quiet_state (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        since TEXT NOT NULL, saved TEXT NOT NULL, log_id INTEGER)""")


def state(cur) -> Optional[dict]:
    r = cur.execute("SELECT since, saved, log_id FROM quiet_state WHERE id = 1").fetchone()
    return {"since": r[0], "saved": json.loads(r[1]), "log_id": r[2]} if r else None


def _onoff(v) -> str:
    return "?" if v is None else ("on" if v else "off")


def plan(config: dict, action: str, saved: Optional[dict] = None) -> list[dict]:
    """The commands to send: [{key, command, value, what, from, to}], unchanged ones left out.
    on: everything that is on goes off. off: what was on before quiet mode goes back on."""
    out = []
    order = SWITCHES if action == "on" else list(reversed(SWITCHES))
    for key, cmd, label in order:
        cur = config.get(key)
        if action == "on":
            want = False
        else:
            if not (saved or {}).get(key):
                continue
            want = True
        if cur is not None and bool(cur) == want:
            continue
        out.append({"key": key, "command": cmd, "value": "true" if want else "false",
                    "what": label, "from": _onoff(cur), "to": _onoff(want)})
    return out


def enter(cur, config: dict, now: datetime, log_id: Optional[int] = None) -> None:
    saved = {k: bool(config.get(k)) for k, _, _ in SWITCHES if config.get(k) is not None}
    old = state(cur)
    if old:                                      # already quiet: keep what was on before the first time
        saved = old["saved"]
    cur.execute("INSERT OR REPLACE INTO quiet_state (id, since, saved, log_id) VALUES (1, ?, ?, ?)",
                (old["since"] if old else now.isoformat(), json.dumps(saved), log_id))


def leave(cur) -> None:
    cur.execute("DELETE FROM quiet_state WHERE id = 1")


def check(config: dict, steps: list[dict]) -> list[str]:
    """After sending: the steps JS8Call did not take."""
    return [f"{s['what']} is still {_onoff(config.get(s['key']))}" for s in steps
            if config.get(s["key"]) is None or bool(config.get(s["key"])) != (s["value"] == "true")]
