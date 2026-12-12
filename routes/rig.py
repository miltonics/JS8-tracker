"""Net switcher, QSY, quiet mode and the net log (every change confirmed)."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Optional, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

import db
import tx
import nets
import netlog
import quiet

import core

router = APIRouter()


# ---- Net switcher: QSY on a schedule (every change confirmed) ----
class NetPrepareIn(BaseModel):
    plan_id: int
    action: Literal["switch", "return", "heartbeat"] = "switch"
    occurrence: Optional[str] = None


class NetApplyIn(BaseModel):
    token: str


def _plan(cur, plan_id: int) -> dict:
    p = next((p for p in nets.plan_rows(cur) if p["id"] == plan_id), None)
    if not p:
        raise HTTPException(status_code=404, detail="no such net")
    return p


class NetListIn(BaseModel):
    text: str
    js8_only: bool = True


@router.post("/api/nets/parse-list")
def api_nets_parse_list(body: NetListIn) -> dict:
    """A net list CSV the operator picked, parsed into plan suggestions. Nothing is
    stored: choosing one only fills the form."""
    if len(body.text) > 2_000_000:
        raise HTTPException(status_code=413, detail="that file is too big for a net list")
    try:
        rows = nets.parse_net_list(body.text, body.js8_only)
    except Exception as exc:              # csv errors: say so instead of a 500
        raise HTTPException(status_code=422, detail=f"could not read that as CSV: {exc}")
    return {"rows": rows}


@router.get("/api/nets/plans")
def api_nets_plans() -> dict:
    now = datetime.now(timezone.utc)
    con = db.connect()
    try:
        cur = con.cursor()
        plans = nets.plan_rows(cur)
        due = nets.due_items(cur, plans, now)
        session = nets.get_session(cur)
    finally:
        con.close()
    if session:
        p = next((p for p in plans if p["id"] == session["plan_id"]), None)
        session["plan_name"] = p["name"] if p else None
        session["prev_mhz"] = nets.fmt_mhz(session["prev_dial_hz"]) if session["prev_dial_hz"] else None
    return {"plans": [nets.plan_summary(p, now) for p in plans], "due": due, "session": session,
            "rig": core.rig_state(), "link": core.js8call_link(), "speeds": list(nets.SPEEDS)}


@router.post("/api/nets/plans")
def api_nets_plan_save(body: dict) -> dict:
    try:
        p = nets.validate_plan(body)
    except (nets.NetError, ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    cols = list(p)
    con = db.connect()
    try:
        cur = con.cursor()
        if p["on_date"]:                  # a new or moved one-off must still be ahead
            old = cur.execute("SELECT on_date, start_utc FROM net_plans WHERE id = ?",
                              (int(body.get("id") or 0),)).fetchone()
            if (not old or tuple(old) != (p["on_date"], p["start_utc"])) and \
                    nets.one_off_over(p, datetime.now(timezone.utc)):
                raise HTTPException(status_code=422, detail=f"{p['on_date']} {p['start_utc']}Z has already passed")
        if body.get("id"):
            cur.execute(f"UPDATE net_plans SET {', '.join(c + ' = ?' for c in cols)} WHERE id = ?",
                        [p[c] for c in cols] + [int(body["id"])])
            if not cur.rowcount:
                raise HTTPException(status_code=404, detail="no such net")
            pid = int(body["id"])
        else:
            cur.execute(f"INSERT INTO net_plans ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                        [p[c] for c in cols])
            pid = cur.lastrowid
        con.commit()
    finally:
        con.close()
    return {"id": pid}


@router.delete("/api/nets/plans/{plan_id}")
def api_nets_plan_delete(plan_id: int) -> dict:
    con = db.connect()
    try:
        cur = con.cursor()
        n = cur.execute("DELETE FROM net_plans WHERE id = ?", (plan_id,)).rowcount
        s = nets.get_session(cur)
        if s and s["plan_id"] == plan_id:
            nets.end_session(cur)
        con.commit()
    finally:
        con.close()
    if not n:
        raise HTTPException(status_code=404, detail="no such net")
    return {"ok": True}


@router.post("/api/nets/read-rig")
def api_nets_read_rig() -> dict:
    return {"rig": core._read_rig(), "link": core.js8call_link()}


@router.post("/api/nets/prepare")
def api_nets_prepare(body: NetPrepareIn) -> dict:
    """What a switch / return would change, or a heartbeat's text, plus a
    single-use confirm token. Changes nothing."""
    now = datetime.now(timezone.utc)
    con = db.connect()
    try:
        cur = con.cursor()
        plan = _plan(cur, body.plan_id)
        session = nets.get_session(cur)
    finally:
        con.close()
    if body.action == "heartbeat":
        with core.STATUS_LOCK:
            grid = (core.STATUS.get("my_grid") or "")[:4].upper()
        text = tx.check_text(f"@HB HEARTBEAT {grid}".strip())
        token, exp = core.tx_pending.add(text, now, f"net-hb:{plan['id']}")
        return {"kind": "tx", "token": token, "expires_at": exp.isoformat(), "source": f"net-hb:{plan['id']}",
                "warnings": [f"Heartbeat while on {plan['name']} (every {plan['heartbeat_min']} min)."],
                **core._tx_preview(text)}
    rig = core._read_rig(1.5)
    if body.action == "switch":
        target = plan
        title = f"Switch to {plan['name']}?"
    else:
        if not session or session["plan_id"] != plan["id"] or not session.get("prev_dial_hz"):
            raise HTTPException(status_code=409, detail="no earlier frequency to return to")
        target = {"dial_hz": session["prev_dial_hz"], "offset_hz": session["prev_offset_hz"],
                  "speed": session["prev_speed"]}
        title = f"{plan['name']} is over. Return to {nets.fmt_mhz(session['prev_dial_hz'])}?"
    ch = nets.changes(target, rig)
    payload = {"action": body.action, "plan_id": plan["id"], "occurrence": body.occurrence,
               "dial_hz": target["dial_hz"], "offset_hz": target.get("offset_hz"), "speed": target.get("speed")}
    warnings = []
    qa = _quiet_for_net(plan, body.action, warnings)
    if qa:
        payload["quiet"] = qa
        ch = ch + [{"what": s["what"], "from": s["from"], "to": s["to"]} for s in qa["steps"]]
    token, exp = core.tx_pending.add(f"QSY {plan['name']}", now, f"net:{body.action}", payload)
    if core.js8call_link()["state"] != "ok":
        warnings.append("JS8Call link is not OK; the change may not arrive.")
    if not ch:
        warnings.append("Already there: nothing would change.")
    return {"kind": "net", "token": token, "expires_at": exp.isoformat(), "title": title, "changes": ch,
            "quiet": bool(qa),
            "rig": rig, "warnings": warnings, "group_name": plan.get("group_name"), "notes": plan.get("notes")}


def _quiet_for_net(plan: dict, action: str, warnings: list) -> Optional[dict]:
    """Quiet mode steps to add to a net switch (plan has the quiet box) or a Return (quiet is on).
    None when there is nothing to do; reasons go into warnings."""
    con = db.connect()
    try:
        q = quiet.state(con.cursor())
    finally:
        con.close()
    if action == "switch" and not plan.get("quiet"):
        return None
    if action == "return" and not q:
        return None
    try:
        cfg = core._read_js8_config(1.5)
    except tx.TxError:
        cfg = None
    if cfg is None:
        warnings.append("JS8Call did not answer STATION.GET_CONFIG, so quiet mode is left out of this change"
                        + (" (Restore it from the Net log tab later)." if action == "return" else "."))
        return None
    if action == "switch":
        if q:
            warnings.append(f"Quiet mode is already on (since {q['since'][11:16]}Z).")
            return None
        steps = quiet.plan(cfg, "on")
        if not steps:
            warnings.append("Quiet mode: auto reply and HB networking are already off.")
            return None
        return {"action": "on", "steps": steps, "config": cfg}
    # Return: put back what was on (no steps still ends quiet mode)
    return {"action": "off", "steps": quiet.plan(cfg, "off", q["saved"]), "config": cfg}


def _apply_quiet(qp: dict, now: datetime, cur) -> tuple[Optional[str], list, Optional[dict], str]:
    """Send the quiet-mode steps, read back, save or clear the saved state, log it.
    Returns (error, missed, config after, description)."""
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
        ", ".join(f"{s['what']} {s['to']}" for s in qp["steps"]) or "nothing to change")
    tx.log_tx(cur, now, desc, "config", f"quiet:{qp['action']}",
              "sent" if error is None and not missed else f"error: {error or '; '.join(missed)}")
    if error is None:
        if qp["action"] == "on":
            quiet.enter(cur, qp["config"], now, qp.get("log_id"))
        elif not missed:
            quiet.leave(cur)
    print(f"[js8-tracker] {desc}", flush=True)
    return error, missed, after, desc


class QsyIn(BaseModel):
    freq: str


@router.post("/api/rig/prepare-qsy")
def api_rig_prepare_qsy(body: QsyIn) -> dict:
    """A by-hand frequency change (offset and speed stay as they are), as a
    confirm token for /api/nets/apply. Changes nothing."""
    now = datetime.now(timezone.utc)
    try:
        hz = nets.parse_freq(body.freq)
    except nets.NetError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    rig = core._read_rig(1.5)
    con = db.connect()
    try:
        session = nets.get_session(con.cursor())
    finally:
        con.close()
    ch = nets.changes({"dial_hz": hz}, rig)
    token, exp = core.tx_pending.add(f"QSY {nets.fmt_mhz(hz)}", now, "net:manual", {"action": "manual", "dial_hz": hz})
    warnings = []
    if core.js8call_link()["state"] != "ok":
        warnings.append("JS8Call link is not OK; the change may not arrive.")
    if not ch:
        warnings.append("Already there: nothing would change.")
    if session and not session.get("return_handled"):
        warnings.append("A net switch is active; its Return will still go back to the frequency from before the net.")
    return {"kind": "net", "token": token, "expires_at": exp.isoformat(),
            "title": f"Change frequency to {nets.fmt_mhz(hz)} ({nets.ham_band(hz)})?",
            "changes": ch, "rig": rig, "warnings": warnings}


@router.get("/api/rig/recent")
def api_rig_recent() -> dict:
    con = db.connect()
    try:
        return {"items": nets.recent_freqs(con.cursor())}
    finally:
        con.close()


@router.delete("/api/rig/recent/{dial_hz}")
def api_rig_recent_delete(dial_hz: int) -> dict:
    con = db.connect()
    try:
        gone = nets.forget_freq(con.cursor(), dial_hz)
        con.commit()
    finally:
        con.close()
    if not gone:
        raise HTTPException(status_code=404, detail="not in the list")
    return {"ok": True}


@router.post("/api/nets/apply")
def api_nets_apply(body: NetApplyIn) -> dict:
    """Redeem a confirm token: send RIG.SET_FREQ / MODE.SET_SPEED, record the session."""
    now = datetime.now(timezone.utc)
    try:
        pending = core.tx_pending.take(body.token, now, kind="net")
    except tx.TxError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    pl = pending.payload or {}
    if not pending.source.startswith("net:") or not pl:
        raise HTTPException(status_code=409, detail="that confirmation is not for a frequency change")
    rig_before = core.rig_state()
    error = None
    try:
        params = {"DIAL": int(pl["dial_hz"])}
        if pl.get("offset_hz") is not None:
            params["OFFSET"] = int(pl["offset_hz"])
        core.send_js8call("RIG.SET_FREQ", "", params)
        if pl.get("speed") is not None:
            core.send_js8call("MODE.SET_SPEED", "", {"SPEED": int(pl["speed"])})
    except tx.TxError as exc:
        error = str(exc)
    desc = (f"{'Return' if pl['action'] == 'return' else 'QSY'} to {nets.fmt_mhz(pl['dial_hz'])}"
            + (f" offset {pl['offset_hz']}" if pl.get("offset_hz") is not None else "")
            + (f" {nets.SPEED_NAMES[pl['speed']]}" if pl.get("speed") is not None else ""))
    con = db.connect()
    try:
        cur = con.cursor()
        manual = pl["action"] == "manual"          # by hand: no net plan, no session
        plan = {"id": "manual", "name": "by hand"} if manual else _plan(cur, pl["plan_id"])
        tx.log_tx(cur, now, f"{desc} ({plan['name']})", "qsy", f"net:{plan['id']}",
                  "sent" if error is None else f"error: {error}")
        quiet_missed = []
        if error is None and pl.get("quiet"):
            qerr, quiet_missed, _, _ = _apply_quiet(pl["quiet"], now, cur)
            if qerr:
                quiet_missed = [qerr]
        if error is None and manual:
            nets.remember_freq(cur, pl["dial_hz"], now)
        elif error is None:
            if pl["action"] == "switch":
                nets.start_session(cur, plan, rig_before, now)
                nets.mark_handled(cur, plan["id"], pl.get("occurrence"), now)
            else:
                nets.end_session(cur)
        con.commit()
    finally:
        con.close()
    if error:
        raise HTTPException(status_code=502, detail=error)
    print(f"[js8-tracker] {desc} ({plan['name']})", flush=True)
    return {"ok": True, "rig": core._read_rig(2.0), "quiet_missed": quiet_missed}


@router.post("/api/nets/skip")
def api_nets_skip(body: NetPrepareIn) -> dict:
    now = datetime.now(timezone.utc)
    con = db.connect()
    try:
        cur = con.cursor()
        _plan(cur, body.plan_id)
        if body.action == "switch":
            nets.mark_handled(cur, body.plan_id, body.occurrence, now)
        elif body.action == "return":
            nets.end_session(cur)                     # stay where we are
        else:
            nets.note_heartbeat(cur, now)
        con.commit()
    finally:
        con.close()
    return {"ok": True}


class QuietPrepareIn(BaseModel):
    action: Literal["on", "off"]
    log_id: Optional[int] = None


class QuietApplyIn(BaseModel):
    token: str


@router.get("/api/quiet")
def api_quiet() -> dict:
    """Quiet mode state, and JS8Call's current settings if it answers."""
    con = db.connect()
    try:
        q = quiet.state(con.cursor())
    finally:
        con.close()
    try:
        cfg = core._read_js8_config(1.5)
    except tx.TxError:
        cfg = None
    return {"quiet": q, "config": {k: cfg.get(k) for k, _, _ in quiet.SWITCHES} if cfg else None,
            "labels": {k: label for k, _, label in quiet.SWITCHES}}


