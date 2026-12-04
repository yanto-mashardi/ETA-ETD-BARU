import threading
import unittest
from collections import Counter
from copy import deepcopy

from events import TrackerState, dt, same_wib_day
from evaluation import WIB, publish, trip_key
from live import Live

MMSI = "525100240"
NOW = dt("2026-12-04T17:00:01Z")  # 5 December, 00:00:01 WIB
YESTERDAY = "2026-12-04T16:59:59Z"
TODAY = "2026-12-04T17:00:00Z"


def fixture(stamp, source=None):
    p = {"mmsi": MMSI, "ts": stamp, "source_fix_utc": source or stamp,
         "latitude": 1.432478, "longitude": 102.174012, "sog": 6.2,
         "candidate": False, "port": "BENGKALIS", "berth": "BKL-01", "distance": 2.0}
    q = {"D0_utc": "2026-12-04T16:30:00Z", "origin_port": "BENGKALIS",
         "destination_port": "PAKNING"}
    key = trip_key(MMSI, q)
    row = dict(q, mmsi=MMSI, trip_id=key, status="SAILING", last_fix_utc=stamp,
               eta_corrected="2026-12-04T17:20:00Z", etd_early="2026-12-04T17:50:00Z")
    state = {"vessels": {MMSI: {"last": p, "stop": None, "status": "SAILING",
                                 "voyage": q, "predictions": {}, "shipname": "PERMATA"}},
             "cycles": [], "trip_monitor": {key: row}}
    worker = Live.__new__(Live)
    worker.lock = threading.RLock()
    worker.tracker = TrackerState(state)
    worker.raw_rows = []
    worker.classified = {}
    worker.file_mtime = NOW.timestamp()
    worker.error = None
    worker.rejected = worker.duplicates = 0
    worker.rejection_reasons = Counter()
    worker.field = "ais_update_at"
    return worker, p


def raw(stamp, p):
    return {"mmsi": MMSI, "shipname": "PERMATA", "latitude": p["latitude"],
            "longitude": p["longitude"], "sog": p["sog"], "ais_update_at": stamp,
            "inference_allowed": True}


class SameDayAIS(unittest.TestCase):
    def test_wib_calendar_not_utc(self):
        self.assertFalse(same_wib_day(YESTERDAY, NOW))
        self.assertTrue(same_wib_day(TODAY, NOW))
        self.assertFalse(same_wib_day(None, NOW))

    def test_old_cached_and_raw_positions_are_not_published(self):
        worker, p = fixture(YESTERDAY)
        worker.raw_rows = [raw(YESTERDAY, p)]
        original = deepcopy(worker.tracker.state)
        rows, _, _, snapshot = worker.status_snapshot(NOW)
        self.assertEqual(rows, [])
        for field in ("arrival_board", "departure_board", "publication_issues"):
            self.assertEqual(snapshot[field], [])
        for field in ("operational_vessels", "active_trip_predictions", "vessels"):
            self.assertEqual(snapshot[field], {})
        self.assertEqual(worker.tracker.state, original)
        self.assertEqual(len(worker.monitoring(dt(YESTERDAY).astimezone(WIB).date())), 1)

    def test_lost_ais_reuses_same_day_observation(self):
        worker, p = fixture("2026-12-04T17:01:00Z")
        now = dt("2026-12-04T19:00:00Z")
        rows, _, _, snap = worker.status_snapshot(now)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["live_ais_quality"], "STALE")
        self.assertEqual(snap["operational_vessels"][MMSI]["sync"], "AIS_LAST_KNOWN")
        self.assertTrue(snap["arrival_board"])
        self.assertTrue(snap["departure_board"])

    def test_prior_day_source_with_current_day_resolved_time_expires(self):
        worker, _ = fixture(TODAY, YESTERDAY)
        rows, _, _, snap = worker.status_snapshot(NOW)
        self.assertEqual(rows, [])
        self.assertEqual(snap["operational_vessels"], {})

    def test_fresh_new_day_fix_restores_ongoing_trip(self):
        worker, p = fixture(TODAY)
        worker.raw_rows = [raw(TODAY, p)]
        worker.classified = {MMSI: p}
        rows, _, _, snap = worker.status_snapshot(NOW)
        self.assertEqual(rows[0]["live_ais_quality"], "FRESH")
        self.assertIn(MMSI, snap["active_trip_predictions"])
        self.assertTrue(snap["arrival_board"])
        self.assertTrue(snap["departure_board"])

    def test_publication_guard_also_works_directly(self):
        worker, p = fixture(YESTERDAY)
        states = worker.tracker.snapshot(NOW)
        journal = worker.tracker.state["trip_monitor"].values()
        active = {MMSI: next(iter(journal))}
        result = publish([raw(YESTERDAY, p)], "AVAILABLE", NOW, journal, active, states)
        self.assertEqual(result, {"arrivals": [], "departures": [], "vessels": {}, "issues": []})


if __name__ == "__main__":
    unittest.main()
