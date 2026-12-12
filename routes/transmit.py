"""Transmit (every send confirmed by the operator), mail and heartbeat."""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone, timedelta
from typing import Optional, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

import db
import tx
import nets
import inbox
import hb
import quiet

import core

router = APIRouter()


class TxReportIn(BaseModel):
    to: str
    report_type: str
    values: dict = {}


class TxPrepareIn(BaseModel):
    to: Optional[str] = None
    report_type: Optional[str] = None
    values: dict = {}
    schedule_id: Optional[int] = None
    agn_event_id: Optional[str] = None     # ask the sender of this partial message to repeat
    snr: Optional[Literal["ask", "tell"]] = None   # with `to`: CALL SNR? / CALL SNR -12


class TxSendIn(BaseModel):
    token: str
    mode: Literal["send", "box"] = "send"
    box_ok: bool = False             # the operator saw that JS8Call's box isn't empty and sends anyway


class TxCheckIn(BaseModel):
    token: str
    mode: Literal["send", "box"] = "send"


class TxScheduleIn(BaseModel):
    to: str
    report_type: str
    values: dict = {}
    first_at: str
    repeat_minutes: int = 0
    label: Optional[str] = None


@router.post("/api/tx/link-test")
def api_tx_link_test() -> dict:
    """Ask JS8Call for its callsign (read-only, nothing is transmitted) and wait
    up to 3 s for the answer: proves JS8Call accepts our commands."""
    asked = time.time()
    try:
        core.send_js8call("STATION.GET_CALLSIGN", "")
    except tx.TxError as exc:
        return {"ok": False, "detail": str(exc)}
    while time.time() - asked < 3:
        with core._js8_api_lock:
            reply = core._js8_api_peer.get("probe_reply")
        if reply and reply[0] >= asked:
            return {"ok": True, "callsign": reply[1], "ms": round((reply[0] - asked) * 1000)}
        time.sleep(0.05)
    return {"ok": False, "detail": "JS8Call did not answer. In JS8Call: Settings > Reporting > API, "
                                   "tick 'Accept UDP requests'."}


@router.get("/api/tx/forms")
def api_tx_forms() -> dict:
    my_call, my_grid, speed, band = core._tx_context()
    return {"forms": tx.FORMS, "my_call": my_call, "my_grid": my_grid, "band": band,
            "dtg": tx.dtg(datetime.now(timezone.utc)), "link": core.js8call_link()}


@router.post("/api/tx/encode")
def api_tx_encode(body: TxReportIn) -> dict:
    """Preview only: the text a report would go out as. Sends nothing."""
    try:
        text = tx.check_text(tx.encode_report(body.report_type, body.values, body.to, datetime.now(timezone.utc)))
    except tx.TxError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return core._tx_preview(text)


@router.get("/api/tx/snr-recent")
def api_tx_snr_recent(minutes: int = Query(default=60, ge=5, le=1440)) -> dict:
    """Stations decoded lately with their latest SNR, newest first, for the SNR quick row."""
    since = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    con = db.connect()
    try:
        rows = con.execute("""
            SELECT e.source_station, e.rx_snr, e.timestamp FROM events e
            JOIN (SELECT source_station s, MAX(timestamp) t FROM events
                  WHERE rx_snr IS NOT NULL AND source_station IS NOT NULL AND timestamp >= ?
                  GROUP BY source_station) last ON e.source_station = last.s AND e.timestamp = last.t
            ORDER BY e.timestamp DESC LIMIT 40""", (since,)).fetchall()
    finally:
        con.close()
    me = core._tx_context()[0]
    return {"items": [{"call": c, "snr": n, "at": t} for c, n, t in rows if c != me]}


