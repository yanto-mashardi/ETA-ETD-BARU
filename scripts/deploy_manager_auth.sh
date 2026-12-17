#!/usr/bin/env bash
# No code backup directory. Restore exact verified Git baseline on failure.
# Do not touch the AIS collector, model release, archives, CCTV or YOLO publishers.
set -euo pipefail
umask 027
SRC=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
APP=/opt/BIMA2_NEXT/app
STATE=/var/lib/bima2-manager
REG=/var/lib/bima2-ais
DROP=/etc/systemd/system/bima2-next.service.d/40-manager-storage.conf
DROP_SOURCE="$SRC/deploy/systemd/40-manager-storage.conf"
BASE=8192c066a274ad5cd73b205b326006843129fa4c
MODE=deploy
if [[ "${1:-}" == --check ]]; then MODE=check; shift; fi
EXPECTED="${1:?Pass verified main SHA}"
[[ "$EXPECTED" =~ ^[0-9a-f]{40}$ ]]
[[ "$(id -u)" == 0 ]]
cd "$SRC"
[[ "$(git branch --show-current)" == main ]]
[[ "$(git rev-parse HEAD)" == "$EXPECTED" ]]
[[ "$(git rev-parse origin/main)" == "$EXPECTED" ]]
[[ -z "$(git status --porcelain --untracked-files=no)" ]]
git merge-base --is-ancestor "$BASE" "$EXPECTED"
systemctl is-active --quiet bima2-next
systemctl is-active --quiet bima2-ais
systemctl is-active --quiet bima2-ais-gdrive.timer
[[ "$(systemctl show bima2-next -p WorkingDirectory --value)" == "$APP" ]]
[[ "$(systemctl show bima2-next -p User --value)" == bima2next ]]
# HTTPS is a hard requirement. Confirm TLS is served locally OR verify an
# externally terminated HTTPS URL explicitly as the second argument.
if [[ -n "${2:-}" ]]; then
  [[ "$2" == https://* && "$2" != *"@"* ]]
  curl -fsS --max-time 15 -o /dev/null "${2%/}/inspection/manager"
else
  if ! ss -H -ltn 'sport = :443' | grep -q .; then
    echo "HTTPS not detected. Provide the verified HTTPS dashboard origin as second argument."
    exit 1
  fi
fi
files=(app.py cctv_manager.py cctv_manager.html vessel_manager.py manager_auth.py)
prior=()
for i in "${!files[@]}"; do
 f="${files[$i]}"
 test -f "$SRC/$f"
 if [[ -f "$APP/$f" ]] && cmp -s "$APP/$f" "$SRC/$f"; then
   prior+=(current)
 elif git cat-file -e "$BASE:$f" 2>/dev/null && cmp -s "$APP/$f" <(git show "$BASE:$f"); then
   prior+=(baseline)
 elif ! git cat-file -e "$BASE:$f" 2>/dev/null && [[ ! -e "$APP/$f" ]]; then
   prior+=(absent)
 else
   echo "Production drift: $f; stop deployment"; exit 1
 fi
done
test -d "$REG"
test -f "$DROP_SOURCE"
if [[ -e "$DROP" ]] && ! cmp -s "$DROP" "$DROP_SOURCE"; then
  echo "Unmanaged systemd drop-in: $DROP; stop deployment"; exit 1
fi
command -v nsenter >/dev/null
command -v setpriv >/dev/null
echo "Preflight passed for $EXPECTED (HTTPS required)"
[[ "$MODE" == deploy ]] || exit 0
exec 9>/run/lock/bima2-manager-auth-deploy.lock
flock -n 9
created_drop=0
rollback(){
 code=$?
 trap - ERR
 echo "Deploy failed; restoring code from Git, no VPS backup created" >&2
 for i in "${!files[@]}"; do
   f="${files[$i]}"
   case "${prior[$i]}" in
     baseline) git show "$BASE:$f" > "$APP/$f.new"; chmod 0644 "$APP/$f.new"; mv -f "$APP/$f.new" "$APP/$f";;
     absent) rm -f "$APP/$f";;
   esac
 done
 if [[ "$created_drop" == 1 ]]; then rm -f "$DROP"; systemctl daemon-reload || true; fi
 systemctl restart bima2-next || true
 exit "$code"
}
trap rollback ERR
install -d -o bima2next -g bima2next -m 0700 "$STATE"
# Install authentication module first to initialize the password locally.
install -m 0644 "$SRC/manager_auth.py" "$APP/manager_auth.py.new"
mv -f "$APP/manager_auth.py.new" "$APP/manager_auth.py"
# CLI needs FastAPI/pydantic installed, use the same Python as running app.
pid=$(systemctl show bima2-next -p MainPID --value)
py=$(tr '\0' '\n' < "/proc/$pid/cmdline" | head -n1)
[[ "$py" == /* && -x "$py" ]]
if ! runuser -u bima2next -- "$py" "$APP/manager_auth.py" check >/dev/null 2>&1; then
  [[ -t 0 ]] || { echo "Run interactively to set password"; false; }
  runuser -u bima2next -- "$py" "$APP/manager_auth.py" init
fi
runuser -u bima2next -- "$py" "$APP/manager_auth.py" check
for f in "${files[@]}"; do
 install -m 0644 "$SRC/$f" "$APP/$f.new"
 mv -f "$APP/$f.new" "$APP/$f"
done
if [[ ! -e "$DROP" ]]; then
 install -d -m 0755 "$(dirname "$DROP")"
 created_drop=1
 install -m 0644 "$DROP_SOURCE" "$DROP"
fi
systemctl daemon-reload
systemctl restart bima2-next
for i in $(seq 1 45); do
 if curl -fsS --max-time 3 http://127.0.0.1:8766/api/status >/dev/null 2>&1; then break; fi
 [[ "$i" != 45 ]] || false
 sleep 2
done
pid=$(systemctl show bima2-next -p MainPID --value)
[[ "$pid" =~ ^[1-9][0-9]*$ ]]
# Run the write probe under the actual service mount namespace and UID.
# Pass source via stdin: the service cannot traverse the root checkout.
nsenter --target "$pid" --mount -- setpriv --reuid=bima2next --regid=bima2next --init-groups -- "$py" - "$STATE" "$REG" < "$SRC/scripts/check_manager_storage.py"
for route in auth/session vessels cctv yolo; do
 [[ "$(curl -sS -H 'X-Forwarded-Proto: https' -o /dev/null -w '%{http_code}' "http://127.0.0.1:8766/api/inspection/$route")" == 401 ]]
done
curl -fsS http://127.0.0.1:8766/inspection/manager | grep -q 'Password administrator'
systemctl is-active --quiet bima2-next
systemctl is-active --quiet bima2-ais
systemctl is-active --quiet bima2-ais-gdrive.timer
trap - ERR
echo "DEPLOYED $EXPECTED (Git rollback; no local code backup)"
