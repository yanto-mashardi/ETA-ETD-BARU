# Manager password authentication
Production baseline: 8192c066a274ad5cd73b205b326006843129fa4c.

Manager uses one administrator password, minimum 12 characters, PBKDF2-HMAC-SHA256 (600,000 iterations, per-password random salt). Password and session digests are persisted in /var/lib/bima2-manager/auth.sqlite, accessible only by bima2next. Cookie is Secure, HttpOnly, SameSite=Strict, scoped to inspection APIs; sessions expire after 7 days when remembered or 12 hours otherwise, with server-side revocation on logout and password change. Rate limiting: five failed attempts per client and 30 globally per ten minutes. HTTPS is mandatory; no insecure fallback. The former administrator bearer token is no longer accepted by Manager APIs. CCTV device credentials, RTSP readers and YOLO publisher tokens are unchanged. Password changes revoke every session. Never enter a password in chat, shell arguments or Git.

Deploy only verified green main SHA:
```bash
cd /root/ETA-ETD-BARU
git switch main
git pull --ff-only origin main
bash scripts/deploy_manager_auth.sh --check <SHA>
bash scripts/deploy_manager_auth.sh <SHA>
```
If TLS terminates outside VPS, give the verified HTTPS dashboard origin as the second argument. Before running, confirm Manager opens through HTTPS in the browser. First deployment prompts twice for a new password in the terminal without echo; repeat deployments preserve the configured password. Only bima2-next restarts. No permanent code backup is created; failure restores baseline tracked files from Git. The credential DB is operational state, not a backup, and remains if deployment fails. Existing AIS data, archive timer, models, CCTV, YOLO and ON AIR are untouched.

If forgotten, reset locally with the same running Python:
```bash
pid=$(systemctl show bima2-next -p MainPID --value)
py=$(tr '\0' '\n' < "/proc/$pid/cmdline" | head -n1)
runuser -u bima2next -- "$py" /opt/BIMA2_NEXT/app/manager_auth.py reset
```
The old rotate_cctv_admin_token.sh script is obsolete for Manager login; do not run it. This is an authentication-only release. Do not rerun the historical AIS installer from this main branch.

## systemd storage permissions
With ProtectSystem=strict, ownership alone is insufficient. The deployment installs deploy/systemd/40-manager-storage.conf as an additive drop-in allowing writes only to /var/lib/bima2-manager and /var/lib/bima2-ais, preserving existing protection and write paths. An actual write probe runs in the service mount namespace using the service UID. The probe removes its temporary files and rolls back the SQLite transaction. It does not reset passwords, change the AIS selection, or create a backup. A conflicting existing drop-in is rejected.

For an already deployed instance reporting a readonly database, install the identical drop-in and restart only bima2-next. If the drop-in is already installed and login works, no repeat deployment or restart is necessary.
