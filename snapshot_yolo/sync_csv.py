"""Upload daily snapshot CSVs independently of the inference worker."""
import json
import logging
import subprocess
import sys
from pathlib import Path


def sync(cfg):
    remote = cfg.get("drive_remote")
    if not remote:
        return 0
    failed = False
    for port in cfg["sources"]:
        source = Path(cfg["output"]) / port
        if not source.is_dir() or not any(source.glob("*.csv")):
            continue
        try:
            subprocess.run(
                ["rclone", "copy", str(source), remote.rstrip("/") + "/" + port,
                 "--include", "*.csv", "--transfers", "1", "--checkers", "1",
                 "--retries", "1", "--timeout", "30s", "-v"],
                check=True, timeout=55,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logging.error("CSV sync failed for %s: %s; retry next minute", port, type(exc).__name__)
            failed = True
    return int(failed)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    sys.exit(sync(json.loads(Path(sys.argv[1]).read_text())))
