"""Upload immutable daily CSV versions, then remove fully archived snapshots."""
import csv
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path, PurePosixPath


def version(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def remote_images(folder_id, port, parent):
    remote = "aisdrive:" + port.upper()
    if parent != ".":
        remote += "/" + parent
    result = subprocess.run(
        ["rclone", "lsjson", remote, "--files-only", "--hash",
         "--drive-root-folder-id", folder_id, "--retries", "1", "--timeout", "60s"],
        check=True, capture_output=True, text=True, timeout=150,
    )
    by_name = defaultdict(list)
    for item in json.loads(result.stdout):
        md5 = next((str(v).lower() for k, v in item.get("Hashes", {}).items() if k.lower() == "md5"), "")
        by_name[item["Name"]].append((item["Size"], md5))
    return by_name


def cleanup_uploaded(cfg, port, synced_csvs):
    folder_id = cfg.get("snapshot_drive_folder_id")
    if not folder_id:
        return 0
    root = Path(cfg["sources"][port]).resolve()
    pending = defaultdict(list)
    for file in synced_csvs:
        with file.open(newline="", encoding="utf-8") as stream:
            for row in csv.DictReader(stream):
                if row["port"] != port:
                    continue
                relative = PurePosixPath(row["snapshot_path"])
                if relative.is_absolute() or ".." in relative.parts or relative.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
                    continue
                path = root.joinpath(*relative.parts)
                try:
                    if path.resolve() != path or not path.is_file():
                        continue
                    before = path.stat()
                    if time.time()-before.st_mtime < 10:
                        continue
                    data = path.read_bytes()
                    if hashlib.sha256(data).hexdigest() != row["sha256"] or version(path.stat()) != version(before):
                        continue
                    pending[str(relative.parent)].append((path, version(before), hashlib.md5(data).hexdigest()))
                except OSError:
                    continue
    removed = 0
    for parent, candidates in pending.items():
        try:
            archived = remote_images(folder_id, port, parent)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            logging.warning("Snapshot verification pending for %s/%s: %s", port, parent, type(exc).__name__)
            continue
        for path, original, md5 in candidates:
            # A unique remote object must have exactly the same size and checksum.
            if archived.get(path.name) != [(original[2], md5)]:
                continue
            try:
                if path.resolve() == path and version(path.stat()) == original:
                    path.unlink()
                    removed += 1
            except OSError:
                continue
    if removed:
        logging.info("Removed %s verified local snapshots for %s", removed, port)
    return removed


def receipt_folder(cfg, port):
    return Path(cfg["output"]) / "synced_csv" / port


def store_verified_csv(cfg, port, staged):
    folder = receipt_folder(cfg, port)
    folder.mkdir(parents=True, exist_ok=True)
    for file in staged.glob("*.csv"):
        fd, temporary = tempfile.mkstemp(dir=folder, prefix=".csv-")
        try:
            with os.fdopen(fd, "wb") as dest, file.open("rb") as source:
                shutil.copyfileobj(source, dest)
                dest.flush()
                os.fsync(dest.fileno())
            os.replace(temporary, folder / file.name)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def cleanup(cfg):
    if not cfg.get("snapshot_drive_folder_id"):
        return 0
    total = 0
    for port in cfg["sources"]:
        total += cleanup_uploaded(cfg, port, sorted(receipt_folder(cfg, port).glob("*.csv")))
    logging.info("Verified snapshot cleanup completed: %s removed", total)
    return 0


def sync(cfg):
    remote = cfg.get("drive_remote")
    if not remote:
        return 0
    failed = False
    for port in cfg["sources"]:
        source = Path(cfg["output"]) / port
        files = sorted(source.glob("*.csv"))
        if not files:
            continue
        # The worker replaces CSV atomically. Upload a fixed version so cleanup can
        # rely on the exact rows sent to Drive even while new images arrive.
        with tempfile.TemporaryDirectory(prefix="snapshot-csv-") as directory:
            staged = Path(directory)
            try:
                for file in files:
                    shutil.copy2(file, staged / file.name)
                subprocess.run(
                    ["rclone", "copy", str(staged), remote.rstrip("/") + "/" + port,
                     "--include", "*.csv", "--checksum", "--transfers", "1", "--checkers", "1",
                     "--retries", "1", "--timeout", "30s", "-v"],
                    check=True, timeout=90,
                )
                store_verified_csv(cfg, port, staged)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                logging.error("CSV sync/cleanup failed for %s: %s; retry next minute", port, type(exc).__name__)
                failed = True
    return int(failed)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    cfg = json.loads(Path(sys.argv[1]).read_text())
    sys.exit(cleanup(cfg) if "--cleanup-only" in sys.argv[2:] else sync(cfg))