@router.post("/api/tx/prepare")
def api_tx_prepare(body: TxPrepareIn) -> dict:
    """Final text plus a single-use confirm token (2 minutes). Sends nothing."""
    now = datetime.now(timezone.utc)
    source = "composer"
    extra: dict = {"warnings": []}
    try:
        if body.snr:
            con = db.connect()
            try:
                plan = tx.snr_plan(con.cursor(), body.to or "", body.snr, now, core._tx_context()[0])
            finally:
                con.close()
            text = plan["text"]
            source = f"snr-{body.snr}:{text.split()[0]}"
            extra = plan
        elif body.agn_event_id:
            con = db.connect()
            try:
                plan = tx.agn_plan(con.cursor(), body.agn_event_id, core._tx_context()[0])
            finally:
                con.close()
            text = plan["text"]
            source = f"agn:{body.agn_event_id}"
            extra = plan
        elif body.schedule_id is not None:
            con = db.connect()
            try:
                row = con.execute(
                    "SELECT to_dest, report_type, values_json FROM tx_schedule WHERE id = ? AND enabled = 1",
                    (body.schedule_id,)).fetchone()
            finally:
                con.close()
            if not row:
                raise HTTPException(status_code=404, detail="no such active schedule")
            text = tx.encode_report(row[1], json.loads(row[2]), row[0], now)
            source = f"schedule:{body.schedule_id}"
        else:
            text = tx.encode_report(body.report_type or "", body.values, body.to or "", now)
        text = tx.check_text(text)
    except tx.TxError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    token, exp = core.tx_pending.add(text, now, source)
    return {"token": token, "expires_at": exp.isoformat(), "source": source, **extra, **core._tx_preview(text)}


@router.post("/api/tx/check")
def api_tx_check(body: TxCheckIn) -> dict:
    """For the confirm dialog: JS8Call's box, Auto reply, and our sends still
    waiting in its queue. Reads only; the token stays unused."""
    pending = core.tx_pending.peek(body.token)
    if pending is None:
        raise HTTPException(status_code=409, detail="this confirmation was already used or never existed")
    return core.tx_check(pending.text, body.mode)


@router.post("/api/tx/waiting/clear")
def api_tx_waiting_clear() -> dict:
    """The operator pressed Halt in JS8Call: stop counting our sends as waiting there.
    Changes nothing in JS8Call."""
    now = datetime.now(timezone.utc)
    con = db.connect()
    try:
        n = tx.clear_waiting(con.cursor(), now)
        con.commit()
    finally:
        con.close()
    return {"ok": True, "cleared": n}


@router.get("/api/tx/waiting")
def api_tx_waiting() -> dict:
    """Our sends still waiting in JS8Call. When there are any, ask JS8Call what it
    holds and settle the list first (reads only)."""
    con = db.connect()
    try:
        held = tx.waiting(con.cursor(), datetime.now(timezone.utc))
    finally:
        con.close()
    state = None
    if held:
        state = core.read_js8_state()
        if core.settle_waiting(state):
            con = db.connect()
            try:
                held = tx.waiting(con.cursor(), datetime.now(timezone.utc))
            finally:
                con.close()
    return {"waiting": held, "queue": state["queue"] if state else None,
            "can_halt": bool(state and state["queue"] is not None), "held_text": core.js8_held_text(state)}


@router.post("/api/js8call/halt")
def api_js8call_halt() -> dict:
    """Halt in JS8Call (RIG.TX_HALT), after the operator confirmed: stops a
    transmission and clears JS8Call's box. JS8Call keeps its queue."""
    try:
        r = core.js8_halt()
    except tx.TxError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    if not r["halted"]:
        raise HTTPException(status_code=504, detail="JS8Call didn't answer the Halt (older JS8Call?). "
                                                    "Press Halt in JS8Call itself.")
    return r


