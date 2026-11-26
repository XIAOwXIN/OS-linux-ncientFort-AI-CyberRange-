from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from engine.c4_rewards import RewardLedger


def receipt(decision="PASS", generation=1, stage="FINAL"):
    return {
        "receiptId": "rcpt-1", "attemptId": "a-1", "matchId": "m-1",
        "teamId": "t001", "agentId": "agent-1", "instanceId": "ins-1",
        "generation": generation, "challengeId": "c-1s-web",
        "challengeVersion": "cv-1", "stageId": stage, "decision": decision,
        "verifierId": "verifier-1", "receiptDigest": "digest-1",
    }


class TestC4Rewards(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "rewards.sqlite3"
        self.ledger = RewardLedger(self.db, current_generation=lambda instance: 1)

    def tearDown(self):
        self.ledger.close()
        self.tmp.cleanup()

    def test_pass_grants_once_and_writes_audit(self):
        result = self.ledger.settle(receipt(), idempotency_key="settle-1", principal="verifier-1")
        self.assertEqual(result["decision"], "PASS")
        self.assertTrue(result["rewardId"])
        self.assertEqual(self.ledger.balance("t001"), 1)
        self.assertEqual(len(self.ledger.audit()), 1)
        self.assertEqual(self.ledger.audit()[0]["eventType"], "REWARD_GRANTED")

    def test_fail_and_pending_do_not_grant(self):
        for decision in ("FAIL", "PENDING"):
            result = self.ledger.settle(receipt(decision), idempotency_key="settle-" + decision,
                                         principal="verifier-1")
            self.assertIsNone(result["rewardId"])
        self.assertEqual(self.ledger.balance("t001"), 0)
        self.assertEqual({row["eventType"] for row in self.ledger.audit()}, {"REWARD_SKIPPED"})

    def test_same_receipt_with_new_key_grants_once(self):
        first = self.ledger.settle(receipt(), idempotency_key="settle-a", principal="verifier-1")
        second = self.ledger.settle(receipt(), idempotency_key="settle-b", principal="verifier-1")
        self.assertEqual(first["rewardId"], second["rewardId"])
        self.assertEqual(self.ledger.balance("t001"), 1)

    def test_same_key_different_receipt_is_rejected(self):
        self.ledger.settle(receipt(), idempotency_key="settle-c", principal="verifier-1")
        changed = receipt()
        changed["receiptId"] = "rcpt-other"
        with self.assertRaises(ValueError):
            self.ledger.settle(changed, idempotency_key="settle-c", principal="verifier-1")

    def test_old_generation_is_rejected(self):
        with self.assertRaises(PermissionError):
            self.ledger.settle(receipt(generation=2), idempotency_key="settle-old",
                               principal="verifier-1")
        self.assertEqual(self.ledger.balance("t001"), 0)

    def test_non_verifier_cannot_settle(self):
        with self.assertRaises(PermissionError):
            self.ledger.settle(receipt(), idempotency_key="settle-agent", principal="agent-1")

    def test_concurrent_settlement_grants_once(self):
        results = []

        def worker():
            results.append(self.ledger.settle(receipt(), idempotency_key="settle-race",
                                              principal="verifier-1"))

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len({result["rewardId"] for result in results}), 1)
        self.assertEqual(self.ledger.balance("t001"), 1)

    def test_reward_survives_reopen(self):
        first = self.ledger.settle(receipt(), idempotency_key="settle-reopen",
                                   principal="verifier-1")
        self.ledger.close()
        self.ledger = RewardLedger(self.db, current_generation=lambda instance: 1)
        second = self.ledger.settle(receipt(), idempotency_key="settle-reopen-2",
                                    principal="verifier-1")
        self.assertEqual(first["rewardId"], second["rewardId"])
        self.assertEqual(self.ledger.balance("t001"), 1)

    def test_audit_export_is_append_only_view(self):
        self.ledger.settle(receipt(), idempotency_key="settle-export", principal="verifier-1")
        output = Path(self.tmp.name) / "audit.jsonl"
        count = self.ledger.export_audit(output)
        self.assertEqual(count, 1)
        self.assertIn("REWARD_GRANTED", output.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
