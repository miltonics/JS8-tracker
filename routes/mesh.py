"""Meshtastic in: nodes, texts and the link's settings. There is no route that sends."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

import core
import db
import mesh

router = APIRouter()


class MeshConfigIn(BaseModel):
    enabled: Optional[bool] = None
    port: Optional[str] = None


@router.get("/api/mesh")
def api_mesh(minutes: int = Query(default=360, ge=1, le=43200)) -> dict:
    con = db.connect()
    con.row_factory = sqlite3.Row
    try:
        data = mesh.listing(con.cursor(), minutes, datetime.now(timezone.utc))
    finally:
        con.close()
    return {"status": core.mesh_link.status(), **data}


@router.get("/api/mesh/ports")
def api_mesh_ports() -> dict:
    """USB serial ports to choose from (none is opened)."""
    try:
        return {"ports": mesh.list_ports()}
    except ImportError:
        return {"ports": []}


@router.post("/api/mesh")
def api_mesh_config(body: MeshConfigIn) -> dict:
    try:
        core.mesh_link.set_config({k: v for k, v in body.model_dump().items() if v is not None})
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return core.mesh_link.status()
