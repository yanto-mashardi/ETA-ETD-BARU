"""CPU snapshot detection, one immutable observation per image version."""
import csv
import hashlib
import io
import json
import logging
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import onnxruntime as ort
from PIL import Image

WIB = ZoneInfo("Asia/Jakarta")
FIELDS = "snapshot_id port snapshot_path sha256 image_time_wib processed_time_wib jumlah_motor jumlah_mobil inference_ms model_sha256 confidence iou image_size".split()
CLASSES = (2, 3)


def digest(data):
    return hashlib.sha256(data).hexdigest()


class Detector:
    def __init__(self, model, confidence, iou):
        self.model_sha = digest(model.read_bytes())
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        self.session = ort.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])
        inp = self.session.get_inputs()[0]
        self.input = inp.name
        if inp.shape != [1, 3, 640, 640] or inp.type != "tensor(float)":
            raise ValueError("Expected static YOLO11n float32 ONNX input 1x3x640x640")
        self.confidence = confidence
        self.iou = iou

    def counts(self, data):
        with Image.open(io.BytesIO(data)) as image:
            image = image.convert("RGB")
            w, h = image.size
            scale = min(640 / w, 640 / h)
            nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
            canvas = Image.new("RGB", (640, 640), (114, 114, 114))
            canvas.paste(image.resize((nw, nh), Image.Resampling.BILINEAR), ((640-nw)//2, (640-nh)//2))
        x = np.asarray(canvas, dtype=np.float32).transpose(2, 0, 1)[None] / 255
        output = self.session.run(None, {self.input: x})[0]
        if output.shape != (1, 84, 8400):
            raise ValueError(f"Unexpected raw COCO output shape {output.shape}")
        rows = output[0].T
        scores = rows[:, 4:]
        labels = scores.argmax(axis=1)
        confidence = scores.max(axis=1)
        counts = {}
        for cls in CLASSES:
            selected = (labels == cls) & (confidence >= self.confidence)
            boxes = rows[selected, :4].copy()
            conf = confidence[selected]
            boxes[:, :2] -= boxes[:, 2:] / 2
            boxes[:, 2:] += boxes[:, :2]
            counts[cls] = nms_count(boxes, conf, self.iou)
        return counts[3], counts[2]


def nms_count(boxes, scores, threshold):
    order = np.argsort(scores)[::-1]
    areas = np.maximum(0, boxes[:, 2]-boxes[:, 0]) * np.maximum(0, boxes[:, 3]-boxes[:, 1])
    count = 0
    while len(order):
        first, rest = order[0], order[1:]
        count += 1
        if not len(rest):
            break
        lower = np.maximum(boxes[first, :2], boxes[rest, :2])
        upper = np.minimum(boxes[first, 2:], boxes[rest, 2:])
        overlap = np.maximum(0, upper-lower).prod(axis=1)
        union = areas[first] + areas[rest] - overlap
        iou = np.divide(overlap, union, out=np.zeros_like(overlap), where=union > 0)
        order = rest[iou <= threshold]
    return count


def publish(db, output, port, day):
    target = output / port / (day + ".csv")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=target.parent, prefix=".csv-")
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=FIELDS)
            writer.writeheader()
            for row in db.execute("SELECT payload FROM observations WHERE port=? AND day=? ORDER BY image_time, id", (port, day)):
                writer.writerow(json.loads(row[0]))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def scan(db, cfg, detector):
    output = Path(cfg["output"])
    for port, folder in cfg["sources"].items():
        root = Path(folder)
        for path in sorted(root.rglob("*")):
            try:
                relative = path.relative_to(root).as_posix()
                if path.is_symlink() or relative.split("/")[0] == "alarm" or path.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
                    continue
                stat = path.stat()
                if not path.is_file() or time.time()-stat.st_mtime < cfg["stable_seconds"]:
                    continue
                version = (stat.st_size, stat.st_mtime_ns)
                previous = db.execute("SELECT size, mtime FROM files WHERE port=? AND path=?", (port, relative)).fetchone()
                if previous == version:
                    continue
                data = path.read_bytes()
                latest = path.stat()
                if version != (latest.st_size, latest.st_mtime_ns):
                    continue
                if path.suffix.lower() in {".jpg", ".jpeg"} and not data.endswith(b"\xff\xd9"):
                    continue
                sha = digest(data)
                sid = digest((port+"\0"+relative+"\0"+sha).encode())
                image_time = datetime.fromtimestamp(stat.st_mtime, WIB)
                day = image_time.date().isoformat()
                old = db.execute("SELECT day FROM observations WHERE id=?", (sid,)).fetchone()
                if not old:
                    start = time.monotonic()
                    motors, cars = detector.counts(data)
                    row = dict(snapshot_id=sid, port=port, snapshot_path=relative, sha256=sha,
                               image_time_wib=image_time.isoformat(), processed_time_wib=datetime.now(WIB).isoformat(),
                               jumlah_motor=motors, jumlah_mobil=cars, inference_ms=round((time.monotonic()-start)*1000),
                               model_sha256=detector.model_sha, confidence=detector.confidence,
                               iou=detector.iou, image_size=640)
                    with db:
                        db.execute("INSERT INTO observations VALUES (?,?,?,?,?)", (sid, port, day, image_time.isoformat(), json.dumps(row)))
                    publish(db, output, port, day)
                    logging.info("Processed %s %s motor=%s car=%s", port, relative, motors, cars)
                else:
                    publish(db, output, port, old[0])
                with db:
                    db.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?)", (port, relative, *version))
            except (OSError, ValueError) as exc:
                logging.warning("Pending %s: %s", path.name, type(exc).__name__)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = json.loads(Path(sys.argv[1]).read_text())
    detector = Detector(Path(cfg["model"]), cfg["confidence"], cfg["iou"])
    output = Path(cfg["output"])
    output.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(output / "observations.sqlite3") as db:
        db.execute("CREATE TABLE IF NOT EXISTS observations(id TEXT PRIMARY KEY,port TEXT,day TEXT,image_time TEXT,payload TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS files(port TEXT,path TEXT,size INTEGER,mtime INTEGER,PRIMARY KEY(port,path))")
        for port, day in db.execute("SELECT DISTINCT port,day FROM observations").fetchall():
            publish(db, output, port, day)
        next_upload = 0
        while True:
            scan(db, cfg, detector)
            if cfg.get("drive_remote") and time.monotonic() >= next_upload:
                next_upload = time.monotonic() + cfg["upload_seconds"]
                try:
                    subprocess.run(["rclone", "copy", str(output), cfg["drive_remote"],
                                    "--include", "*/*.csv", "--transfers", "1", "--checkers", "1",
                                    "--retries", "1", "--timeout", "30s"], check=True, timeout=90)
                except (OSError, subprocess.SubprocessError):
                    logging.warning("CSV Drive sync failed; local CSV retained")
            time.sleep(cfg["poll_seconds"])


if __name__ == "__main__":
    main()
