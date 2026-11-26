"""挑战任务与实例代次绑定的持久化测试。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from engine.challenge_store import ChallengeStore


class TestChallengeTaskBinding(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ChallengeStore(Path(self.tmp.name) / "bind.sqlite3")
        self.row = {
            "job_id": "job-b1", "attempt_id": "a-b1", "key": "k-b1",
            "digest": "d-b1", "payload": {}, "state": "QUEUED",
            "challengeId": "c-2s-pair", "challengeVersion": "cv-2026-01",
            "instanceId": "ins-1", "generation": 1,
        }

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_task_persists_challenge_binding(self):
        self.store.insert(self.row)
        saved = self.store.get("job-b1")
        self.assertEqual(saved["challenge_id"], "c-2s-pair")
        self.assertEqual(saved["challenge_version"], "cv-2026-01")
        self.assertEqual(saved["instance_id"], "ins-1")
        self.assertEqual(saved["generation"], 1)

    def test_bind_task_updates_persisted_binding(self):
        self.store.insert(self.row)
        self.store.bind_task("job-b1", "c-2s-pair", "cv-2026-01", "ins-1", 1)
        saved = self.store.get("job-b1")
        self.assertEqual(saved["challenge_id"], "c-2s-pair")
        self.assertEqual(saved["instance_id"], "ins-1")

    def test_binding_matches_current_generation(self):
        self.store.insert(self.row)
        self.assertTrue(self.store.binding_valid("job-b1", "ins-1", 1))

    def test_binding_rejects_old_generation_after_reset(self):
        self.store.insert(self.row)
        self.store.rotate_generation("ins-1")
        self.assertFalse(self.store.binding_valid("job-b1", "ins-1", 1))

    def test_binding_rejects_cross_instance_attempt(self):
        self.store.insert(self.row)
        self.assertFalse(self.store.binding_valid("job-b1", "ins-other", 1))

    def test_rotate_generation_revokes_open_tasks_of_instance(self):
        self.store.insert(self.row)
        self.store.rotate_generation("ins-1")
        revoked = self.store.get("job-b1")
        self.assertEqual(revoked["state"], "REVOKED")
        self.assertEqual(revoked["error"], "generation_rotated")

    def test_rotate_generation_keeps_finished_task_history(self):
        self.row["state"] = "PASS"
        self.store.insert(self.row)
        self.store.rotate_generation("ins-1")
        kept = self.store.get("job-b1")
        self.assertEqual(kept["state"], "PASS")

    def test_rotate_generation_is_idempotent_per_round(self):
        self.store.insert(self.row)
        self.store.rotate_generation("ins-1")
        self.store.rotate_generation("ins-1")
        self.assertEqual(self.store.get("job-b1")["state"], "REVOKED")


if __name__ == "__main__":
    unittest.main()