@router.post("/api/quiet/prepare")
def api_quiet_prepare(body: QuietPrepareIn) -> dict:
    """What quiet mode on / restore would change, as a confirm token. Changes nothing."""
    now = datetime.now(timezone.utc)
    try:
        cfg = core._read_js8_config(2.0)
    except tx.TxError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    if cfg is None:
        raise HTTPException(status_code=503, detail="JS8Call did not answer STATION.GET_CONFIG "
                            "(needs JS8Call 3.x with the API on): nothing can be changed from here")
    con = db.connect()
    try:
        q = quiet.state(con.cursor())
    finally:
        con.close()
    warnings = []
    if body.action == "off" and not q:
        raise HTTPException(status_code=409, detail="quiet mode is not on")
    steps = quiet.plan(cfg, body.action, q["saved"] if q else None)
    if body.action == "on" and q:
        warnings.append(f"Quiet mode is already on since {q['since'][11:16]}Z; Restore will still put back what was on before that.")
    if not steps:
        warnings.append("Nothing to change: " + ("all of these are already off." if body.action == "on"
                                                   else "nothing was on before quiet mode."))
    token, exp = core.tx_pending.add("quiet " + body.action, now, f"quiet:{body.action}",
                                {"action": body.action, "steps": steps, "log_id": body.log_id, "config": cfg})
    title = ("Quiet mode for the net: turn these off in JS8Call?" if body.action == "on"
             else "End quiet mode: put these back on in JS8Call?")
    return {"kind": "quiet", "token": token, "expires_at": exp.isoformat(), "title": title,
            "changes": [{"what": s["what"], "from": s["from"], "to": s["to"]} for s in steps],
            "warnings": warnings}


