from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from engine.challenge_store import ChallengeStore


class TestChallengeLeases(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ChallengeStore(Path(self.tmp.name) / "tasks.sqlite3")
        self.store.insert({"job_id": "job-1", "attempt_id": "a-1",
                           "key": "k-1", "digest": "d-1", "payload": {},
                           "state": "QUEUED"})

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_only_one_worker_claims_queued_task(self):
        first = self.store.claim_next("worker-a", 30)
        second = self.store.claim_next("worker-b", 30)
        self.assertEqual(first["jobId"], "job-1")
        self.assertIsNone(second)

    def test_expired_lease_can_be_reclaimed(self):
        first = self.store.claim_next("worker-a", 0.001)
        time.sleep(0.01)
        second = self.store.claim_next("worker-b", 30)
        self.assertNotEqual(first["leaseToken"], second["leaseToken"])
        self.assertEqual(second["leaseOwner"], "worker-b")

    def test_old_worker_cannot_update_after_reclaim(self):
        first = self.store.claim_next("worker-a", 0.001)
        time.sleep(0.01)
        second = self.store.claim_next("worker-b", 30)
        self.assertFalse(self.store.finish(first["jobId"], first["leaseToken"], "PASS"))
        self.assertTrue(self.store.finish(second["jobId"], second["leaseToken"], "PASS"))

    def test_renew_requires_current_token(self):
        first = self.store.claim_next("worker-a", 30)
        self.assertFalse(self.store.renew(first["jobId"], "wrong", 30))
        self.assertTrue(self.store.renew(first["jobId"], first["leaseToken"], 30))


if __name__ == "__main__":
    unittest.main()
