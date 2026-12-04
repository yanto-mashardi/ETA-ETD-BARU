import csv
import hashlib
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import sync_csv


class SnapshotRetention(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.source = root / "incoming"
        self.source.mkdir()
        self.output = root / "output" / "bengkalis"
        self.output.mkdir(parents=True)
        self.csv_file = self.output / "2026-12-04.csv"
        self.cfg = {"sources": {"bengkalis": str(self.source)}, "output": str(self.output.parent),
                    "drive_remote": "aisdrive:csv", "snapshot_drive_folder_id": "archive"}
        self.data = b"fixture image"

    def photo(self, name):
        path = self.source / name
        path.write_bytes(self.data)
        os.utime(path, (time.time()-60, time.time()-60))
        return path

    def write_rows(self, names):
        with self.csv_file.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=["port", "snapshot_path", "sha256"])
            writer.writeheader()
            for name in names:
                writer.writerow({"port": "bengkalis", "snapshot_path": name,
                                 "sha256": hashlib.sha256(self.data).hexdigest()})

    def test_only_matching_unique_archived_snapshot_is_removed(self):
        names = ["valid.jpg", "missing.jpg", "wrong.jpg", "duplicate.jpg", "changed.jpg", "not_processed.jpg"]
        paths = {name: self.photo(name) for name in names}
        self.write_rows(names[:-1])
        paths["changed.jpg"].write_bytes(b"changed")
        os.utime(paths["changed.jpg"], (time.time()-60, time.time()-60))
        proof = (len(self.data), hashlib.md5(self.data).hexdigest())
        remote = {"valid.jpg": [proof], "wrong.jpg": [(len(self.data), "wrong")],
                  "duplicate.jpg": [proof, proof], "changed.jpg": [proof]}
        with patch("sync_csv.remote_images", return_value=remote):
            self.assertEqual(sync_csv.cleanup_uploaded(self.cfg, "bengkalis", [self.csv_file]), 1)
        self.assertFalse(paths["valid.jpg"].exists())
        self.assertTrue(all(paths[name].exists() for name in names[1:]))

    def test_csv_upload_failure_preserves_snapshot(self):
        path = self.photo("valid.jpg")
        self.write_rows([path.name])
        with patch("sync_csv.subprocess.run", side_effect=subprocess.CalledProcessError(1, "rclone")):
            self.assertEqual(sync_csv.sync(self.cfg), 1)
        self.assertTrue(path.exists())
        proof = (len(self.data), hashlib.md5(self.data).hexdigest())
        with patch("sync_csv.remote_images", return_value={path.name: [proof]}):
            self.assertEqual(sync_csv.cleanup(self.cfg), 0)
        self.assertTrue(path.exists())

    def test_successful_sync_uses_staged_csv(self):
        path = self.photo("valid.jpg")
        self.write_rows([path.name])
        proof = (len(self.data), hashlib.md5(self.data).hexdigest())
        def upload(command, **kwargs):
            staged = Path(command[2])
            self.assertNotEqual(staged, self.output)
            self.assertEqual((staged / self.csv_file.name).read_bytes(), self.csv_file.read_bytes())
            self.assertIn("--checksum", command)
        with patch("sync_csv.subprocess.run", side_effect=upload), patch("sync_csv.remote_images", return_value={path.name: [proof]}):
            self.assertEqual(sync_csv.sync(self.cfg), 0)
        self.assertTrue(path.exists())
        with patch("sync_csv.remote_images", return_value={path.name: [proof]}):
            self.assertEqual(sync_csv.cleanup(self.cfg), 0)
        self.assertFalse(path.exists())
        self.assertTrue(self.csv_file.exists())

    def test_remote_listing_failure_keeps_image(self):
        path = self.photo("valid.jpg")
        self.write_rows([path.name])
        with patch("sync_csv.remote_images", side_effect=subprocess.TimeoutExpired("rclone", 30)):
            self.assertEqual(sync_csv.cleanup_uploaded(self.cfg, "bengkalis", [self.csv_file]), 0)
        self.assertTrue(path.exists())


if __name__ == "__main__":
    unittest.main()