@router.post("/api/quiet/apply")
def api_quiet_apply(body: QuietApplyIn) -> dict:
    """Redeem a quiet-mode token: send the setters, read the state back, save or clear."""
    now = datetime.now(timezone.utc)
    try:
        pending = core.tx_pending.take(body.token, now, kind="quiet")
    except tx.TxError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    pl = pending.payload or {}
    con = db.connect()
    try:
        error, missed, after, _ = _apply_quiet(pl, now, con.cursor())
        con.commit()
    finally:
        con.close()
    if error:
        raise HTTPException(status_code=502, detail=error)
    return {"ok": not missed, "missed": missed,
            "config": {k: after.get(k) for k, _, _ in quiet.SWITCHES} if after else None}


class NetLogStartIn(BaseModel):
    group: str
    back_min: int = 0
    title: Optional[str] = None


class NetLogPatchIn(BaseModel):
    title: Optional[str] = None
    notes: Optional[str] = None


class NetLogMarkIn(BaseModel):
    call: str
    action: Literal["add", "strike", "clear"]
    note: Optional[str] = None


def _netlog_db(fn, commit: bool = False):
    con = db.connect()
    try:
        try:
            out = fn(con.cursor())
        except netlog.NetLogError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        if commit:
            con.commit()
        return out
    finally:
        con.close()