@router.post("/api/tx/send")
def api_tx_send(body: TxSendIn) -> dict:
    """Redeem a confirm token: send exactly the prepared text to JS8Call.

    Refused (token kept) while an earlier send still waits in JS8Call's queue,
    and while JS8Call's box has text unless the operator chose to send anyway."""
    now = datetime.now(timezone.utc)
    peek = core.tx_pending.peek(body.token)
    if peek is not None and tx.token_kind(peek.source) == "tx":
        check = core.tx_check(peek.text, body.mode)
        if check["blocked"]:
            raise HTTPException(status_code=409, detail=check["blocked"])
        if check["box_busy"] and not body.box_ok:
            raise HTTPException(status_code=409, detail=check["warnings"][0])
    try:
        pending = core.tx_pending.take(body.token, now, kind="tx")
    except tx.TxError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    msg_type = "TX.SEND_MESSAGE" if body.mode == "send" else "TX.SET_TEXT"
    error = None
    try:
        core.send_js8call(msg_type, pending.text)
    except tx.TxError as exc:
        error = str(exc)
    con = db.connect()
    try:
        cur = con.cursor()
        log_id = tx.log_tx(cur, now, pending.text, body.mode, pending.source,
                           "sent" if error is None else f"error: {error}")
        if error is None and pending.source.startswith("schedule:"):
            tx.advance_schedule(cur, int(pending.source.split(":", 1)[1]), now, sent=True)
        if error is None and pending.source.startswith("net-hb:"):
            nets.note_heartbeat(cur, now)
        if error is None and pending.source in ("hb", "hb:repeat"):
            hb.note_sent(cur, now)
        con.commit()
    finally:
        con.close()
    if error:
        raise HTTPException(status_code=502, detail=error)
    print(f"[js8-tracker] TX {'sent' if body.mode == 'send' else 'put in JS8Call box'}: {pending.text}", flush=True)
    return {"ok": True, "log_id": log_id, "text": pending.text, "mode": body.mode}


@router.get("/api/tx/log")
def api_tx_log(limit: int = Query(default=20, ge=1, le=200)) -> list[dict]:
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM tx_log ORDER BY id DESC LIMIT ?", (limit,))]
    finally:
        con.close()


def _parse_when(s: str) -> datetime:
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=422, detail="first_at must be an ISO time")
    return (t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t).astimezone(timezone.utc)


@router.get("/api/tx/schedule")
def api_tx_schedule() -> dict:
    now = datetime.now(timezone.utc)
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in con.execute(
            "SELECT * FROM tx_schedule WHERE enabled = 1 ORDER BY next_due")]
    finally:
        con.close()
    for r in rows:
        r["values"] = json.loads(r.pop("values_json") or "{}")
        r["due"] = datetime.fromisoformat(r["next_due"]) <= now
    return {"items": rows, "due": [r for r in rows if r["due"]], "link": core.js8call_link()}


@router.post("/api/tx/schedule")
def api_tx_schedule_add(body: TxScheduleIn) -> dict:
    now = datetime.now(timezone.utc)
    try:
        tx.encode_report(body.report_type, body.values, body.to, now)   # validate now, encode at send time
    except tx.TxError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if not 0 <= body.repeat_minutes <= 7 * 24 * 60:
        raise HTTPException(status_code=422, detail="repeat must be 0 (once) to 10080 minutes")
    if 0 < body.repeat_minutes < 10:
        raise HTTPException(status_code=422, detail="repeat no more often than every 10 minutes")
    first = _parse_when(body.first_at)
    con = db.connect()
    try:
        cur = con.cursor()
        cur.execute("""INSERT INTO tx_schedule (label, to_dest, report_type, values_json, next_due,
                       repeat_minutes, enabled, created_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?)""",
                    (body.label, tx.check_destination(body.to), body.report_type.upper(),
                     json.dumps(body.values), first.isoformat(), body.repeat_minutes, now.isoformat()))
        sid = cur.lastrowid
        con.commit()
    finally:
        con.close()
    return {"id": sid, "next_due": first.isoformat()}


@router.post("/api/tx/schedule/{sid}/skip")
def api_tx_schedule_skip(sid: int) -> dict:
    con = db.connect()
    try:
        tx.advance_schedule(con.cursor(), sid, datetime.now(timezone.utc), sent=False)
        con.commit()
    finally:
        con.close()
    return {"ok": True}


