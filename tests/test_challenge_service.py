from __future__ import annotations

import time
import unittest
import tempfile
from pathlib import Path

from engine.challenge import ChallengeService


class TestChallengeService(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.service = ChallengeService(
            execute=lambda job: self.calls.append(job.attempt_id) or {"status": "PASS"},
            retry_delay=0.001,
            timeout=0.05,
        )

    def tearDown(self):
        self.service.close()

    def test_submit_is_idempotent_and_poll_reaches_pass(self):
        first = self.service.submit("a-1", "k-1", {"x": 1})
        second = self.service.submit("a-1", "k-1", {"x": 1})
        self.assertEqual(first["jobId"], second["jobId"])
        self.assertTrue(second["idempotent"])
        for _ in range(100):
            result = self.service.poll(first["jobId"])
            if result["state"] == "PASS":
                break
            time.sleep(0.002)
        self.assertEqual(result["state"], "PASS")
        self.assertEqual(self.calls, ["a-1"])

    def test_same_key_with_different_payload_is_rejected(self):
        self.service.submit("a-2", "k-2", {"x": 1})
        with self.assertRaises(ValueError):
            self.service.submit("a-2", "k-2", {"x": 2})

    def test_timeout_retries_then_fails(self):
        attempts = []

        def execute(job):
            attempts.append(job.attempt_id)
            time.sleep(0.02)
            return {"status": "PASS"}

        service = ChallengeService(execute=execute, retry_delay=0.001,
                                   timeout=0.005, max_retries=2)
        try:
            job = service.submit("a-3", "k-3", {})
            for _ in range(100):
                result = service.poll(job["jobId"])
                if result["state"] == "FAILED":
                    break
                time.sleep(0.002)
            self.assertEqual(result["state"], "FAILED")
            self.assertEqual(result["attempts"], 3)
        finally:
            service.close()

    def test_refund_is_idempotent_and_blocks_late_result(self):
        job = self.service.submit("a-4", "k-4", {})
        refunded = self.service.refund(job["jobId"], "platform_failure", "judge-1")
        repeated = self.service.refund(job["jobId"], "platform_failure", "judge-1")
        self.assertEqual(refunded["state"], "REFUNDED")
        self.assertEqual(repeated["refunded"], 0.0)
        self.assertEqual(self.service.poll(job["jobId"])["state"], "REFUNDED")

    def test_unknown_job_is_rejected(self):
        with self.assertRaises(KeyError):
            self.service.poll("missing")

    def test_jobs_survive_service_restart_and_recover(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "a3.sqlite3"
            calls = []
            first_service = ChallengeService(
                execute=lambda job: calls.append(job.attempt_id) or {"status": "PASS"},
                store_path=db, autostart=False)
            created = first_service.submit("a-5", "k-5", {"x": 5})
            first_service.close()
            second_service = ChallengeService(
                execute=lambda job: calls.append(job.attempt_id) or {"status": "PASS"},
                store_path=db)
            try:
                for _ in range(100):
                    if second_service.poll(created["jobId"])["state"] == "PASS":
                        break
                    time.sleep(0.002)
                self.assertEqual(second_service.poll(created["jobId"])["state"], "PASS")
                self.assertEqual(calls, ["a-5"])
            finally:
                second_service.close()

    def test_refund_key_is_idempotent_across_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "a3.sqlite3"
            first_service = ChallengeService(execute=lambda job: {"status": "PASS"},
                                             store_path=db, autostart=False)
            created = first_service.submit("a-6", "k-6", {})
            first = first_service.refund(created["jobId"], "platform_failure", "judge", "r-6")
            first_service.close()
            second_service = ChallengeService(execute=lambda job: {"status": "PASS"},
                                              store_path=db)
            try:
                repeated = second_service.refund(created["jobId"], "platform_failure", "judge", "r-6")
                self.assertEqual(first["state"], "REFUNDED")
                self.assertEqual(repeated["refunded"], 0.0)
            finally:
                second_service.close()

    def test_refund_key_conflict_is_rejected(self):
        job = self.service.submit("a-7", "k-7", {})
        self.service.refund(job["jobId"], "platform_failure", "judge", "r-7")
        with self.assertRaises(ValueError):
            self.service.refund(job["jobId"], "other_reason", "judge", "r-7")


if __name__ == "__main__":
    unittest.main()