def _netlog_one(cur, log_id: int) -> dict:
    log = netlog.get(cur, log_id)
    if not log:
        raise HTTPException(status_code=404, detail="no such net log")
    return netlog.checkins(cur, log, core._tx_context()[0], datetime.now(timezone.utc))


@router.get("/api/netlog")
def api_netlog() -> dict:
    def run(cur):
        act = netlog.active(cur)
        group = None
        sess = nets.get_session(cur)
        if sess:
            r = cur.execute("SELECT group_name FROM net_plans WHERE id = ?", (sess["plan_id"],)).fetchone()
            group = r[0] if r and r[0] else None
        return {"active": netlog.checkins(cur, act, core._tx_context()[0], datetime.now(timezone.utc)) if act else None,
                "logs": netlog.listing(cur), "plan_group": group}
    return _netlog_db(run)


@router.get("/api/netlog/{log_id}")
def api_netlog_get(log_id: int) -> dict:
    return _netlog_db(lambda cur: _netlog_one(cur, log_id))


@router.post("/api/netlog/start")
def api_netlog_start(body: NetLogStartIn) -> dict:
    log_id = _netlog_db(lambda cur: netlog.start(cur, body.group, datetime.now(timezone.utc), body.back_min, body.title),
                        commit=True)
    return {"ok": True, "id": log_id}


