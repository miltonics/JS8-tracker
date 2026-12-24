"""Online SDRs in: what they heard and the settings. There is no route that sends."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

import core
import db
import sdr

router = APIRouter()


class SdrIn(BaseModel):
    name: str = ""
    address: str = ""
    grid: str = ""
    dials: list[int] = []
    on: bool = True


class SdrConfigIn(BaseModel):
    enabled: Optional[bool] = None
    dials: Optional[list[int]] = None
    speeds: Optional[list[str]] = None
    ident: Optional[str] = None
    stop_after_h: Optional[float] = None
    sdrs: Optional[list[SdrIn]] = None


@router.get("/api/sdr")
def api_sdr(minutes: int = Query(default=360, ge=1, le=43200)) -> dict:
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        data = sdr.listing(con.cursor(), minutes, datetime.now(timezone.utc), core.MYCALL,
                           lambda call: core._grid_cache.get(call)[1])
    finally:
        con.close()
    return {"status": core.sdr_link.status(), **data}


@router.post("/api/sdr")
def api_sdr_config(body: SdrConfigIn) -> dict:
    try:
        core.sdr_link.set_config({k: v for k, v in body.model_dump().items() if v is not None})
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return core.sdr_link.status()
