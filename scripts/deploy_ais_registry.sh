#!/usr/bin/env bash
# Install only AIS registry and matching dashboard/engine code. Never deploy models,
# data, archives, CCTV/YOLO, nginx, or ON AIR configuration.
set -euo pipefail
# This migration is superseded; replay only from the exact AIS release checkout.
echo 'AIS migration already superseded. Use the release-specific deployment instructions; do not rerun this installer on current main.' >&2
exit 1
umask 027
SRC=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
APP=/opt/BIMA2_NEXT/app
LEGACY=/opt/JAES_SIMULASI_BIMA2/scripts/data_source/ais
REG=/var/lib/bima2-ais
BASE=42a091aebae553636ca1416f522c15b0d511d64a
MODE=deploy
if [[ "${1:-}" == --check ]]; then MODE=check; shift; fi
EXPECTED="${1:?Pass exact verified main SHA}"
[[ "$EXPECTED" =~ ^[0-9a-f]{40}$ ]]
[[ "$(id -u)" == 0 ]]
cd "$SRC"
[[ "$(git branch --show-current)" == main ]]
[[ "$(git rev-parse HEAD)" == "$EXPECTED" ]]
[[ "$(git rev-parse origin/main)" == "$EXPECTED" ]]
[[ -z "$(git status --porcelain --untracked-files=no)" ]]
git merge-base --is-ancestor "$BASE" "$EXPECTED"
systemctl is-active --quiet bima2-ais
systemctl is-active --quiet bima2-next
systemctl is-active --quiet bima2-ais-gdrive.timer
[[ "$(systemctl show bima2-next -p WorkingDirectory --value)" == "$APP" ]]
[[ "$(systemctl show bima2-ais -p WorkingDirectory --value)" == /opt/JAES_SIMULASI_BIMA2 ]]
[[ "$(systemctl show bima2-next -p User --value)" == bima2next ]]
[[ "$(systemctl show bima2-next -p Group --value)" == bima2next ]]
test -d "$APP"; test -d "$LEGACY"
sources=(app.py live.py events.py live_events.py trajectories.py dashboard.html cctv_manager.html vessel_manager.py vessel_registry.py legacy/ais/poll_ais_api_realtime.py legacy/ais/vessel_registry.py)
targets=()
for f in "${sources[@]}"; do
 if [[ "$f" == legacy/ais/* ]]; then targets+=("$LEGACY/${f##*/}"); else targets+=("$APP/$f"); fi
done
for i in "${!sources[@]}"; do
 f="${sources[$i]}"; dst="${targets[$i]}"
 test -f "$SRC/$f"
 if git cat-file -e "$BASE:$f" 2>/dev/null; then
   if ! cmp -s "$dst" <(git show "$BASE:$f") && ! cmp -s "$dst" "$SRC/$f"; then
     echo "Production drift: $dst"; exit 1
   fi
 elif [[ -e "$dst" ]] && ! cmp -s "$dst" "$SRC/$f"; then
   echo "Unmanaged file: $dst"; exit 1
 fi
done
cmp "$SRC/vessel_registry.py" "$SRC/legacy/ais/vessel_registry.py"
# Validate the existing five-vessel selection and API using the running legacy
# process environment; do not expose secrets or modify any realtime/history file.
pid=$(systemctl show bima2-ais -p MainPID --value)
py=$(tr '\0' '\n' < "/proc/$pid/cmdline" | head -n1)
[[ "$py" == /* ]] && [[ -x "$py" ]]
PYTHONPATH="$SRC" "$py" - "$pid" "$REG" <<'PY'
import json,os,sys,yaml
from pathlib import Path
import requests
import vessel_registry as vr
cfg=yaml.safe_load(Path("/opt/JAES_SIMULASI_BIMA2/config/project_config.yaml").read_text())
ais=cfg["ais"];api=ais["api"]
env=dict(x.decode().split("=",1) for x in Path("/proc/"+sys.argv[1]+"/environ").read_bytes().split(b"\0") if b"=" in x)
assert {str(x) for x in ais["vessel_filter"]["mmsi_whitelist"]}==set(vr.INITIAL),"Legacy MMSI configuration differs; reconcile before deployment"
p=Path(sys.argv[2])/"vessels.json"
reg=vr.read_registry(p) if p.exists() else vr.initial()
selected=vr.active_rows(reg)
if selected:
    endpoint=str(api.get("endpoint") or env.get(api.get("endpoint_env","AIS_API_URL"),"")).strip()
    assert endpoint.startswith("https://"),"Missing HTTPS AIS endpoint"
    headers={"Accept":"application/json"}
    token=env.get(api.get("api_key_env","AIS_API_KEY"),"")
    if token:headers[api.get("auth_header","Authorization")]=(api.get("auth_scheme","Bearer")+" "+token).strip()
    try:
        response=requests.get(vr.query_url(endpoint,selected,env.get("BIMA2_AIS_QUERY_PROVIDER_ALIASES")=="1"),headers=headers,timeout=20)
        response.raise_for_status()
        payload=response.json()
    except Exception as exc:raise SystemExit("Provider preflight failed: "+type(exc).__name__)
    if isinstance(payload,dict):
        payload=next((payload[k] for k in ("data","results","ships","vessels","items") if isinstance(payload.get(k),list)),[payload])
    assert isinstance(payload,list),"Invalid provider response"
    found={vr.ALIASES.get(str(v.get("mmsi")),str(v.get("mmsi"))) for v in payload if isinstance(v,dict) and v.get("lat") is not None and v.get("lon") is not None}
    assert found & set(selected),"No selected vessel returned by provider; deployment stopped"
    print("Provider preflight: selected vessels returned =",len(found & set(selected)))
else: print("Provider preflight: monitoring paused")
PY
echo "Preflight passed for $EXPECTED"
[[ "$MODE" == deploy ]] || exit 0
exec 9>/run/lock/bima2-ais-registry-deploy.lock
flock -n 9
BACK=$(mktemp -d /opt/BIMA2_NEXT/backup_ais_registry.XXXXXX)
for i in "${!sources[@]}"; do
 if [[ -e "${targets[$i]}" ]]; then cp -a "${targets[$i]}" "$BACK/$i"; fi
done
created_registry=0
rollback(){
 local code=$?
 trap - ERR
 echo "Deployment failed; restoring code from $BACK" >&2
 for i in "${!sources[@]}"; do
   if [[ -e "$BACK/$i" ]]; then cp -a "$BACK/$i" "${targets[$i]}"; else rm -f "${targets[$i]}"; fi
 done
 # Do not delete registry or any data generated during rollout.
 systemctl restart bima2-ais || true
 systemctl restart bima2-next || true
 exit "$code"
}
trap rollback ERR
install -d -o bima2next -g bima2next -m 2750 "$REG"
if [[ ! -e "$REG/vessels.json" ]]; then
  PYTHONPATH="$SRC" python3 -c 'import vessel_registry as v; v.atomic_write(v.path(),v.initial())'
  chown bima2next:bima2next "$REG/vessels.json"
fi
runuser -u bima2next -- env PYTHONPATH="$SRC" python3 -c 'import vessel_registry as v; v.read_registry()' 2>/dev/null || {
  # /root checkout is not traversable by service user; verify file separately.
  runuser -u bima2next -- test -r "$REG/vessels.json"
  runuser -u bima2next -- test -w "$REG"
}
for i in "${!sources[@]}"; do
 dst="${targets[$i]}"
 install -m 0644 "$SRC/${sources[$i]}" "$dst.new"
 mv -f "$dst.new" "$dst"
done
runuser -u bima2next -- env PYTHONPATH="$APP" python3 -c 'import vessel_registry as v; v.read_registry()'
systemctl restart bima2-ais
systemctl restart bima2-next
for i in $(seq 1 30); do
 if curl -fsS --max-time 3 http://127.0.0.1:8766/api/status >/dev/null && \
   PYTHONPATH="$APP" python3 -c 'import vessel_registry as v, datetime as d; r=v.read_registry(); s=v.read_poll_status(); assert r["revision"]==s["revision"]; assert 0 <= (d.datetime.now(d.timezone.utc)-v.stamp(s["updated_at"])).total_seconds()<40; assert s["status"]=="PAUSED" if not v.active_rows(r) else s["status"]=="OK" and s.get("received_count",0)>0' 2>/dev/null; then
    break
 fi
 if [[ "$i" == 30 ]]; then false; fi
 sleep 2
done
systemctl is-active --quiet bima2-ais
systemctl is-active --quiet bima2-next
systemctl is-active --quiet bima2-ais-gdrive.timer
# Anonymous management access must remain blocked.
[[ "$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8766/api/inspection/vessels)" == 401 ]]
trap - ERR
echo "DEPLOYED $EXPECTED; backup $BACK"
