#!/usr/bin/env bash
# Cumulative public dashboard and Manager UI release. No backup files.
set -euo pipefail
SRC=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
APP=/opt/BIMA2_NEXT/app
BASE=f7b3db79afa05c99feaebc98fd30fb0d6d669226
PREVIOUS=12049084afc5d8318c0e37380a66e0faf5fd10f5
DIALOG=39303c8ab55fdf6232fccdbb258bba72c33578fc
MODE=deploy
if [[ "${1:-}" == --check ]]; then MODE=check; shift; fi
EXPECTED="${1:?Pass exact green main SHA}"
[[ "$EXPECTED" =~ ^[0-9a-f]{40}$ && $(id -u) == 0 ]]
cd "$SRC"
[[ "$(git branch --show-current)" == main && "$(git rev-parse HEAD)" == "$EXPECTED" && "$(git rev-parse origin/main)" == "$EXPECTED" ]]
[[ -z "$(git status --porcelain --untracked-files=no)" ]]
git merge-base --is-ancestor "$BASE" "$EXPECTED"
systemctl is-active --quiet bima2-next
systemctl is-active --quiet bima2-ais
systemctl is-active --quiet bima2-ais-gdrive.timer
[[ "$(systemctl show bima2-next -p WorkingDirectory --value)" == "$APP" ]]
[[ "$(systemctl show bima2-next -p User --value)" == bima2next ]]
[[ "$(systemctl show bima2-next -p ProtectSystem --value)" == strict ]]
for d in /var/lib/bima2-manager /var/lib/bima2-ais /var/lib/bima2-cctv; do
  systemctl show bima2-next -p ReadWritePaths --value | tr ' ' '\n' | grep -Fxq "$d"
done
files=(cctv_manager.py cctv_manager.html public.html)
changed=()
declare -A previous_ref
for f in "${files[@]}"; do
  if cmp -s "$APP/$f" "$SRC/$f"; then continue; fi
  if cmp -s "$APP/$f" <(git show "$DIALOG:$f"); then previous_ref[$f]="$DIALOG"
  elif cmp -s "$APP/$f" <(git show "$PREVIOUS:$f"); then previous_ref[$f]="$PREVIOUS"
  elif cmp -s "$APP/$f" <(git show "$BASE:$f"); then previous_ref[$f]="$BASE"
  else echo "Production drift: $f"; exit 1; fi
  changed+=("$f")
done
pid=$(systemctl show bima2-next -p MainPID --value)
py=$(tr '\0' '\n' < "/proc/$pid/cmdline" | head -n1)
[[ "$py" == /* && -x "$py" ]]
nsenter --target "$pid" --mount -- setpriv --reuid=bima2next --regid=bima2next --init-groups -- "$py" - /var/lib/bima2-manager /var/lib/bima2-ais < "$SRC/scripts/check_manager_storage.py"
echo "Preflight passed for $EXPECTED"
[[ "$MODE" == deploy ]] || exit 0
if [[ "${#changed[@]}" == 0 ]]; then echo "Already deployed; no restart needed"; exit 0; fi
exec 9>/run/lock/bima2-manager-auth-deploy.lock
flock -n 9
rollback(){
 local code=$?
 trap - ERR
 echo "Deployment failed; restoring previous tracked code from Git" >&2
 for f in "${changed[@]}"; do
   git show "${previous_ref[$f]}:$f" > "$APP/$f.new"
   chmod 0644 "$APP/$f.new"; mv -f "$APP/$f.new" "$APP/$f"
 done
 if [[ "$restart_needed" == 1 ]]; then systemctl restart bima2-next || true; fi
 exit "$code"
}
restart_needed=0
for f in "${changed[@]}"; do [[ "$f" != *.py ]] || restart_needed=1; done
trap rollback ERR
for f in "${changed[@]}"; do
 install -m 0644 "$SRC/$f" "$APP/$f.new"
 mv -f "$APP/$f.new" "$APP/$f"
done
if [[ "$restart_needed" == 1 ]]; then systemctl restart bima2-next; fi
for i in $(seq 1 45); do
 if curl -fsS --max-time 3 http://127.0.0.1:8766/api/status >/dev/null 2>&1; then break; fi
 [[ "$i" != 45 ]] || false
 sleep 2
done
# Actual relay read under production service user and namespace, no credentials printed.
pid=$(systemctl show bima2-next -p MainPID --value)
nsenter --target "$pid" --mount -- setpriv --reuid=bima2next --regid=bima2next --init-groups -- "$py" - "$APP" <<'PY'
import sys
sys.path.insert(0,sys.argv[1])
import cctv_manager as cm
cfg=cm.read(cm.CONFIG);meta=cm.read(cm.META)
for port in cm.PORTS:
    row=cm.view(port,cfg,meta)
    assert row["port"]==port
    print("CCTV relay read OK:",port)
PY
for route in auth/session vessels cctv yolo; do
 [[ "$(curl -sS --max-time 5 -H 'X-Forwarded-Proto: https' -o /dev/null -w '%{http_code}' "http://127.0.0.1:8766/api/inspection/$route")" == 401 ]]
done
page=$(curl -fsS --max-time 5 http://127.0.0.1:8766/inspection/manager)
[[ "$page" == *'id="passwordDialog"'* ]]
for route in bengkalis pakning; do
 page=$(curl -fsS --max-time 5 "http://127.0.0.1:8766/$route")
 [[ "$page" == *'id="moreInfo"'* && "$page" == *'id="insetToggle"'* ]]
done
systemctl is-active --quiet bima2-next
systemctl is-active --quiet bima2-ais
systemctl is-active --quiet bima2-ais-gdrive.timer
trap - ERR
echo "DEPLOYED $EXPECTED (Public dashboard + Manager UI; no local code backup)"
