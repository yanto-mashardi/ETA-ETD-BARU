"""Persistent shared AIS monitoring selection; no credentials or historical writes."""
import json
import os
import re
import tempfile
import fcntl
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

INITIAL = ("525002060", "525002121", "525003298", "525015047", "525100240")
ALIASES = {"50862783": "525100240"}
DEFAULT_PATH = "/var/lib/bima2-ais/vessels.json"

def path():
    return Path(os.getenv("BIMA2_VESSEL_REGISTRY", DEFAULT_PATH))

def utcnow():
    return datetime.now(timezone.utc).isoformat()

def stamp(value):
    t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("Timestamp requires timezone")
    return t.astimezone(timezone.utc)

def initial():
    return {"revision": 0, "updated_at": None, "vessels": [
        {"mmsi": m, "active": True, "enabled_since": None} for m in INITIAL]}

def validate(data):
    if not isinstance(data, dict) or type(data.get("revision")) is not int or data["revision"] < 0:
        raise ValueError("Invalid vessel registry")
    rows = data.get("vessels")
    if not isinstance(rows, list) or len(rows) > 200:
        raise ValueError("Invalid vessel list")
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("mmsi"), str) or not re.fullmatch(r"[1-9][0-9]{8}", row["mmsi"]) or type(row.get("active")) is not bool:
            raise ValueError("Invalid MMSI or status")
        if row["mmsi"] in seen:
            raise ValueError("Duplicate MMSI")
        seen.add(row["mmsi"])
        if row.get("enabled_since") is not None:
            stamp(row["enabled_since"])
    if not set(INITIAL).issubset(seen):
        raise ValueError("Original vessels cannot be removed")
    return data

def read_registry(p=None):
    p = Path(p) if p is not None else path()
    try:
        return validate(json.loads(p.read_text(encoding="utf-8")))
    except FileNotFoundError:
        # Undeployed development/test checkout only. Production directory
        # and explicit registry configuration must never silently reset.
        if p.parent.exists() or os.getenv("BIMA2_VESSEL_REGISTRY"):
            raise
        return initial()

def atomic_write(p, data, mode=0o640):
    p = Path(p)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix="."+p.name+".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            os.fchmod(f.fileno(), mode)
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

def active_rows(data=None):
    return {r["mmsi"]: r for r in (read_registry() if data is None else data)["vessels"] if r["active"]}

def all_mmsi(data=None):
    return {r["mmsi"] for r in (read_registry() if data is None else data)["vessels"]}

def update_registry(revision, requested, p=None):
    p = Path(p) if p is not None else path()
    with p.with_suffix(".lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old = read_registry(p)
        if revision != old["revision"]:
            raise RuntimeError("Pengaturan berubah. Muat ulang sebelum menyimpan.")
        existing = {r["mmsi"]: r for r in old["vessels"]}
        if not isinstance(requested, list) or len(requested) > 200:
            raise ValueError("Maksimum 200 kapal")
        now = utcnow()
        rows = []
        seen = set()
        for row in requested:
            m = row.get("mmsi")
            enabled = row.get("active")
            if not isinstance(m, str) or not re.fullmatch(r"[1-9][0-9]{8}", m) or type(enabled) is not bool or m in seen:
                raise ValueError("MMSI harus unik dan berisi 9 digit")
            seen.add(m)
            prior = existing.get(m)
            since = prior.get("enabled_since") if prior else None
            if enabled and (not prior or not prior["active"]):
                since = now
            rows.append({"mmsi": m, "active": enabled, "enabled_since": since})
        if not set(existing).issubset(seen):
            raise ValueError("Kapal terdaftar tidak boleh dihapus; nonaktifkan saja")
        result = validate({"revision": revision + 1, "updated_at": now, "vessels": rows})
        atomic_write(p, result)
        return result

def query_url(endpoint, selection, include_aliases=False):
    # Preserve other query parameters and replace all prior vesselList values.
    parts = urlsplit(endpoint)
    params = [(k,v) for k,v in parse_qsl(parts.query, keep_blank_values=True)
              if k != "vesselList" and not k.startswith("vesselList[")]
    selected = {str(m) for m in selection}
    # Preserve explicitly known provider alias; canonical identity remains unchanged.
    provider_ids = selected | ({a for a,m in ALIASES.items() if m in selected} if include_aliases else set())
    params += [("vesselList[]", m) for m in sorted(provider_ids)]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), ""))

def after_activation(row, timestamp):
    since = row.get("enabled_since")
    if since is None:
        return True
    try:
        return stamp(timestamp) >= stamp(since)
    except (ValueError, TypeError):
        return False

def poll_status_path():
    return path().with_name("poll_status.json")

def write_poll_status(data):
    p = poll_status_path()
    if p.parent.exists():
        # Poller runs as root; status contains only counters, canonical MMSI,
        # timestamps and error class, never URL, credentials or raw payload.
        previous=read_poll_status()
        data["last_seen"]={**previous.get("last_seen",{}), **data.get("vessels",{})}
        atomic_write(p, data, 0o644)

def read_poll_status():
    try:
        return json.loads(poll_status_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
