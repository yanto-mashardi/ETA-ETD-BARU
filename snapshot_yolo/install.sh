#!/usr/bin/env bash
set -euo pipefail
[[ $(id -u) == 0 ]]
SOURCE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT=/opt/BIMA2_SNAPSHOT_YOLO
MODEL="${1:-$ROOT/model/yolo11n.onnx}"
test -s "$MODEL"
install -d "$ROOT/model" /var/lib/bima2-snapshot-yolo
install -m 644 "$SOURCE/worker.py" "$ROOT/worker.py"
install -m 644 "$SOURCE/sync_csv.py" "$ROOT/sync_csv.py"
install -m 644 "$SOURCE/requirements.txt" "$ROOT/requirements.txt"
if [[ ! -e "$ROOT/config.json" ]]; then
    install -m 640 "$SOURCE/config.example.json" "$ROOT/config.json"
fi
# Configure the existing snapshot archive root locally; no credentials in Git.
if [[ -n "${CCTV_DRIVE_FOLDER_ID:-}" ]]; then
    python3 - "$ROOT/config.json" <<'PYCODE'
import json, os, re, sys, tempfile
from pathlib import Path
path = Path(sys.argv[1])
folder_id = os.environ["CCTV_DRIVE_FOLDER_ID"]
if not re.fullmatch(r"[A-Za-z0-9_-]+", folder_id):
    raise ValueError("Invalid Google Drive folder ID")
cfg = json.loads(path.read_text())
cfg["snapshot_drive_folder_id"] = folder_id
fd, tmp = tempfile.mkstemp(dir=path.parent)
with os.fdopen(fd, "w") as f:
    json.dump(cfg, f, indent=2)
    f.write("\n")
os.chmod(tmp, 0o640)
os.replace(tmp, path)
PYCODE
fi
if [[ "$(realpath "$MODEL")" != "$ROOT/model/yolo11n.onnx" ]]; then
    install -m 644 "$MODEL" "$ROOT/model/yolo11n.onnx"
fi
python3 -m venv "$ROOT/venv"
"$ROOT/venv/bin/pip" install --only-binary=:all: -r "$ROOT/requirements.txt"
"$ROOT/venv/bin/python" - "$ROOT" <<'PYCODE'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from worker import Detector
import numpy as np
from PIL import Image
import io
d = Detector(Path(sys.argv[1]) / "model/yolo11n.onnx", .25, .45)
b=io.BytesIO()
Image.new("RGB",(640,640)).save(b,format="PNG")
print("Synthetic inference:", d.counts(b.getvalue()))
PYCODE
cat > /etc/systemd/system/bima2-snapshot-yolo.service <<'UNIT'
[Unit]
Description=BIMA2 CCTV snapshot YOLO11n CSV inference
After=network-online.target cctv-drive.service
[Service]
Type=simple
ExecStart=/opt/BIMA2_SNAPSHOT_YOLO/venv/bin/python /opt/BIMA2_SNAPSHOT_YOLO/worker.py /opt/BIMA2_SNAPSHOT_YOLO/config.json
Restart=on-failure
RestartSec=5
Nice=10
CPUQuota=65%
MemoryMax=650M
Environment=OMP_NUM_THREADS=1
Environment=OPENBLAS_NUM_THREADS=1
NoNewPrivileges=true
PrivateTmp=true
UMask=0077
[Install]
WantedBy=multi-user.target
UNIT
cat > /etc/systemd/system/bima2-snapshot-csv-sync.service <<'UNIT'
[Unit]
Description=Upload daily YOLO snapshot CSVs to Google Drive
After=network-online.target
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /opt/BIMA2_SNAPSHOT_YOLO/sync_csv.py /opt/BIMA2_SNAPSHOT_YOLO/config.json
TimeoutStartSec=240
Nice=10
NoNewPrivileges=true
PrivateTmp=true
UMask=0077
UNIT
cat > /etc/systemd/system/bima2-snapshot-csv-sync.timer <<'UNIT'
[Unit]
Description=Sync YOLO snapshot CSVs to Google Drive each minute
[Timer]
OnCalendar=*-*-* *:*:00
AccuracySec=1s
[Install]
WantedBy=timers.target
UNIT
cat > /etc/systemd/system/bima2-snapshot-cleanup.service <<'UNIT'
[Unit]
Description=Remove verified archived CCTV snapshots
After=network-online.target
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /opt/BIMA2_SNAPSHOT_YOLO/sync_csv.py /opt/BIMA2_SNAPSHOT_YOLO/config.json --cleanup-only
TimeoutStartSec=600
Nice=10
NoNewPrivileges=true
PrivateTmp=true
UMask=0077
UNIT
cat > /etc/systemd/system/bima2-snapshot-cleanup.timer <<'UNIT'
[Unit]
Description=Verify and remove archived CCTV snapshots
[Timer]
OnCalendar=*-*-* *:0/2:20
AccuracySec=1s
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable bima2-snapshot-yolo.service
systemctl restart bima2-snapshot-yolo.service
systemctl is-active bima2-snapshot-yolo.service
systemctl enable --now bima2-snapshot-csv-sync.timer
systemctl start --no-block bima2-snapshot-csv-sync.service
systemctl is-active bima2-snapshot-csv-sync.timer
systemctl enable --now bima2-snapshot-cleanup.timer
systemctl is-active bima2-snapshot-cleanup.timer
