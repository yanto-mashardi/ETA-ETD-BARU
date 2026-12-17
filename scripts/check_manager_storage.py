"""Test actual state write access without modifying durable records or creating backups."""
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

def check(manager, ais):
    for directory in (manager, ais):
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".write-probe-") as probe:
            probe.write(b"probe")
            probe.flush()
            os.fsync(probe.fileno())
    with sqlite3.connect((manager / "auth.sqlite").as_uri()+"?mode=rw", uri=True, timeout=10) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            result=db.execute("UPDATE credential SET password_hash=password_hash WHERE id=1")
            if result.rowcount != 1:
                raise RuntimeError("Manager credential missing")
        finally:
            db.rollback()
    print("Manager and AIS storage write probes passed; credential unchanged")

if __name__=="__main__":
    check(Path(sys.argv[1]), Path(sys.argv[2]))
