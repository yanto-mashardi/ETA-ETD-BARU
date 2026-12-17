"""Authenticated administrative interface for AIS vessel selection."""
from datetime import datetime, timezone
import logging
from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import BaseModel, StrictBool, StrictInt, StrictStr
from cctv_manager import admin
from vessel_registry import read_registry, update_registry, read_poll_status, stamp, INITIAL

router = APIRouter(prefix="/api/inspection/vessels")

class Vessel(BaseModel):
    mmsi: StrictStr
    active: StrictBool

class Selection(BaseModel):
    revision: StrictInt
    vessels: list[Vessel]

def view(data):
    status=read_poll_status()
    now=datetime.now(timezone.utc)
    try: recent=0 <= (now-stamp(status["updated_at"])).total_seconds() <= 60
    except (KeyError, ValueError, TypeError): recent=False
    synced=recent and status.get("revision")==data["revision"]
    provider=status.get("status") if synced else "WAITING"
    result=[]
    for row in data["vessels"]:
        info=status.get("vessels",{}).get(row["mmsi"],{}) if synced and provider=="OK" else {}
        state="NONAKTIF" if not row["active"] else "MENUNGGU_DATA"
        if row["active"] and provider=="ERROR":state="GANGGUAN_API"
        if row["active"] and info:
            try:
                age=(now-stamp(info["ais_update_at"])).total_seconds()
                state="DATA_DITERIMA" if 0<=age<=300 and info.get("data_quality") in ("FRESH","DELAYED") else "DATA_KEDALUWARSA"
            except (KeyError,ValueError,TypeError):state="TIMESTAMP_TIDAK_VALID"
        last=status.get("last_seen",{}).get(row["mmsi"],{})
        result.append({**row,"shipname":info.get("shipname") or last.get("shipname"),"ais_update_at":info.get("ais_update_at") or last.get("ais_update_at"),"status":state,"model_scope":"EXISTING" if row["mmsi"] in INITIAL else "WAITING_VALIDATION"})
    return {"revision":data["revision"],"vessels":result,"api_status":provider,"poll_updated_at":status.get("updated_at") if recent else None,"poll_interval_seconds":10}

@router.get("")
def get_vessels(response: Response, authorization: str=Header(default="")):
    admin(authorization)
    response.headers["Cache-Control"]="no-store"
    try:return view(read_registry())
    except (OSError,ValueError):raise HTTPException(503,"Registry AIS tidak tersedia")

@router.put("")
def put_vessels(body: Selection, response: Response, authorization: str=Header(default="")):
    admin(authorization)
    response.headers["Cache-Control"]="no-store"
    try:
        data=update_registry(body.revision,[{"mmsi":v.mmsi,"active":v.active} for v in body.vessels])
    except RuntimeError as e:raise HTTPException(409,str(e))
    except ValueError as e:raise HTTPException(422,str(e))
    except OSError:raise HTTPException(503,"Registry AIS tidak dapat disimpan")
    logging.info("AIS vessel selection updated revision=%s active=%s",data["revision"],[v["mmsi"] for v in data["vessels"] if v["active"]])
    return view(data)
