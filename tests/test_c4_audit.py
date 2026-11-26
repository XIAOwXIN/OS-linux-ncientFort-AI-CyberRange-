from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from engine.c4_rewards import RewardLedger
from tests.test_c4_rewards import receipt


class TestC4Audit(unittest.TestCase):
    def test_audit_sequence_survives_reopen_and_continues(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "audit.sqlite3"
            ledger = RewardLedger(db, current_generation=lambda instance: 1)
            ledger.settle(receipt("FAIL"), idempotency_key="audit-1", principal="verifier-1")
            first = ledger.audit()
            ledger.close()
            ledger = RewardLedger(db, current_generation=lambda instance: 1)
            ledger.settle(receipt("PENDING"), idempotency_key="audit-2", principal="verifier-1")
            second = ledger.audit()
            self.assertEqual(second[0]["seq"], first[0]["seq"])
            self.assertGreater(second[-1]["seq"], first[-1]["seq"])
            ledger.close()

    def test_final_stage_is_required_for_reward(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = RewardLedger(Path(tmp) / "rewards.sqlite3", current_generation=lambda instance: 1)
            result = ledger.settle(receipt("PASS", stage="S01"), idempotency_key="stage-1",
                                   principal="verifier-1")
            self.assertIsNone(result["rewardId"])
            self.assertEqual(ledger.balance("t001"), 0)
            ledger.close()


if __name__ == "__main__":
    unittest.main()
