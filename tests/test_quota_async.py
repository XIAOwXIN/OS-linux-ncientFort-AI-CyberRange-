"""A3 异步配额预留、退款和幂等测试。"""
from __future__ import annotations

import unittest

from engine import config
from engine.quota import IdempotencyConflict, QuotaLedger
from engine.state import build_state


class NullStore:
    def emit(self, *args, **kwargs):
        return None


class TestAsyncQuotaLedger(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()
        self.st = build_state(self.cfg, 7, 1, NullStore())
        self.team = self.st.teams["t001"]
        point = next(p for p in self.st.points.values() if p.star == 2)
        point.owner = self.team.id
        self.team.ever_owned = True
        self.ledger = QuotaLedger(self.st)
        self.ledger.reset_tick(1)

    def test_reserve_keeps_cost_out_of_consumed_until_started(self):
        result = self.ledger.reserve(
            team_id="t001",
            agent_id="t001_scout",
            skill="recon_area",
            cost=3.0,
            idempotency_key="attempt-001",
            request_digest="digest-a",
        )

        self.assertEqual(result["state"], "RESERVED")
        self.assertEqual(result["baseReserved"], 2.0)
        self.assertEqual(result["poolReserved"], 1.0)
        self.assertEqual(result["consumed"], 0.0)
        self.assertEqual(self.team.agents["scout"].used, 0.0)
        self.assertEqual(self.team.pool, 3.0)
        self.assertEqual(result["attemptId"], result["reservationId"])

    def test_dispatch_failure_releases_original_base_and_pool_sources(self):
        result = self.ledger.reserve(
            team_id="t001",
            agent_id="t001_scout",
            skill="recon_area",
            cost=3.0,
            idempotency_key="attempt-002",
            request_digest="digest-b",
        )

        released = self.ledger.dispatch_failed(result["attemptId"], "dispatch_timeout")

        self.assertEqual(released["state"], "RELEASED")
        self.assertEqual(released["released"], 3.0)
        self.assertEqual(self.team.agents["scout"].quota, 2.0)
        self.assertEqual(self.team.agents["scout"].used, 0.0)
        self.assertEqual(self.team.pool, 4.0)

    def test_started_cancel_does_not_refund_consumed_cost(self):
        result = self.ledger.reserve(
            team_id="t001",
            agent_id="t001_scout",
            skill="recon_area",
            cost=1.0,
            idempotency_key="attempt-003",
            request_digest="digest-c",
        )

        self.ledger.start(result["attemptId"], tick=1)
        cancelled = self.ledger.cancel(result["attemptId"], "player_cancelled")

        self.assertEqual(cancelled["state"], "CANCELLED")
        self.assertEqual(cancelled["refunded"], 0.0)
        self.assertEqual(cancelled["consumed"], 1.0)
        self.assertEqual(self.team.agents["scout"].used, 1.0)
        self.assertEqual(self.team.pool, 4.0)

    def test_same_tick_platform_failure_refunds_once(self):
        result = self.ledger.reserve(
            team_id="t001",
            agent_id="t001_scout",
            skill="recon_area",
            cost=3.0,
            idempotency_key="attempt-004",
            request_digest="digest-d",
        )
        self.ledger.start(result["attemptId"], tick=1)

        refunded = self.ledger.refund(
            result["attemptId"],
            reason="platform_failure",
            verifier_id="health-judge",
            current_tick=1,
        )
        repeated = self.ledger.refund(
            result["attemptId"],
            reason="platform_failure",
            verifier_id="health-judge",
            current_tick=1,
        )

        self.assertEqual(refunded["state"], "REFUNDED")
        self.assertEqual(refunded["refunded"], 3.0)
        self.assertEqual(repeated["refunded"], 0.0)
        self.assertEqual(self.team.agents["scout"].used, 0.0)
        self.assertEqual(self.team.pool, 4.0)

    def test_cross_tick_platform_failure_issues_one_compensation_ticket(self):
        result = self.ledger.reserve(
            team_id="t001",
            agent_id="t001_scout",
            skill="recon_area",
            cost=1.0,
            idempotency_key="attempt-005",
            request_digest="digest-e",
        )
        self.ledger.start(result["attemptId"], tick=1)
        self.ledger.reset_tick(2)

        refunded = self.ledger.refund(
            result["attemptId"],
            reason="platform_failure",
            verifier_id="health-judge",
            current_tick=2,
        )

        self.assertEqual(refunded["state"], "COMPENSATION_ISSUED")
        self.assertEqual(refunded["refunded"], 0.0)
        self.assertTrue(refunded["compensationTicketId"])
        self.assertEqual(refunded["usesRemaining"], 1)
        self.assertEqual(self.team.agents["scout"].used, 0.0)

    def test_unstarted_reservation_crossing_tick_is_released(self):
        result = self.ledger.reserve(
            team_id="t001",
            agent_id="t001_scout",
            skill="recon_area",
            cost=3.0,
            idempotency_key="attempt-006",
            request_digest="digest-f",
        )

        expired = self.ledger.expire_unstarted(current_tick=2)

        self.assertEqual(expired[0]["attemptId"], result["attemptId"])
        self.assertEqual(expired[0]["state"], "EXPIRED")
        self.assertEqual(expired[0]["released"], 3.0)
        self.assertEqual(self.team.pool, 4.0)

    def test_platform_failure_before_start_releases_without_compensation(self):
        result = self.ledger.reserve(
            team_id="t001",
            agent_id="t001_scout",
            skill="recon_area",
            cost=3.0,
            idempotency_key="attempt-006b",
            request_digest="digest-fb",
        )

        refunded = self.ledger.refund(
            result["attemptId"],
            reason="platform_dispatch_failure",
            verifier_id="health-judge",
            current_tick=1,
        )

        self.assertEqual(refunded["state"], "RELEASED")
        self.assertEqual(refunded["released"], 3.0)
        self.assertEqual(refunded["refunded"], 0.0)
        self.assertEqual(self.team.pool, 4.0)

    def test_same_key_same_digest_returns_original_attempt_without_second_reservation(self):
        first = self.ledger.reserve(
            team_id="t001",
            agent_id="t001_scout",
            skill="recon_area",
            cost=3.0,
            idempotency_key="attempt-007",
            request_digest="digest-g",
        )
        repeated = self.ledger.reserve(
            team_id="t001",
            agent_id="t001_scout",
            skill="recon_area",
            cost=3.0,
            idempotency_key="attempt-007",
            request_digest="digest-g",
        )

        self.assertEqual(repeated["attemptId"], first["attemptId"])
        self.assertTrue(repeated["idempotent"])
        self.assertEqual(self.team.pool, 3.0)

    def test_same_key_different_digest_rejects_without_mutation(self):
        self.ledger.reserve(
            team_id="t001",
            agent_id="t001_scout",
            skill="recon_area",
            cost=1.0,
            idempotency_key="attempt-008",
            request_digest="digest-h",
        )
        pool_before = self.team.pool

        with self.assertRaises(IdempotencyConflict):
            self.ledger.reserve(
                team_id="t001",
                agent_id="t001_scout",
                skill="recon_scan",
                cost=3.0,
                idempotency_key="attempt-008",
                request_digest="digest-i",
            )

        self.assertEqual(self.team.pool, pool_before)
        self.assertEqual(self.team.agents["scout"].used, 0.0)


if __name__ == "__main__":
    unittest.main()