@router.post("/api/netlog/{log_id}/stop")
def api_netlog_stop(log_id: int) -> dict:
    _netlog_db(lambda cur: netlog.stop(cur, log_id, datetime.now(timezone.utc)), commit=True)
    return {"ok": True}


@router.patch("/api/netlog/{log_id}")
def api_netlog_patch(log_id: int, body: NetLogPatchIn) -> dict:
    _netlog_db(lambda cur: netlog.update(cur, log_id, body.title, body.notes), commit=True)
    return {"ok": True}


@router.delete("/api/netlog/{log_id}")
def api_netlog_delete(log_id: int) -> dict:
    if not _netlog_db(lambda cur: netlog.delete(cur, log_id), commit=True):
        raise HTTPException(status_code=404, detail="no such net log")
    return {"ok": True}


@router.post("/api/netlog/{log_id}/mark")
def api_netlog_mark(log_id: int, body: NetLogMarkIn) -> dict:
    def run(cur):
        _netlog_one(cur, log_id)
        netlog.mark(cur, log_id, body.call, body.action, datetime.now(timezone.utc), body.note)
    _netlog_db(run, commit=True)
    return {"ok": True}


@router.post("/api/netlog/{log_id}/ack/prepare")
def api_netlog_ack_prepare(log_id: int) -> dict:
    """'@GROUP QSL CALL CALL …' for the check-ins not acked yet, as a transmit
    confirmation (single-use token). Sends nothing."""
    now = datetime.now(timezone.utc)
    plan = _netlog_db(lambda cur: netlog.ack_plan(cur, _netlog_one(cur, log_id)))
    try:
        text = tx.check_text(plan["text"])
    except tx.TxError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    token, exp = core.tx_pending.add(text, now, plan["source"])
    return {"kind": "tx", "token": token, "expires_at": exp.isoformat(), "source": plan["source"],
            "calls": plan["calls"], "warnings": plan["warnings"], **core._tx_preview(text)}


@router.get("/api/netlog/{log_id}/export", response_class=PlainTextResponse)
def api_netlog_export(log_id: int, anonymize: bool = Query(default=False)) -> PlainTextResponse:
    data = _netlog_db(lambda cur: _netlog_one(cur, log_id))
    return PlainTextResponse(netlog.format_log(data, core._tx_context()[0], anonymize))