@router.delete("/api/tx/schedule/{sid}")
def api_tx_schedule_delete(sid: int) -> dict:
    con = db.connect()
    try:
        n = con.execute("DELETE FROM tx_schedule WHERE id = ?", (sid,)).rowcount
        con.commit()
    finally:
        con.close()
    if not n:
        raise HTTPException(status_code=404, detail="no such schedule")
    return {"ok": True}


# ---- Mail: JS8Call's inbox (read-only), queries and posting for pickup ----
class MailQueryIn(BaseModel):
    holder: str
    msg_id: Optional[str] = None


class MailPostIn(BaseModel):
    to: str
    text: str


class MailApplyIn(BaseModel):
    token: str


@router.get("/api/mail")
def api_mail(view: Literal["for_me", "holding", "posted"] = "for_me",
             scope: Literal["me", "group", "all"] = "me",
             group: Optional[str] = None,
             limit: int = Query(default=200, ge=1, le=1000)) -> dict:
    my_call = core._tx_context()[0]
    path = inbox.find_inbox()
    error = None
    views = {"for_me": [], "holding": [], "posted": []}
    if path is None:
        error = "JS8Call inbox not found (~/.local/share/JS8Call*/inbox.db3)"
    else:
        try:
            views = inbox.classify(inbox.read_inbox(path), my_call)
        except sqlite3.Error as exc:
            error = f"could not read {path}: {exc}"
    items = views[view]
    if view == "for_me":
        if scope != "all":
            items = [m for m in items if m["scope"] == scope]
        if group:
            items = [m for m in items if m["to"] == group.upper()]
    groups = sorted({m["to"] for m in views["for_me"] if m["scope"] == "group"})
    con = db.connect()
    try:
        offers = inbox.offers_for(con.cursor(), my_call)
    finally:
        con.close()
    return {
        "view": view, "items": items[:limit], "total": len(items), "groups": groups,
        "counts": {
            "for_me": sum(1 for m in views["for_me"] if m["scope"] == "me"),
            "for_me_unread": sum(1 for m in views["for_me"] if m["scope"] == "me" and m["type"] == "UNREAD"),
            "group": sum(1 for m in views["for_me"] if m["scope"] == "group"),
            "holding": len(views["holding"]),
            "holding_waiting": sum(1 for m in views["holding"] if not m["delivered"]),
            "posted": len(views["posted"]),
            "offers": len(offers),
        },
        "offers": offers, "inbox_path": str(path) if path else None, "error": error,
        "my_call": my_call, "link": core.js8call_link(),
    }


@router.post("/api/mail/prepare-query")
def api_mail_prepare_query(body: MailQueryIn) -> dict:
    """'HOLDER QUERY MSG n' (or QUERY MSGS) as a transmit confirmation. Sends nothing."""
    now = datetime.now(timezone.utc)
    try:
        holder = tx.check_destination(body.holder)
        msg_id = (body.msg_id or "").strip()
        if msg_id and not msg_id.isdigit():
            raise tx.TxError("message id must be a number")
        text = tx.check_text(f"{holder} QUERY MSG {msg_id}" if msg_id else f"{holder} QUERY MSGS")
    except tx.TxError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    source = f"query:{holder}"
    token, exp = core.tx_pending.add(text, now, source)
    warnings = [] if msg_id else [f"Asks {holder} whether it holds anything for you; JS8Call answers YES MSG ID n or NO MSGS."]
    return {"kind": "tx", "token": token, "expires_at": exp.isoformat(), "source": source,
            "warnings": warnings, **core._tx_preview(text)}


@router.post("/api/mail/prepare-post")
def api_mail_prepare_post(body: MailPostIn) -> dict:
    """Store a message in JS8Call for a station or group to pick up. Confirm first."""
    now = datetime.now(timezone.utc)
    try:
        to = tx.check_destination(body.to)
        text = tx.check_text(body.text)
    except tx.TxError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    token, exp = core.tx_pending.add(text, now, "post", {"action": "post", "to": to, "text": text})
    return {"kind": "post", "token": token, "expires_at": exp.isoformat(), "to": to, "text": text,
            "title": f"Post for {to} to pick up?", "link": core.js8call_link(),
            "warnings": [f"JS8Call keeps it and transmits it when {to} asks (QUERY MSGS / QUERY MSG), "
                         "if auto-reply is on in JS8Call." +
                         (" Every station in the group can pick it up." if to.startswith("@") else "")]}


@router.post("/api/mail/apply-post")
def api_mail_apply_post(body: MailApplyIn) -> dict:
    now = datetime.now(timezone.utc)
    try:
        pending = core.tx_pending.take(body.token, now, kind="post")
    except tx.TxError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    pl = pending.payload or {}
    if pending.source != "post" or pl.get("action") != "post":
        raise HTTPException(status_code=409, detail="that confirmation is not for posting a message")
    error = None
    try:
        core.send_js8call("INBOX.STORE_MESSAGE", "", {"CALLSIGN": pl["to"], "TEXT": pl["text"]})
    except tx.TxError as exc:
        error = str(exc)
    con = db.connect()
    try:
        tx.log_tx(con.cursor(), now, f"{pl['to']} (posted) {pl['text']}", "post", "post",
                  "sent" if error is None else f"error: {error}")
        con.commit()
    finally:
        con.close()
    if error:
        raise HTTPException(status_code=502, detail=error)
    print(f"[js8-tracker] posted for {pl['to']}: {pl['text']}", flush=True)
    return {"ok": True}


class HbSettingsIn(BaseModel):
    repeat_min: Optional[int] = None
    grid_chars: Optional[int] = None


class HbPrepareIn(BaseModel):
    repeat: bool = False          # opened by the repeat timer (the dialog offers Skip)


@router.get("/api/hb")
def api_hb() -> dict:
    my_call, my_grid = core._tx_context()[:2]
    con = db.connect()
    try:
        out = hb.overview(con.cursor(), my_call, my_grid, datetime.now(timezone.utc))
        q = quiet.state(con.cursor())
    finally:
        con.close()
    if q:                                        # quiet mode: no heartbeat prompts during the net
        out["due"] = False
        out["quiet_since"] = q["since"]
    return out


@router.post("/api/hb/settings")
def api_hb_settings(body: HbSettingsIn) -> dict:
    con = db.connect()
    try:
        try:
            st = hb.save_settings(con.cursor(), body.repeat_min, body.grid_chars)
        except hb.HbError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        con.commit()
    finally:
        con.close()
    return st


@router.post("/api/hb/prepare")
def api_hb_prepare(body: HbPrepareIn) -> dict:
    """A heartbeat as a transmit confirmation. Sends nothing."""
    now = datetime.now(timezone.utc)
    my_call, my_grid = core._tx_context()[:2]
    con = db.connect()
    try:
        cur = con.cursor()
        st = hb.settings(cur)
        last = hb.last_sent(cur, st)
    finally:
        con.close()
    try:
        text = tx.check_text(hb.text_for(my_grid, st["grid_chars"]))
    except (hb.HbError, tx.TxError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    source = "hb:repeat" if body.repeat else "hb"
    token, exp = core.tx_pending.add(text, now, source)
    warnings = []
    if last:
        mins = (now - datetime.fromisoformat(last)).total_seconds() / 60
        if mins < 10:
            warnings.append(f"Your last heartbeat went out {int(mins)} min ago (JS8Call's own HB timer counts too).")
    if body.repeat:
        warnings.append(f"Repeat every {st['repeat_min']} min. Skip waits for the next slot.")
    return {"kind": "tx", "token": token, "expires_at": exp.isoformat(), "source": source,
            "warnings": warnings, **core._tx_preview(text)}


@router.post("/api/hb/skip")
def api_hb_skip() -> dict:
    con = db.connect()
    try:
        hb.skip(con.cursor(), datetime.now(timezone.utc))
        con.commit()
    finally:
        con.close()
    return {"ok": True}
